"""Claude calls: read the PO, read the supplier invoice, and match their lines.

Claude does the reading and the fuzzy product matching. All arithmetic
(qty, price, amount checks) is done in plain Python in validation.py so the
numbers are deterministic and auditable.
"""
import base64
import json
from typing import Any, Dict, List

import anthropic

from . import config
from .po_reader import spreadsheet_to_text
from .schemas import DeliveryOrder, Invoice, LineMatch, PurchaseOrder

_client = None


class AIError(RuntimeError):
    pass


def reset_client() -> None:
    """Forget the cached client so a newly saved API key is picked up."""
    global _client
    _client = None


def _get_client() -> anthropic.AsyncAnthropic:
    global _client
    if _client is None:
        try:
            _client = anthropic.AsyncAnthropic()
        except Exception as e:  # no credentials configured
            raise AIError("Anthropic API key is missing. Set ANTHROPIC_API_KEY in the .env file.") from e
    return _client


# ---------- JSON schema helpers (structured outputs) ----------

def _nullable(t: str) -> Dict[str, Any]:
    return {"anyOf": [{"type": t}, {"type": "null"}]}


def _obj(props: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "type": "object",
        "properties": props,
        "required": list(props.keys()),
        "additionalProperties": False,
    }


# The API limits schemas to 16 nullable/union fields, so text fields use "" for "missing"
# (converted to None in _clean) and per-unit values are lists instead of nullable columns.
_STR = {"type": "string"}
_NUM = _nullable("number")
_UNIT_LIST = {"type": "array", "items": _obj({
    "unit": {"type": "string", "enum": ["PCS", "CTN"]},
    "value": {"type": "number"},
})}
# Quantity and price split by unit, so prices can be compared like-for-like (PCS vs CTN).
_UNIT_FIELDS = {"prices_by_unit": _UNIT_LIST, "quantities_by_unit": _UNIT_LIST}

PO_SCHEMA = _obj({
    "supplier_name": _STR,
    "po_no": _STR,
    "sap_po_no": _STR,
    "po_date": _STR,
    "currency": _STR,
    "lines": {"type": "array", "items": _obj({
        "line_no": _STR,
        "sap_code": _STR,
        "description": _STR,
        "qty": _NUM,
        "uom": _STR,
        "unit_price": _NUM,
        "amount": _NUM,
        "packing_size": _STR,
        **_UNIT_FIELDS,
        "remark": _STR,
    })},
})

INVOICE_SCHEMA = _obj({
    "supplier_name": _STR,
    "invoice_no": _STR,
    "invoice_date": _STR,
    "po_reference": _STR,
    "currency": _STR,
    "total_amount": _NUM,
    "is_handwritten": {"type": "boolean"},
    "notes": _STR,
    "lines": {"type": "array", "items": _obj({
        "description": _STR,
        "item_code": _STR,
        "qty": _NUM,
        "uom": _STR,
        "unit_price": _NUM,
        "amount": _NUM,
        "packing_size": _STR,
        "mfg_date": _STR,
        "exp_date": _STR,
        "batch_no": _STR,
        **_UNIT_FIELDS,
        "unclear": {"type": "boolean"},
        "remark": _STR,
    })},
})


def _clean(data: Dict[str, Any]) -> Dict[str, Any]:
    """Turn "" into None and the per-unit lists into price_pcs/price_ctn/qty_pcs/qty_ctn."""
    out = {k: (None if v == "" else v) for k, v in data.items() if k != "lines"}
    lines = []
    for line in data.get("lines", []):
        l = {k: (None if v == "" else v) for k, v in line.items()
             if k not in ("prices_by_unit", "quantities_by_unit")}
        for item in line.get("prices_by_unit", []):
            l.setdefault(f"price_{item['unit'].lower()}", item["value"])
        for item in line.get("quantities_by_unit", []):
            l.setdefault(f"qty_{item['unit'].lower()}", item["value"])
        lines.append(l)
    out["lines"] = lines
    return out

DO_SCHEMA = _obj({
    "supplier_name": _STR,
    "do_no": _STR,
    "do_date": _STR,
    "po_reference": _STR,
    "is_handwritten": {"type": "boolean"},
    "notes": _STR,
    "lines": {"type": "array", "items": _obj({
        "description": _STR,
        "item_code": _STR,
        "qty": _NUM,
        "uom": _STR,
        "packing_size": _STR,
        "mfg_date": _STR,
        "exp_date": _STR,
        "batch_no": _STR,
        "quantities_by_unit": _UNIT_LIST,
        "unclear": {"type": "boolean"},
        "remark": _STR,
    })},
})

MATCH_SCHEMA = _obj({
    "matches": {"type": "array", "items": _obj({
        "invoice_index": {"type": "integer"},
        "po_index": _nullable("integer"),
        "description_status": {"type": "string", "enum": ["same", "similar", "different", "no_match"]},
        "reason": {"type": "string"},
    })},
})


COMMON_RULES = """Rules:
- Copy values exactly as printed. Never guess or invent a value. When a field is absent or unreadable,
  use "" for text fields and null for number fields.
- Numbers must be plain numbers (no thousands separators, no currency symbols). Convert Myanmar digits (၀-၉) to 0-9.
- Dates must be YYYY-MM-DD. If only month/year is given, use the first day of the month.
- Keep SAP codes and PO numbers as strings, preserving leading zeros.
- packing_size is the pack configuration such as "1x60", "12x24" or "6x4x50g" when shown; otherwise null.
- remark is the text in the line's own Remark / Note column (e.g. "1.5%, FOC -INV-000307" or
  "3% replacement stock for MKT"), copied exactly as printed; "" when the line has none. Do not put
  document-level notes, totals or the description here.
- uom is the unit as printed (e.g. PCS, CTN, BOX, PKT, BTL, KG); qty/unit_price/amount are the main values as printed.
- Also list values by unit, copying numbers exactly as printed (never calculate or convert them):
  prices_by_unit = every unit price shown on the line, each with unit PCS (piece/PC/EA/PKT/BTL) or CTN (carton/case);
  quantities_by_unit = every quantity shown on the line, each with unit PCS or CTN.
  Use the column header or the unit printed next to the value to decide the unit. If a line shows both a piece price
  and a carton price, list both. Only list a value when its unit is clear; otherwise leave the list empty."""


async def _structured_call(content: List[Dict[str, Any]], schema: Dict[str, Any], effort: str = "medium") -> Dict[str, Any]:
    try:
        response = await _get_client().beta.messages.create(
            model=config.CLAUDE_MODEL,
            max_tokens=16000,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            output_config={
                "effort": effort,
                "format": {"type": "json_schema", "schema": schema},
            },
            messages=[{"role": "user", "content": content}],
        )
    except anthropic.AuthenticationError as e:
        raise AIError("Anthropic API key is missing or invalid. Set ANTHROPIC_API_KEY in the .env file.") from e
    except anthropic.RateLimitError as e:
        raise AIError("Claude API rate limit reached. Please wait a minute and try again.") from e
    except anthropic.BadRequestError as e:
        raise AIError(f"Claude rejected the request: {e.message}") from e
    except anthropic.APIStatusError as e:
        raise AIError(f"Claude API error ({e.status_code}). Please try again.") from e
    except anthropic.APIConnectionError as e:
        raise AIError("Could not reach the Claude API. Check the internet connection.") from e

    if response.stop_reason == "refusal":
        raise AIError("Claude declined to process this document.")
    if response.stop_reason == "max_tokens":
        raise AIError("Document is too long to extract in one pass. Split it and try again.")
    text = next((b.text for b in response.content if b.type == "text"), None)
    if not text:
        raise AIError("Claude returned no data.")
    return json.loads(text)


async def extract_po(po_text: str) -> PurchaseOrder:
    prompt = f"""You are reading a Purchase Order exported from SAP or an ordering tool.
The spreadsheet is given as cell-coordinate=value pairs, one spreadsheet row per line.

Extract the PO header and every ordered product line. Ignore subtotal, tax and grand-total rows.
"po_no" is the ordering/PO number (e.g. "HS261002"); "sap_po_no" is the SAP purchase order number if a separate one exists.
"description" should be the product description exactly as in the PO (this is the SAP master description).

{COMMON_RULES}

<po_spreadsheet>
{po_text}
</po_spreadsheet>"""
    data = await _structured_call([{"type": "text", "text": prompt}], PO_SCHEMA)
    return PurchaseOrder.model_validate(_clean(data))


SPREADSHEETS = (".xlsx", ".xlsm", ".csv")


def _doc_block(filename: str, data: bytes, kind: str) -> Dict[str, Any]:
    """The document for Claude: a PDF, a photo, or an Excel/CSV file given as cell=value text."""
    name = filename.lower()
    if name.endswith(SPREADSHEETS):
        text = spreadsheet_to_text(filename, data, kind)
        return {"type": "text", "text": f"The {kind.lower()} is a spreadsheet, given as cell-coordinate=value pairs "
                                        f"(one spreadsheet row per line):\n<spreadsheet file=\"{filename}\">\n{text}\n"
                                        f"</spreadsheet>"}
    b64 = base64.standard_b64encode(data).decode("utf-8")
    if name.endswith(".pdf"):
        return {"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": b64}}
    if name.endswith((".png", ".jpg", ".jpeg", ".webp")):
        media = "image/png" if name.endswith(".png") else "image/webp" if name.endswith(".webp") else "image/jpeg"
        return {"type": "image", "source": {"type": "base64", "media_type": media, "data": b64}}
    raise ValueError(f"{kind} '{filename}' must be a PDF, an image (PNG/JPG/WEBP) or an Excel/CSV file.")


async def extract_invoice(filename: str, data: bytes) -> Invoice:
    doc_block = _doc_block(filename, data, "Invoice")
    prompt = f"""This is a supplier invoice (it may be printed, scanned or handwritten, in English and/or Myanmar).

Extract the invoice header and every product line. Ignore subtotal, discount, tax and grand-total rows,
but put the invoice grand total in "total_amount".
"po_reference" is any PO number printed or written on the invoice.
Set "is_handwritten" true if the line items are handwritten.
For each line, set "unclear" true if any value on that line is hard to read and you are not confident in it.
"description" is the product name exactly as printed. If it is not in English, keep the original text and add an
English translation in square brackets at the end, e.g. "ငါးပိ [fish paste]".
"item_code" is the supplier's product/item code printed on the line, if any (otherwise "").
If this file is only a later page of an invoice and shows no invoice number, leave "invoice_no" as "".
Put anything the reviewer should know (stamps, corrections, crossed-out values, illegible parts) in "notes".

{COMMON_RULES}"""
    content = [doc_block, {"type": "text", "text": prompt}]
    result = await _structured_call(content, INVOICE_SCHEMA, effort="high")
    return Invoice.model_validate(_clean(result))


async def extract_delivery_order(filename: str, data: bytes) -> DeliveryOrder:
    doc_block = _doc_block(filename, data, "Delivery order")
    prompt = f"""This is a supplier delivery order / delivery note / goods delivery document
(it may be printed, scanned or handwritten, in English and/or Myanmar).

Extract the header and every product line with the quantity actually DELIVERED on this document.
If the document shows both an ordered quantity and a delivered/shipped quantity, use the delivered/shipped one.
"do_no" is the delivery order / delivery note number; "do_date" is the delivery date.
"po_reference" is any PO number printed or written on the document.
Set "is_handwritten" true if the line items are handwritten.
For each line, set "unclear" true if any value on that line is hard to read and you are not confident in it.
"description" is the product name exactly as printed. If it is not in English, keep the original text and add an
English translation in square brackets at the end, e.g. "ငါးပိ [fish paste]".
"item_code" is the supplier's product/item code printed on the line, if any (otherwise "").
"mfg_date" / "exp_date" are the manufacturing and expiry dates printed for the line, and "batch_no" its batch/lot.
If a product is delivered in several batches (different MFG/EXP dates or batch numbers), give ONE LINE PER BATCH,
each with its own quantity and dates.
Put anything the reviewer should know (stamps, signatures, corrections, damaged/returned goods) in "notes".

{COMMON_RULES}"""
    result = await _structured_call([doc_block, {"type": "text", "text": prompt}], DO_SCHEMA, effort="high")
    do = DeliveryOrder.model_validate(_clean(result))
    do.source_file = filename
    return do


async def match_lines(po: PurchaseOrder, doc, allow_repeat: bool = False, hints: str = "") -> List[LineMatch]:
    """Match the lines of a supplier document (invoice or delivery order) to PO lines.

    `hints` lists master data rows (SAP item <= supplier's product name) for this supplier.
    """
    if not doc.lines:
        return []
    po_list = "\n".join(
        f"[{i}] sap_code={l.sap_code} | {l.description} | pack={l.packing_size} | uom={l.uom}"
        for i, l in enumerate(po.lines)
    )
    inv_list = "\n".join(
        f"[{i}] {l.description}" + (f" | code={l.item_code}" if getattr(l, "item_code", None) else "")
        + f" | pack={l.packing_size} | uom={l.uom}"
        for i, l in enumerate(doc.lines)
    )
    master = f"""
The company's product master data says how this supplier names each SAP item. Treat it as the reference:
when a document line is (nearly) the same as a supplier name or supplier code below, match it to the PO line with
that SAP code / SAP description, and explain that in the reason.
<master_data>
{hints}
</master_data>
""" if hints else ""
    reuse = ("A PO line may match several document lines (e.g. different batches of the same product)."
             if allow_repeat else "Each PO line may be used at most once.")
    prompt = f"""Match each supplier document line to the Purchase Order line for the same product.
Supplier descriptions often differ from SAP descriptions (abbreviations, word order, flavour/size spelling,
Myanmar vs English). Same product means same brand, variant/flavour and pack weight/size.

Return exactly one entry per document line (invoice_index 0..{len(doc.lines) - 1}).
- po_index: the matching PO line index, or null if no PO line is the same product. {reuse}
- description_status: "same" (practically identical text), "similar" (same product, different wording),
  "different" (matched but some attribute such as size or flavour looks different - explain), or "no_match".
- reason: one short sentence a buyer can read.
{master}
<po_lines>
{po_list}
</po_lines>

<document_lines>
{inv_list}
</document_lines>"""
    data = await _structured_call([{"type": "text", "text": prompt}], MATCH_SCHEMA)
    return [LineMatch.model_validate(m) for m in data["matches"]]
