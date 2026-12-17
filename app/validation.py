"""Deterministic PO vs invoice checks and the draft packing list.

Status levels: pass < info < warn < fail. A "fail" blocks packing list
generation unless the reviewer explicitly overrides it in the UI.
"""
import datetime as dt
import difflib
import math
import re
from typing import Any, Dict, List, Optional, Tuple

from . import config
from .master_data import pack_of
from .schemas import Invoice, InvoiceLine, LineMatch, POLine, PurchaseOrder

RANK = {"pass": 0, "info": 1, "warn": 2, "fail": 3}

CARTON_UOMS = {"CTN", "CTNS", "CARTON", "CARTONS", "CS", "CASE", "CASES"}
PIECE_UOMS = {"PCS", "PC", "PIECE", "PIECES", "EA", "EACH", "UNIT", "UNITS", "PKT", "PKTS", "PACK",
              "PACKS", "BTL", "BTLS", "BOTTLE", "BOTTLES", "CAN", "CANS", "BAG", "BAGS", "SACHET", "SACHETS"}


def _worst(statuses: List[str]) -> str:
    return max(statuses, key=lambda s: RANK[s]) if statuses else "pass"


def _norm_uom(uom: Optional[str]) -> Optional[str]:
    if not uom:
        return None
    u = re.sub(r"[^A-Z]", "", uom.upper())
    if u in CARTON_UOMS:
        return "CTN"
    if u in PIECE_UOMS:
        return "PCS"
    return u or None


def pcs_per_carton(packing_size: Optional[str]) -> Optional[int]:
    """'1x60' -> 60, '12x24' -> 288, '6x4x50g' -> 24, '1x60pcs' -> 60."""
    if not packing_size:
        return None
    tokens = re.split(r"\s*[xX×*]\s*", packing_size.strip())
    nums = []
    for t in tokens:
        t = t.strip().lower()
        m = re.fullmatch(r"(\d+)\s*(pcs?|pkts?|btls?|ea)?", t)
        if m:
            nums.append(int(m.group(1)))
    if not nums:
        return None
    return math.prod(nums)


def _fmt_num(n: Optional[float]) -> str:
    if n is None:
        return "-"
    return f"{n:,.0f}" if float(n).is_integer() else f"{n:,.2f}"


def _alnum(s: Optional[str]) -> str:
    return re.sub(r"[^A-Z0-9]", "", (s or "").upper())


def _check(name: str, status: str, detail: str) -> Dict[str, str]:
    return {"check": name, "status": status, "detail": detail}


def item_key(sap_code: Optional[str], description: Optional[str]) -> str:
    """Stable key for an item across checks: SAP code if known, otherwise the normalised description."""
    s = _alnum(sap_code)
    if s:
        return "SAP:" + s
    return "DESC:" + re.sub(r"[^a-z0-9]", "", (description or "").lower())


def recompute(report: Dict[str, Any]) -> None:
    """Refresh line statuses, overall status and counts after checks were added."""
    for l in report["lines"]:
        l["status"] = _worst([c["status"] for c in l["checks"]])
    report["overall"] = _worst([c["status"] for c in report["header_checks"]] + [l["status"] for l in report["lines"]])
    counts = {k: 0 for k in RANK}
    for l in report["lines"]:
        counts[l["status"]] += 1
    report["counts"] = counts


def unit_values(line) -> Dict[str, Dict[str, Optional[float]]]:
    """Price and qty per unit ("PCS", "CTN", or "?" when the unit is unknown) for a PO or invoice line."""
    vals: Dict[str, Dict[str, Optional[float]]] = {
        "PCS": {"price": getattr(line, "price_pcs", None), "qty": line.qty_pcs},
        "CTN": {"price": getattr(line, "price_ctn", None), "qty": line.qty_ctn},
    }
    u = _norm_uom(line.uom)
    key = u if u in ("PCS", "CTN") else "?"
    vals.setdefault(key, {"price": None, "qty": None})
    if vals[key]["price"] is None:
        vals[key]["price"] = getattr(line, "unit_price", None)
    if vals[key]["qty"] is None:
        vals[key]["qty"] = line.qty
    return vals


def _same_price(a: float, b: float) -> bool:
    return abs(a - b) <= max(0.01, abs(b) * config.PRICE_TOLERANCE_PCT / 100)


def match_price_basis(po_vals, inv_vals):
    """Return (basis, po_price, inv_price) where a PO PCS/CTN price equals an invoice price.

    Prefers a match where the invoice price is also labelled with the same unit.
    """
    best = None
    for basis in ("PCS", "CTN"):
        po_price = po_vals[basis]["price"]
        if po_price is None:
            continue
        for inv_basis, v in inv_vals.items():
            if v["price"] is not None and _same_price(v["price"], po_price):
                if inv_basis == basis:
                    return basis, po_price, v["price"]
                best = best or (basis, po_price, v["price"])
    return best or (None, None, None)


def qty_in(vals, basis: str, pack: Optional[int]):
    """Quantity in `basis` units: (qty, converted_with_pack_size)."""
    q = vals.get(basis, {}).get("qty")
    if q is not None:
        return q, False
    q_unknown = vals.get("?", {}).get("qty")
    other = "CTN" if basis == "PCS" else "PCS"
    q_other = vals.get(other, {}).get("qty")
    if q_other is not None and pack:
        return (q_other * pack if basis == "PCS" else q_other / pack), True
    if q_unknown is not None:  # unit not printed - assume it is in the same unit as the matched price
        return q_unknown, False
    return None, False


def _num(v: Optional[float]) -> Optional[float]:
    """Remove float noise (188.99999 -> 189); whole numbers become int."""
    if v is None:
        return None
    r = round(float(v), 4)
    return int(r) if r.is_integer() else r


def pack_for(po_line: POLine, inv, master_row: Optional[Dict[str, Any]] = None) -> Tuple[Optional[float], str, Optional[str]]:
    """Pieces per carton: (pack, where it came from, note when sources disagree).

    The master data PcsPerCtn column comes first; the packing size on the PO / invoice is the fallback.
    """
    size_txt = po_line.packing_size or getattr(inv, "packing_size", None)
    from_size = pcs_per_carton(po_line.packing_size) or pcs_per_carton(getattr(inv, "packing_size", None))
    m = pack_of(master_row)
    if m:
        note = None
        if from_size and from_size != m:
            note = (f"PcsPerCtn in master data is {_fmt_num(m)}, but packing size {size_txt} means {from_size} "
                    f"- master data used")
        return m, "PcsPerCtn in master data", note
    if from_size:
        return from_size, f"packing size {size_txt}", None
    return None, "", None


def _split_mixed_qty(inv: InvoiceLine, pack: Optional[float]) -> Tuple[InvoiceLine, Optional[str]]:
    """'2 ctns + 20 pcs' written on one line (loose pieces next to cartons) -> one total quantity."""
    c, p = inv.qty_ctn, inv.qty_pcs
    if not pack or pack <= 1 or c is None or p is None:
        return inv, None
    if abs(c * pack - p) <= 0.01 or p >= pack:  # the same quantity in two units, e.g. 110 CTN = 6,600 PCS
        return inv, None
    total = c * pack + p
    note = (f"Invoice shows {_fmt_num(c)} CTN + {_fmt_num(p)} PCS = {_fmt_num(total)} PCS "
            f"({_fmt_num(_num(total / pack))} CTN at {_fmt_num(pack)} pcs/ctn)")
    return inv.model_copy(update={"qty_pcs": total, "qty_ctn": _num(total / pack)}), note


def match_price_converted(po_vals, inv_vals, pack: Optional[float], prefer: Optional[str] = None):
    """No equal number in both files: compare through pieces per carton.

    Invoice price per PCS x PcsPerCtn = PO price per CTN (or invoice per CTN = PO per PCS x PcsPerCtn).
    Up to half a kyat per piece is allowed for a rounded piece price.
    Returns (basis, PO price in basis, invoice price, PO unit, PO price as printed) or None.
    """
    if not pack:
        return None
    po_ctn, po_pcs = po_vals["CTN"]["price"], po_vals["PCS"]["price"]

    def close(a: float, b: float) -> bool:
        return abs(a - b) <= max(0.01, abs(b) * config.PRICE_TOLERANCE_PCT / 100, 0.5 * pack)

    for inv_unit, v in inv_vals.items():
        ip = v["price"]
        if ip is None:
            continue
        units = [inv_unit] if inv_unit in ("PCS", "CTN") else [u for u in (prefer, "PCS", "CTN") if u in ("PCS", "CTN")]
        for u in dict.fromkeys(units):
            if u == "PCS" and po_ctn is not None and close(ip * pack, po_ctn):
                return "PCS", po_ctn / pack, ip, "CTN", po_ctn
            if u == "CTN" and po_pcs is not None and close(ip, po_pcs * pack):
                return "CTN", po_pcs * pack, ip, "PCS", po_pcs
    return None


def _view(vals, basis: Optional[str], pack: Optional[float], printed_amount: Optional[float]) -> Dict[str, Any]:
    """Quantity, price and amount of a PO or invoice line in BOTH units (CTN and PCS).

    Values worked out with the pieces per carton (or qty x price) are listed in "calc".
    """
    calc: List[str] = []
    q = {u: vals.get(u, {}).get("qty") for u in ("CTN", "PCS")}
    p = {u: vals.get(u, {}).get("price") for u in ("CTN", "PCS")}
    unknown = vals.get("?", {})
    if basis in ("CTN", "PCS"):  # value printed without a unit = the unit being compared
        if q[basis] is None and unknown.get("qty") is not None:
            q[basis] = unknown["qty"]
        if p[basis] is None and unknown.get("price") is not None:
            p[basis] = unknown["price"]
    if pack:
        if q["PCS"] is None and q["CTN"] is not None:
            q["PCS"] = q["CTN"] * pack
            calc.append("pcs")
        elif q["CTN"] is None and q["PCS"] is not None:
            q["CTN"] = q["PCS"] / pack
            calc.append("ctn")
        if p["PCS"] is None and p["CTN"] is not None:
            p["PCS"] = p["CTN"] / pack
            calc.append("price_pcs")
        elif p["CTN"] is None and p["PCS"] is not None:
            p["CTN"] = p["PCS"] * pack
            calc.append("price_ctn")
    amount = printed_amount
    if amount is None:
        for u in [b for b in (basis, "CTN", "PCS") if b in ("CTN", "PCS")]:
            if q[u] is not None and p[u] is not None:
                amount = q[u] * p[u]
                calc.append("amount")
                break
    view: Dict[str, Any] = {"ctn": _num(q["CTN"]), "pcs": _num(q["PCS"]), "price_ctn": _num(p["CTN"]),
                            "price_pcs": _num(p["PCS"]), "amount": _num(amount), "calc": calc}
    if not basis and unknown.get("qty") is not None:
        view["unknown_qty"] = _num(unknown["qty"])
    if pack and view["pcs"] is not None:
        whole = math.floor(view["pcs"] / pack + 1e-9)
        left = _num(view["pcs"] - whole * pack)
        if left:
            view["split"] = [whole, left]  # e.g. 6.3 CTN at 30 pcs/ctn = 6 CTN + 9 PCS
    return view


def packing_qty(view: Optional[Dict[str, Any]], pack: Optional[float]) -> Tuple[Optional[float], Optional[float]]:
    """Packing list quantities: whole cartons in Qty (Ctn); only the loose pieces of a part carton in Qty (Pcs).

    6.3 CTN at 30 pcs/ctn -> (6, 9). Exactly 6 CTN -> (6, None).
    """
    view = view or {}
    ctn, pcs = view.get("ctn"), view.get("pcs")
    if pack:
        total = pcs if pcs is not None else (ctn * pack if ctn is not None else None)
        if total is None:
            return None, None
        total = round(total, 4)
        whole = math.floor(total / pack + 1e-9)
        left = _num(total - whole * pack)
        return whole, (left or None)
    if ctn is not None:
        return _num(ctn), None
    return None, _num(pcs)


def _line_checks(po_line: POLine, inv: InvoiceLine, match: LineMatch, cmp: Dict[str, Any],
                 master_row: Optional[Dict[str, Any]] = None) -> List[Dict[str, str]]:
    checks = []
    desc_status = {"same": "pass", "similar": "info", "different": "warn"}.get(match.description_status, "warn")
    checks.append(_check("Description", desc_status, match.reason))

    pack, pack_src, pack_note = pack_for(po_line, inv, master_row)
    cmp.update(pack=pack, pack_source=pack_src)
    if pack_note:
        checks.append(_check("PcsPerCtn", "info", pack_note))
    if po_line.packing_size and inv.packing_size and pcs_per_carton(po_line.packing_size) != pcs_per_carton(inv.packing_size):
        checks.append(_check("Packing size", "warn",
                             f"PO {po_line.packing_size} vs invoice {inv.packing_size}"))
    inv, mixed = _split_mixed_qty(inv, pack)
    if mixed:
        checks.append(_check("Quantity units", "info", mixed))

    # Price basis: the PO price (per PCS or per CTN) that is the same number as the invoice price.
    po_vals, inv_vals = unit_values(po_line), unit_values(inv)
    basis, po_price, inv_price = match_price_basis(po_vals, inv_vals)
    master_uom = _norm_uom((master_row or {}).get("invoice_uom"))
    if basis:
        checks.append(_check("Unit price", "pass",
                             f"Invoice {_fmt_num(inv_price)} = PO price per {basis} {_fmt_num(po_price)} "
                             f"→ quantity compared in {basis}"))
    elif conv := match_price_converted(po_vals, inv_vals, pack, master_uom):
        # e.g. invoice in PCS, PO in CTN: invoice price per PCS x PcsPerCtn = PO price per CTN
        basis, po_price, inv_price, po_unit, po_unit_price = conv
        other = inv_price * pack if basis == "PCS" else inv_price / pack
        rounded = "" if abs(other - po_unit_price) <= 0.01 else " (piece price rounded)"
        checks.append(_check("Unit price", "pass",
                             f"Invoice {_fmt_num(inv_price)}/{basis} = {_fmt_num(_num(other))}/{po_unit} at "
                             f"{_fmt_num(pack)} pcs/ctn = PO price {_fmt_num(po_unit_price)}/{po_unit}{rounded} "
                             f"→ quantity compared in {basis} ({pack_src})"))
    else:
        po_txt = ", ".join(f"{_fmt_num(v['price'])}/{b}" for b, v in po_vals.items() if v["price"] is not None) or "none"
        inv_txt = ", ".join(f"{_fmt_num(v['price'])}" + (f"/{b}" if b != "?" else "") for b, v in inv_vals.items()
                            if v["price"] is not None) or "none"
        extra = f" (also compared at {_fmt_num(pack)} pcs/ctn)" if pack and pack != 1 else ""
        checks.append(_check("Unit price", "fail",
                             f"Invoice price {inv_txt} does not equal any PO price ({po_txt}){extra}"))
        # Still compare quantity, in the invoice's own unit if known
        basis = next((b for b in ("PCS", "CTN") if inv_vals.get(b, {}).get("qty") is not None), None)
        # ...or in the unit the master data says this supplier invoices in
        if not basis and master_uom in ("PCS", "CTN") and inv_vals.get("?", {}).get("qty") is not None:
            basis = master_uom
            checks.append(_check("Unit", "info", f"Unit not printed on the invoice - master data says this item "
                                                 f"is invoiced in {master_uom}"))

    # Quantity (module 5: ordered vs delivered for this delivery), in the price-basis unit
    if not basis:
        checks.append(_check("Quantity", "warn",
                             f"Cannot tell the unit: PO {_fmt_num(po_line.qty)} {po_line.uom or ''}, "
                             f"invoice {_fmt_num(inv.qty)} {inv.uom or ''} - check manually"))
    else:
        po_q, po_conv = qty_in(po_vals, basis, pack)
        inv_q, inv_conv = qty_in(inv_vals, basis, pack)
        po_q, inv_q = _num(po_q), _num(inv_q)
        note = f" (converted at {_fmt_num(pack)} pcs/ctn, {pack_src})" if (po_conv or inv_conv) else ""
        unit = basis
        if po_q is None or inv_q is None:
            checks.append(_check("Quantity", "warn",
                                 f"No {basis} quantity to compare: PO {_fmt_num(po_line.qty)} {po_line.uom or ''}, "
                                 f"invoice {_fmt_num(inv.qty)} {inv.uom or ''}"))
        elif inv_q > po_q:
            checks.append(_check("Quantity", "fail",
                                 f"Over-delivery: invoice {_fmt_num(inv_q)} {unit} vs PO {_fmt_num(po_q)} {unit} "
                                 f"(+{_fmt_num(_num(inv_q - po_q))}){note}"))
        elif inv_q < po_q:
            checks.append(_check("Quantity", "warn",
                                 f"Partial delivery: invoice {_fmt_num(inv_q)} of PO {_fmt_num(po_q)} {unit}, "
                                 f"balance {_fmt_num(_num(po_q - inv_q))} {unit}{note}"))
        else:
            checks.append(_check("Quantity", "pass", f"{_fmt_num(inv_q)} {unit} matches PO{note}"))
        cmp.update(basis=basis, po_qty=po_q, inv_qty=inv_q, po_price=_num(po_price), inv_price=inv_price)

        # Line amount on the invoice: qty x matched price, in the same unit
        if inv_price is not None and inv_q is not None and inv.amount is not None:
            expected = inv_q * inv_price
            if abs(expected - inv.amount) > max(1.0, abs(expected) * 0.005):
                checks.append(_check("Line amount", "fail",
                                     f"{_fmt_num(inv_q)} {unit} x {_fmt_num(inv_price)} = {_fmt_num(expected)} "
                                     f"but invoice shows {_fmt_num(inv.amount)}"))

    # Both documents in CTN and PCS, with amounts, for the side-by-side view and the packing list
    cmp["po_view"] = _view(po_vals, basis, pack, po_line.amount)
    cmp["inv_view"] = _view(inv_vals, basis, pack, inv.amount)

    if not inv.mfg_date or not inv.exp_date:
        checks.append(_check("MFG/EXP date", "info", "Not on invoice - fill in on the packing list"))
    else:
        try:
            if dt.date.fromisoformat(inv.exp_date) <= dt.date.fromisoformat(inv.mfg_date):
                checks.append(_check("MFG/EXP date", "warn", "EXP date is not after MFG date"))
        except ValueError:
            checks.append(_check("MFG/EXP date", "warn", "Date format not recognised"))

    if inv.unclear:
        checks.append(_check("Readability", "warn", "AI was not confident reading this line - verify against the document"))
    return checks


def invoice_label(invoice: Invoice, k: int = 0) -> str:
    return invoice.invoice_no or (invoice.source_files[0] if invoice.source_files else "") or f"Invoice {k + 1}"


def _line_sig(lines: List[InvoiceLine]):
    return sorted((re.sub(r"[^a-z0-9]", "", l.description.lower()), l.qty, l.unit_price, l.amount) for l in lines)


def group_invoices(files: List[Tuple[str, Invoice]]) -> Tuple[List[Invoice], List[Dict[str, str]]]:
    """Combine what was read from several uploaded files into invoices.

    Files with the same invoice number are pages of one invoice; a file without an invoice number is
    treated as the next page of the file before it. A copy with exactly the same lines is ignored.
    """
    out: List[Invoice] = []
    notices: List[Dict[str, str]] = []
    for name, inv in files:
        key = _alnum(inv.invoice_no)
        target = next((o for o in out if _alnum(o.invoice_no) == key), None) if key else (out[-1] if out else None)
        if target is None:
            inv.source_files = [name]
            out.append(inv)
            continue
        label = invoice_label(target, out.index(target))
        if inv.lines and _line_sig(inv.lines) == _line_sig(target.lines):
            notices.append({**_check("Duplicate copy", "warn", f"{name} has the same lines as {label} "
                                                               f"({target.source_files[0]}) - counted once"),
                            "group": label})
            continue
        target.source_files.append(name)
        target.lines.extend(inv.lines)
        for f in ("supplier_name", "invoice_no", "invoice_date", "po_reference", "currency"):
            if not getattr(target, f) and getattr(inv, f):
                setattr(target, f, getattr(inv, f))
        if inv.total_amount is not None:  # the grand total is usually on the last page
            target.total_amount = inv.total_amount
        target.is_handwritten = target.is_handwritten or inv.is_handwritten
        if inv.notes:
            target.notes = f"{target.notes} | {inv.notes}" if target.notes else inv.notes
    for k, inv in enumerate(out):
        for l in inv.lines:
            l.invoice_ref = invoice_label(inv, k)
        if len(inv.source_files) > 1:
            notices.append({**_check("Pages", "info", f"{len(inv.source_files)} files read as one invoice: "
                                                      + ", ".join(inv.source_files)), "group": invoice_label(inv, k)})
    return out, notices


def _combine_quantity(po_line: POLine, entries: List[Dict[str, Any]], multi: bool) -> None:
    """One PO item on several invoice lines (other invoices or batches): compare the TOTAL with the PO qty."""
    basis = next((e["compare"]["basis"] for e in entries if e["compare"].get("basis")), None)
    pack = next((e["compare"].get("pack") for e in entries if e["compare"].get("pack")), None)
    total: Optional[float] = 0.0
    parts = []
    for e in entries:
        c = e["compare"]
        q = c.get("inv_qty")
        if basis is None or c.get("basis") is None or q is None or (c["basis"] != basis and not pack):
            total = None
            break
        if c["basis"] != basis:
            q = q * pack if basis == "PCS" else q / pack
        total += q
        parts.append(f"{_fmt_num(q)} ({e['invoice_label'] if multi else 'line ' + str(e['invoice_index'] + 1)})")
    po_q = qty_in(unit_values(po_line), basis, pack)[0] if basis else None
    n = len(entries)
    if total is None or po_q is None:
        new = _check("Quantity", "warn", f"This PO item is on {n} invoice lines with different or unknown units - "
                                         f"add them up manually (PO {_fmt_num(po_line.qty)} {po_line.uom or ''})")
    else:
        joined = " + ".join(parts)
        if total > po_q:
            new = _check("Quantity", "fail", f"Over-delivery: {n} invoice lines {joined} = {_fmt_num(total)} {basis} "
                                             f"vs PO {_fmt_num(po_q)} {basis} (+{_fmt_num(total - po_q)})")
        elif total < po_q:
            new = _check("Quantity", "warn", f"Partial delivery: {n} invoice lines {joined} = {_fmt_num(total)} of PO "
                                             f"{_fmt_num(po_q)} {basis}, balance {_fmt_num(po_q - total)} {basis}")
        else:
            new = _check("Quantity", "pass", f"{n} invoice lines {joined} = {_fmt_num(total)} {basis} matches PO")
    for e in entries:
        e["compare"]["total_qty"] = total
        idx = next((k for k, c in enumerate(e["checks"]) if c["check"] == "Quantity"), None)
        if idx is None:
            e["checks"].append(dict(new))
        else:
            e["checks"][idx] = dict(new)


def validate(po: PurchaseOrder, invoices, matches: List[LineMatch], master=None,
             notices: Optional[List[Dict[str, str]]] = None) -> Dict[str, Any]:
    """Check one or more invoices against the PO.

    `matches` index the invoice lines of all invoices in order. `master` is a master_data.MasterContext
    (or None when no master data was uploaded).
    """
    if isinstance(invoices, Invoice):
        invoices = [invoices]
    multi = len(invoices) > 1
    header: List[Dict[str, str]] = []
    for k, invoice in enumerate(invoices):
        for c in _header_checks(po, invoice):
            if multi:
                c["group"] = invoice_label(invoice, k)
            header.append(c)
    header += notices or []

    if master is None:
        header.append(_check("Master data", "info", "No master data uploaded - product descriptions were matched by AI only"))
    else:
        found, n = master.summary()
        header.append(_check("Master data", "pass" if found == n else "info",
                             f"{found} of {n} PO items found in master data ({master.total:,} items)"))

    # Lines of every invoice, in order
    all_lines = [(k, inv, l) for k, inv in enumerate(invoices) for l in inv.lines]
    by_inv = {m.invoice_index: m for m in matches}
    lines: List[Dict[str, Any]] = []
    groups: Dict[int, List[Dict[str, Any]]] = {}
    for i, (k, invoice, inv) in enumerate(all_lines):
        m = by_inv.get(i)
        po_idx = m.po_index if m else None
        if po_idx is not None and not 0 <= po_idx < len(po.lines):
            po_idx = None
        entry: Dict[str, Any] = {"invoice_index": i, "invoice_no": invoice.invoice_no,
                                 "invoice_label": invoice_label(invoice, k) if multi else None,
                                 "invoice": inv.model_dump()}
        if po_idx is None:
            checks = [_check("Product", "fail", (m.reason if m else "Not matched") + " - item is not on the PO")]
            if master is not None:
                mres = master.check_line(None, inv.description, inv.item_code)
                if mres["detail"]:
                    checks.append(_check("Master data", mres["status"], mres["detail"]))
            entry.update(po_index=None, po=None, checks=checks, status="fail")
            lines.append(entry)
            continue
        po_line = po.lines[po_idx]
        mres = master.check_line(po_idx, inv.description, inv.item_code) if master is not None else None
        cmp: Dict[str, Any] = {"basis": None}
        checks = _line_checks(po_line, inv, m, cmp, mres["row"] if mres else None)
        if mres:
            if mres["status"] == "pass":
                checks[0] = _check("Description", "pass", mres["detail"])
            else:
                checks.insert(1, _check("Master data", mres["status"], mres["detail"]))
            issue = master.po_description_issue(po_idx)
            if issue:
                checks.insert(1, _check("PO description", "warn", issue))
        entry.update(po_index=po_idx, po=po_line.model_dump(), checks=checks, compare=cmp)
        lines.append(entry)
        groups.setdefault(po_idx, []).append(entry)

    for po_idx, entries in groups.items():
        if len(entries) > 1:
            _combine_quantity(po.lines[po_idx], entries, multi)

    # Packing list rows: whole cartons, plus the loose pieces of a part carton (6.3 CTN at 30/ctn -> 6 CTN, 9 PCS)
    draft = []
    for e in lines:
        if e["po_index"] is None:
            continue
        po_line, inv = po.lines[e["po_index"]], InvoiceLine.model_validate(e["invoice"])
        cmp = e["compare"]
        qty_ctn, qty_pcs = packing_qty(cmp.get("inv_view"), cmp.get("pack"))
        mrow = master.row(e["po_index"]) if master is not None else None
        draft.append({
            "sap_code": po_line.sap_code or (mrow or {}).get("sap_code") or "",
            "description": po_line.description,
            "packing_size": po_line.packing_size or inv.packing_size or "",
            "mfg_date": inv.mfg_date,
            "exp_date": inv.exp_date,
            "qty_ctn": qty_ctn,
            "qty_pcs": qty_pcs,
            "remarks": "",
            "pcs_per_ctn": cmp.get("pack"),
        })

    storage = "Dry"
    if master is not None:
        temp, temps = master.storage_temperature(list(groups))
        storage = temp or storage
        if len(temps) > 1:
            header.append(_check("Storage temperature", "info",
                                 f"Items need different storage ({', '.join(temps)}) - consider separate packing lists"))

    used_po = set(groups)
    not_delivered = [
        {"po_index": j, "po": l.model_dump()} for j, l in enumerate(po.lines) if j not in used_po
    ]
    report = {
        "overall": "pass",
        "header_checks": header,
        "lines": lines,
        "not_delivered": not_delivered,
        "counts": {},
        "invoice_count": len(invoices),
        "packing_list_draft": {
            "header": {
                "supplier_name": po.supplier_name or (invoices[0].supplier_name if invoices else "") or "",
                "po_no": po.po_no or "",
                "sap_po_no": po.sap_po_no or "",
                "remark": "",
                "deli_date": "",
                "storage_temperature": storage,
            },
            "lines": draft,
        },
    }
    recompute(report)
    return report


def rows_from_deli_notes(po: PurchaseOrder, dos: list, matches: List[List[LineMatch]], master=None) -> Dict[str, Any]:
    """Packing list rows from deli notes: one row per PO item and MFG/EXP batch, with that batch's quantity.

    Quantities follow the packing list rule (whole cartons + loose pieces of a part carton). Pieces per carton come
    from the master data PcsPerCtn, else the packing size. A quantity printed without a unit is taken in the master
    data's "UOM in Deli Note/Invoice", else in the PO line's unit.
    """
    groups: Dict[tuple, Dict[str, Any]] = {}
    unmatched: List[Dict[str, Any]] = []
    notes: List[Dict[str, Any]] = []
    seen_numbers: set = set()
    # PO lines of the same item (e.g. 800 CTN + 12 CTN FOC) are one item: its batches are grouped together,
    # under the item's first PO line.
    first_line: Dict[str, int] = {}
    for j, pl in enumerate(po.lines):
        first_line.setdefault(item_key(pl.sap_code, pl.description), j)
    for d_idx, (do, do_matches) in enumerate(zip(dos, matches)):
        do_id = do.do_no or do.source_file or f"Deli note {d_idx + 1}"
        by_line = {m.invoice_index: m for m in do_matches}
        info = {"do_no": do_id, "file": do.source_file, "lines": len(do.lines), "matched": 0, "dated": 0,
                "skipped": False}
        number = _alnum(do.do_no)
        if number and number in seen_numbers:    # the same deli note again (e.g. its PDF and its Excel): count once
            info["skipped"] = True
            notes.append(info)
            continue
        if number:
            seen_numbers.add(number)
        for i, dl in enumerate(do.lines):
            m = by_line.get(i)
            p = m.po_index if m else None
            if p is None or not 0 <= p < len(po.lines):
                unmatched.append({"do_no": do_id, "description": dl.description, "qty": dl.qty, "uom": dl.uom})
                continue
            po_line = po.lines[p]
            mrow = master.row(p) if master is not None else None
            pack = pack_of(mrow) or pcs_per_carton(po_line.packing_size) or pcs_per_carton(dl.packing_size)
            line, _ = _split_mixed_qty(dl, pack)                   # "2 ctn + 20 pcs" on one line = one total
            vals = unit_values(line)
            pcs, ctn = vals["PCS"]["qty"], vals["CTN"]["qty"]
            if pcs is None and ctn is None:                        # no PCS/CTN printed
                raw = vals.get("?", {}).get("qty")
                unit = _norm_uom((mrow or {}).get("invoice_uom"))
                if unit not in ("PCS", "CTN"):
                    po_u = _norm_uom(po_line.uom)
                    unit = po_u if po_u in ("PCS", "CTN") else ("PCS" if po_line.qty_pcs is not None else "CTN")
                pcs, ctn = (raw, None) if unit == "PCS" else (None, raw)
            if pcs is None and ctn is None:
                continue
            info["matched"] += 1
            info["dated"] += bool(dl.mfg_date or dl.exp_date)
            p = first_line[item_key(po_line.sap_code, po_line.description)]
            g = groups.setdefault((p, dl.mfg_date or "", dl.exp_date or ""),
                                  {"pack": pack, "total_pcs": 0.0, "ctn": 0.0, "pcs": 0.0, "dos": [], "batches": []})
            if pack:
                g["total_pcs"] += pcs if pcs is not None else ctn * pack
            else:
                g["ctn"] += ctn or 0
                g["pcs"] += pcs or 0
            if do_id not in g["dos"]:
                g["dos"].append(do_id)
            if dl.batch_no and dl.batch_no not in g["batches"]:
                g["batches"].append(dl.batch_no)
        notes.append(info)

    rows: List[Dict[str, Any]] = []
    items: Dict[int, Dict[str, Any]] = {}
    for (p, mfg, exp), g in sorted(groups.items(), key=lambda kv: (kv[0][0], kv[0][1], kv[0][2])):
        po_line = po.lines[p]
        mrow = master.row(p) if master is not None else None
        if g["pack"]:
            qty_ctn, qty_pcs = packing_qty({"pcs": g["total_pcs"]}, g["pack"])
        else:
            qty_ctn, qty_pcs = _num(g["ctn"]) or None, _num(g["pcs"]) or None
        rows.append({"po_index": p, "sap_code": po_line.sap_code or (mrow or {}).get("sap_code") or "",
                     "description": po_line.description, "packing_size": po_line.packing_size or "",
                     "mfg_date": mfg or None, "exp_date": exp or None, "qty_ctn": qty_ctn, "qty_pcs": qty_pcs,
                     "remarks": "", "pcs_per_ctn": g["pack"], "deli_notes": g["dos"], "batch_no": ", ".join(g["batches"])})
        it = items.setdefault(p, {"po_index": p, "sap_code": rows[-1]["sap_code"], "description": po_line.description,
                                  "batches": 0, "dated": False})
        it["batches"] += 1
        it["dated"] = it["dated"] or bool(mfg or exp)
    return {"rows": rows, "items": list(items.values()), "deli_notes": notes, "unmatched": unmatched}


def _header_checks(po: PurchaseOrder, invoice: Invoice) -> List[Dict[str, str]]:
    header: List[Dict[str, str]] = []

    # PO number referenced on the invoice
    ref = _alnum(invoice.po_reference)
    po_ids = [x for x in (_alnum(po.po_no), _alnum(po.sap_po_no)) if x]
    if not ref:
        header.append(_check("PO reference", "warn", "No PO number found on the invoice"))
    elif any(p in ref or ref in p for p in po_ids):
        header.append(_check("PO reference", "pass", f"Invoice references {invoice.po_reference}"))
    else:
        header.append(_check("PO reference", "fail",
                             f"Invoice references {invoice.po_reference}, PO is {po.po_no or ''} {po.sap_po_no or ''}".strip()))

    # Supplier name
    if po.supplier_name and invoice.supplier_name:
        a, b = _alnum(po.supplier_name), _alnum(invoice.supplier_name)
        ratio = difflib.SequenceMatcher(None, a, b).ratio()
        if a in b or b in a or ratio >= 0.6:
            header.append(_check("Supplier", "pass", f"{invoice.supplier_name}"))
        else:
            header.append(_check("Supplier", "warn", f"PO: {po.supplier_name} / Invoice: {invoice.supplier_name}"))

    if po.currency and invoice.currency and _alnum(po.currency) != _alnum(invoice.currency):
        header.append(_check("Currency", "warn", f"PO {po.currency} vs invoice {invoice.currency}"))

    # Invoice total vs sum of lines
    amounts = [l.amount for l in invoice.lines if l.amount is not None]
    if invoice.total_amount is not None and amounts:
        s = sum(amounts)
        if abs(s - invoice.total_amount) > max(1.0, invoice.total_amount * 0.005):
            header.append(_check("Invoice total", "warn",
                                 f"Sum of lines {_fmt_num(s)} vs total {_fmt_num(invoice.total_amount)} (discount/tax?)"))
        else:
            header.append(_check("Invoice total", "pass", f"{_fmt_num(invoice.total_amount)}"))

    if invoice.is_handwritten:
        header.append(_check("Document", "info", "Handwritten invoice - double-check figures marked unclear"))
    if invoice.notes:
        header.append(_check("AI notes", "info", invoice.notes))
    return header
