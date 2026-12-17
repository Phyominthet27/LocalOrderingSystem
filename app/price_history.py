"""Compare each item's current invoice price with the last checked price (module 4).

Prices are compared in the same unit only (PCS with PCS, CTN with CTN), following the
rule that prices are never converted between units.

The same item at the same price on several invoice lines (e.g. two batches) is one row in the
price table ("on 2 invoice lines") and one saved price per invoice; each line keeps its own flag.
"""
from typing import Any, Dict, List

from . import config, db
from .schemas import Invoice, PurchaseOrder
from .validation import _check, _fmt_num, _norm_uom, item_key, recompute


def compare_and_flag(po: PurchaseOrder, invoices, report: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Adds report["price_history"], flags unusual changes on the lines, returns records to save."""
    if isinstance(invoices, Invoice):
        invoices = [invoices]
    supplier = po.supplier_name or next((i.supplier_name for i in invoices if i.supplier_name), None)
    rows: List[Dict[str, Any]] = []
    records: List[Dict[str, Any]] = []
    seen_rows: Dict[tuple, Dict[str, Any]] = {}     # (item, unit, price) -> its row in the price table
    seen_records: set = set()                       # (item, unit, price, invoice no.) already saved
    for l in report["lines"]:
        po_line = l.get("po")
        if not po_line:
            continue
        inv = l["invoice"]
        invoice_no = l.get("invoice_no", invoices[0].invoice_no if invoices else None)
        cmp = l.get("compare") or {}
        unit, price = cmp.get("basis"), cmp.get("inv_price")
        if price is None:
            price = inv.get("unit_price")
            unit = _norm_uom(inv.get("uom")) or unit
        if price is None:
            continue
        key = item_key(po_line.get("sap_code"), po_line.get("description"))
        same = (key, unit, round(float(price), 4))
        record_key = same + (invoice_no,)
        if same in seen_rows:                       # same item, same price on another line: one row
            row = seen_rows[same]
            row["lines"] += 1
            if invoice_no and invoice_no not in row["invoice_nos"]:
                row["invoice_nos"].append(invoice_no)
            if row["unusual"]:
                l["checks"].append(_check("Price history", "warn", row["remark"]))
            if record_key not in seen_records:
                seen_records.add(record_key)
                records.append({"item_key": key, "sap_code": po_line.get("sap_code"),
                                "description": po_line.get("description"), "unit": unit, "price": price,
                                "invoice_no": invoice_no, "po_no": po.po_no or po.sap_po_no, "supplier": supplier})
            continue
        last, same_unit = db.last_price(key, unit, invoice_no)

        row: Dict[str, Any] = {
            "invoice_index": l["invoice_index"], "invoice_no": invoice_no, "sap_code": po_line.get("sap_code"),
            "description": po_line.get("description"), "unit": unit, "current_price": price,
            "last": None, "change_pct": None, "trend": "new", "unusual": False,
            "remark": "First check of this item - no earlier price",
            "lines": 1, "invoice_nos": [invoice_no] if invoice_no else [],
        }
        seen_rows[same] = row
        seen_records.add(record_key)
        if last:
            row["last"] = {"price": last["price"], "unit": last["unit"], "date": last["created_at"],
                           "invoice_no": last["invoice_no"], "po_no": last["po_no"], "check_id": last["check_id"]}
        if last and same_unit:
            pct = (price - last["price"]) / last["price"] * 100 if last["price"] else 0.0
            row["change_pct"] = round(pct, 2)
            when = f"{_fmt_num(last['price'])}/{unit or ''} on {last['created_at'][:10]}" + (
                f" ({last['invoice_no']})" if last["invoice_no"] else "")
            if abs(pct) < 0.005:
                row["trend"], row["remark"] = "same", f"Same as last check ({when})"
            else:
                row["trend"] = "up" if pct > 0 else "down"
                row["remark"] = f"{'Increased' if pct > 0 else 'Decreased'} {pct:+.1f}% vs last check ({when})"
                if abs(pct) >= config.UNUSUAL_PRICE_PCT:
                    row["unusual"] = True
                    row["remark"] = (f"Unusual price change {pct:+.1f}%: was {_fmt_num(last['price'])}, now "
                                     f"{_fmt_num(price)} per {unit or 'unit'} (last check {last['created_at'][:10]}"
                                     + (f", {last['invoice_no']}" if last["invoice_no"] else "")
                                     + "). Confirm with the buyer/supplier.")
                    l["checks"].append(_check("Price history", "warn", row["remark"]))
        elif last:
            row["trend"] = "unit"
            row["remark"] = (f"Last price was {_fmt_num(last['price'])} per {last['unit'] or '?'} - "
                             f"different unit, not compared")
        rows.append(row)
        records.append({"item_key": key, "sap_code": po_line.get("sap_code"), "description": po_line.get("description"),
                        "unit": unit, "price": price, "invoice_no": invoice_no,
                        "po_no": po.po_no or po.sap_po_no, "supplier": supplier})

    report["price_history"] = rows
    report["unusual_prices"] = sum(1 for r in rows if r["unusual"])
    report["unusual_price_pct"] = config.UNUSUAL_PRICE_PCT
    recompute(report)
    return records
