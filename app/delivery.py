"""Delivery check (modules 5 and 7).

Step 1: the supplier invoice and the deli note (delivery order) are compared, item by item.
Step 2: the delivered (deli note) quantities are deducted from the PO, also when the invoice differs - suppliers
deliver part of an order at a time; a difference is shown as a warning. For each PO item: ordered qty, each delivery
(uploaded now + saved earlier for the same PO), cumulative delivered, remaining balance and progress %.
Quantities are compared in the PO line's unit (PCS or CTN); the other unit is converted with pieces per carton.
"""
from typing import Any, Dict, List, Optional

from . import db
from .master_data import similarity
from .schemas import DeliveryOrder, Invoice, LineMatch, PurchaseOrder
from .validation import (_alnum, _check, _fmt_num, _norm_uom, _num, _split_mixed_qty, _worst, invoice_label,
                         item_key, pcs_per_carton, qty_in, rows_from_deli_notes, unit_values)

PL_FIELDS = ("sap_code", "description", "packing_size", "mfg_date", "exp_date", "qty_ctn", "qty_pcs", "remarks",
             "pcs_per_ctn")


def _ordinal(n: int) -> str:
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def packing_list_draft(po: PurchaseOrder, dos: List[DeliveryOrder], matches: List[List[LineMatch]], master,
                       report: Dict[str, Any], invoices: Optional[List[Invoice]] = None) -> Dict[str, Any]:
    """The packing list to WH for this delivery, from its deli notes (what arrived).

    One row per PO item and MFG/EXP batch with that batch's quantity (whole cartons + loose pcs). The header takes
    the deli note date, the storage temperature from the master data, and a remark from the delivery count
    ("1st Time Delivery", ... "Final Delivery" when the PO is complete, "Full Delivery" when one delivery did it).
    """
    built = rows_from_deli_notes(po, dos, matches, master)
    lines = [{k: r.get(k) for k in PL_FIELDS} for r in built["rows"]]
    # Remarks printed on the invoice / deli note (e.g. "1.5%, FOC -INV-000307 (12 CTN)") go on the item's first row
    remark_of: Dict[int, str] = {}
    for it in report.get("items") or []:
        text = "; ".join(it.get("doc_remarks") or [])
        for j in it.get("po_indexes") or [it.get("po_index")]:
            remark_of[j] = text
    done: set = set()
    for r, line in zip(built["rows"], lines):
        text = remark_of.get(r["po_index"])
        if text and r["po_index"] not in done:
            line["remarks"] = text
            done.add(r["po_index"])
    storage = "Dry"
    if master is not None and built["rows"]:
        temp, _ = master.storage_temperature(sorted({r["po_index"] for r in built["rows"]}))
        storage = temp or storage
    dates = sorted(d.do_date for d in dos if d.do_date)
    n = len(report.get("previous_dos") or []) + 1
    complete = (report.get("progress") or 0) >= 100
    remark = ("Full Delivery" if n == 1 else "Final Delivery") if complete else f"{_ordinal(n)} Time Delivery"
    supplier = po.supplier_name or next((d.supplier_name for d in dos if d.supplier_name), None) \
        or next((i.supplier_name for i in invoices or [] if i.supplier_name), None) or ""
    return {"header": {"supplier_name": supplier, "po_no": po.po_no or "", "sap_po_no": po.sap_po_no or "",
                       "remark": remark, "deli_date": dates[-1] if dates else "", "storage_temperature": storage},
            "lines": lines}

EPS = 1e-6
ITEM_STATUS = {"over": "fail", "complete": "pass", "partial": "info", "open": "info", "unknown": "warn"}


def _line_unit(po_line) -> str:
    u = _norm_uom(po_line.uom)
    if u in ("PCS", "CTN"):
        return u
    if po_line.qty_pcs is not None:
        return "PCS"
    if po_line.qty_ctn is not None:
        return "CTN"
    return u or "UNIT"


def _qty_as(line, unit: str, pack: Optional[int]):
    """Quantity of a PO/DO line in `unit` -> (qty, converted, assumed_unit)."""
    if unit in ("PCS", "CTN"):
        vals = unit_values(line)
        known = vals.get("PCS", {}).get("qty") is not None or vals.get("CTN", {}).get("qty") is not None
        q, conv = qty_in(vals, unit, pack)
        return q, conv, (q is not None and not known)
    return line.qty, False, False


def _convert(qty: Optional[float], from_u: Optional[str], to_u: str, pack: Optional[int]) -> Optional[float]:
    if qty is None:
        return None
    if from_u == to_u or not from_u:
        return qty
    if pack and from_u == "CTN" and to_u == "PCS":
        return qty * pack
    if pack and from_u == "PCS" and to_u == "CTN":
        return qty / pack
    return None


def _other_unit(qty: Optional[float], unit: str, pack: Optional[int]) -> Optional[Dict[str, Any]]:
    if qty is None or not pack or unit not in ("PCS", "CTN"):
        return None
    return {"qty": round(qty / pack, 2), "unit": "CTN"} if unit == "PCS" else {"qty": qty * pack, "unit": "PCS"}


def _both_units(qty: Optional[float], unit: str, pack: Optional[float]) -> str:
    """'325 CTN (32,500 PCS)'."""
    alt = _other_unit(qty, unit, pack)
    return f"{_fmt_num(qty)} {unit}" + (f" ({_fmt_num(_num(alt['qty']))} {alt['unit']})" if alt and pack != 1 else "")


def _raw(line) -> Optional[float]:
    """The quantity number as printed on the line, whatever its unit."""
    for v in (line.qty, line.qty_ctn, line.qty_pcs):
        if v is not None:
            return v
    return None


def _printed_unit(line) -> Optional[str]:
    """PCS or CTN when the line prints its unit, otherwise None."""
    vals = unit_values(line)
    printed = [u for u in ("PCS", "CTN") if vals[u]["qty"] is not None]
    return printed[0] if len(printed) == 1 else None


def _written(line, unit: str) -> Optional[str]:
    """How the quantity is printed, when that isn't simply in `unit` (shown under the compared quantity)."""
    vals = unit_values(line)
    printed = [u for u in ("PCS", "CTN") if vals[u]["qty"] is not None]
    if unit in printed:
        return None
    if printed:
        return f"{_fmt_num(vals[printed[0]]['qty'])} {printed[0]}"
    raw = vals.get("?", {}).get("qty")
    if raw is None:
        return None
    return f"{_fmt_num(raw)} {line.uom}" if line.uom else f"{_fmt_num(raw)} (no unit printed)"


def _mixed_written(line) -> str:
    """Cartons and loose pieces printed on one line: '94 CTN + 9 PCS'."""
    return f"{_fmt_num(line.qty_ctn)} CTN + {_fmt_num(line.qty_pcs)} PCS"


def _qty_label(x: Dict[str, Any], unit: str) -> Optional[str]:
    """A document line's quantity for a remark: as printed when its unit is printed ('189 PCS')."""
    if x.get("mixed"):
        return x["mixed"]
    if x["printed"] and x["raw"] is not None:
        return f"{_fmt_num(x['raw'])} {x['printed']}"
    return f"{_fmt_num(x['qty'])} {unit}" if x["qty"] is not None else None


def _unit_mixup(r_inv: Optional[float], r_deli: Optional[float], pack: Optional[float]) -> Optional[tuple]:
    """Invoice and deli note differ: is it the same quantity, one written in PCS and the other in CTN?

    e.g. invoice 17,000 and deli note 170 at 100 pcs/ctn: 170 CTN = 17,000 PCS. Returns
    (invoice unit, deli note unit) - the larger number is the pieces - or None.
    """
    if not pack or pack <= 1 or not r_inv or not r_deli or abs(r_inv - r_deli) <= EPS:
        return None
    big, small = max(r_inv, r_deli), min(r_inv, r_deli)
    if abs(small * pack - big) > max(0.01, big * 1e-6):
        return None
    return ("PCS", "CTN") if r_inv == big else ("CTN", "PCS")


def _price_unit(inv_line, po_line, pack: Optional[float]) -> Optional[str]:
    """PCS or CTN when the invoice price is the PO price per piece or per carton (2% rounding allowed)."""
    price = getattr(inv_line, "unit_price", None)
    if not price or not pack or pack <= 1:
        return None
    vals = unit_values(po_line)
    po_ctn, po_pcs = vals["CTN"]["price"], vals["PCS"]["price"]
    if po_ctn is None and po_pcs is not None:
        po_ctn = po_pcs * pack
    if po_pcs is None and po_ctn is not None:
        po_pcs = po_ctn / pack
    near = lambda a, b: b is not None and abs(a - b) <= max(0.01, abs(b) * 0.02)  # noqa: E731
    if near(price, po_pcs) and not near(price, po_ctn):
        return "PCS"
    if near(price, po_ctn) and not near(price, po_pcs):
        return "CTN"
    return None


def _resolve_units(lines: List[Dict[str, Any]], doc_key: str, doc_name: str, other_name: str,
                   items: List[Dict[str, Any]], po: PurchaseOrder, doc_units: Optional[List[Optional[str]]],
                   other_totals: Dict[int, float], use_price: bool) -> None:
    """Quantities printed without PCS or CTN: decide the unit from evidence, then for the whole document.

    Evidence for a line, strongest first: its price is the PO price per PCS/CTN (invoices); read one way it
    equals the other document; the master data's "UOM in Deli Note/Invoice"; read the other way it would be far
    more than ordered. A document writes all its quantities the same way, so lines without evidence take the
    unit decided for the document's other lines (e.g. invoice "17,000" = 170 CTN matched the deli note as PCS,
    so its "20,500" is 20,500 PCS = 205 CTN too). Lines are updated in place.
    """
    todo = [x for x in lines if x["assumed"] and x["raw"] is not None and items[x["pidx"]]["unit"] in ("PCS", "CTN")
            and items[x["pidx"]]["pack"] and items[x["pidx"]]["pack"] > 1]
    if not todo:
        return
    per_item = {}
    for x in lines:
        per_item[x["pidx"]] = per_item.get(x["pidx"], 0) + 1
    decided: Dict[int, tuple] = {}
    for x in todo:
        p = x["pidx"]
        it = items[p]
        cand = {uu: _num(_convert(x["raw"], uu, it["unit"], it["pack"])) for uu in ("PCS", "CTN")}
        j = x.get("po_line", p)   # the PO line it was matched to (an item can have several PO lines)
        master_unit = _norm_uom(doc_units[j]) if doc_units and j < len(doc_units) else None
        total = other_totals.get(p)
        hits = [uu for uu in cand if total is not None and abs(cand[uu] - total) <= 1e-4]
        fits = [uu for uu in cand if it["ordered"] and cand[uu] <= it["ordered"] * 1.1 + EPS]
        if use_price and (pu := _price_unit(x["line"], po.lines[j], it["pack"])):
            decided[id(x)] = (pu, f"its price is the PO price per {pu}")
        elif per_item[p] == 1 and len(hits) == 1:
            decided[id(x)] = (hits[0], f"matches the {other_name}")
        elif master_unit in ("PCS", "CTN"):
            decided[id(x)] = (master_unit, "master data UOM in Deli Note/Invoice")
        elif len(fits) == 1:
            other = "CTN" if fits[0] == "PCS" else "PCS"
            decided[id(x)] = (fits[0], f"as {other} it would be far more than ordered")
    units_by_doc: Dict[str, set] = {}
    for x in todo:
        if id(x) in decided:
            units_by_doc.setdefault(x[doc_key], set()).add(decided[id(x)][0])
    for x in todo:
        doc_units_seen = units_by_doc.get(x[doc_key], set())
        if id(x) not in decided and len(doc_units_seen) == 1:
            uu = next(iter(doc_units_seen))
            decided[id(x)] = (uu, f"same {doc_name}: its other lines are in {uu}")
    for x in todo:
        if id(x) not in decided:
            continue
        uu, reason = decided[id(x)]
        it = items[x["pidx"]]
        x["qty"] = _num(_convert(x["raw"], uu, it["unit"], it["pack"]))
        x["conv"], x["assumed"] = uu != it["unit"], False
        x["written"] = f"{_fmt_num(x['raw'])}, no unit printed: read as {uu} ({reason})"


def build_report(po: PurchaseOrder, dos: List[DeliveryOrder], matches: List[List[LineMatch]],
                 previous_rows: List[Dict[str, Any]], packs: Optional[List[Optional[float]]] = None,
                 invoices: Optional[List[Invoice]] = None, inv_matches: Optional[List[LineMatch]] = None,
                 notices: Optional[List[Dict[str, str]]] = None,
                 doc_units: Optional[List[Optional[str]]] = None) -> Dict[str, Any]:
    """Delivery check.

    Step 1: supplier invoice(s) vs deli note(s), item by item (description and quantity).
    Step 2: the deli note quantities (what arrived) are deducted from the PO balance, also when the invoice
    differs (partial delivery) - the difference stays a warning - together with
    deliveries saved earlier for the same PO.

    `packs`: pieces per carton per PO line from the master data (PcsPerCtn); packing size is the fallback.
    `invoices`: None = old flow without invoices (deli note quantities are counted directly).
    `inv_matches`: PO line per invoice line, indexed over the lines of all invoices in order.
    """
    pkey = db.po_key(po.po_no, po.sap_po_no)
    po_ids = [x for x in (_alnum(po.po_no), _alnum(po.sap_po_no)) if x]

    # One item per product: PO lines of the same item (e.g. 800 CTN + 12 CTN replacement stock / FOC) are added
    # together, so the deliveries of that item are deducted from the whole ordered quantity.
    items: List[Dict[str, Any]] = []
    item_of: List[int] = []   # PO line -> item
    for j, pl in enumerate(po.lines):
        master_pack = packs[j] if packs and j < len(packs) else None
        pack = master_pack or pcs_per_carton(pl.packing_size)
        pack_src = "PcsPerCtn in master data" if master_pack else (f"packing size {pl.packing_size}" if pack else "")
        unit = _line_unit(pl)
        ordered, _, _ = _qty_as(pl, unit, pack)
        key = item_key(pl.sap_code, pl.description)
        same = next((k for k, it in enumerate(items) if it["key"] == key), None)
        if same is not None:
            it = items[same]
            q = _convert(ordered, unit, it["unit"], it["pack"] or pack)
            if ordered is None or q is not None:
                it["po_indexes"].append(j)
                it["po_lines"].append({"po_index": j, "ordered": _num(q), "remark": (pl.remark or "").strip()})
                it["ordered"] = None if it["ordered"] is None or q is None else _num(it["ordered"] + q)
                item_of.append(same)
                continue
        item_of.append(len(items))
        items.append({"po_index": j, "po_indexes": [j], "sap_code": pl.sap_code, "description": pl.description,
                      "packing_size": pl.packing_size, "pack": pack, "pack_src": pack_src, "unit": unit,
                      "ordered": ordered,
                      "po_lines": [{"po_index": j, "ordered": ordered, "remark": (pl.remark or "").strip()}],
                      "doc_remarks": [], "key": key, "deliveries": []})

    def po_ref_check(ref_text: Optional[str], doc: str) -> Dict[str, str]:
        ref = _alnum(ref_text)
        if not ref:
            return _check("PO reference", "warn", f"No PO number found on the {doc}")
        if any(p in ref or ref in p for p in po_ids):
            return _check("PO reference", "pass", f"References {ref_text}")
        return _check("PO reference", "fail",
                      f"References {ref_text}, PO is {po.po_no or ''} {po.sap_po_no or ''}".strip())

    do_reports: List[Dict[str, Any]] = []
    save_rows: List[Dict[str, Any]] = []
    unmatched: List[Dict[str, Any]] = []
    do_lines: List[Dict[str, Any]] = []
    seen: set = set()
    previous_by_do = {}
    for r in previous_rows:
        previous_by_do.setdefault(db._norm_do(r["do_no"]), r)

    # ---- deli notes: lines matched to PO items (deducted in step 2)
    for d_idx, (do, do_matches) in enumerate(zip(dos, matches)):
        do_id = do.do_no or do.source_file or f"DO {d_idx + 1}"
        norm = _alnum(do_id)
        checks: List[Dict[str, str]] = []
        rep = {"do_no": do_id, "do_date": do.do_date, "file": do.source_file, "supplier": do.supplier_name,
               "po_reference": do.po_reference, "is_handwritten": do.is_handwritten, "notes": do.notes,
               "lines": len(do.lines), "matched": 0, "counted": 0, "skipped": False, "checks": checks}
        if norm in seen:
            checks.append(_check("Duplicate", "warn", f"{do_id} was uploaded more than once - counted once"))
            rep["skipped"] = True
            rep["status"] = "warn"
            do_reports.append(rep)
            continue
        seen.add(norm)
        if norm in previous_by_do:
            prev = previous_by_do[norm]
            checks.append(_check("History", "info",
                                 f"{do_id} was already saved on {prev['check_created_at'][:10]} - this upload replaces it"))
        checks.append(po_ref_check(do.po_reference, "deli note"))
        if do.is_handwritten:
            checks.append(_check("Document", "info", "Handwritten deli note - verify figures marked unclear"))
        if do.notes:
            checks.append(_check("AI notes", "info", do.notes))

        by_line = {m.invoice_index: m for m in do_matches}
        for i, dl in enumerate(do.lines):
            m = by_line.get(i)
            po_line = m.po_index if m else None
            if po_line is None or not 0 <= po_line < len(po.lines):
                unmatched.append({"source": "Deli note", "do_no": do_id, "description": dl.description, "qty": dl.qty,
                                  "uom": dl.uom, "reason": m.reason if m else "Not matched"})
                checks.append(_check("Item", "fail", f"{dl.description}: not on the PO"))
                continue
            pidx = item_of[po_line]
            it = items[pidx]
            src = dl
            dl, mixed = _split_mixed_qty(src, it["pack"])   # "94 CTN + 9 PCS" on one line = 94.3 CTN
            q, conv, assumed = _qty_as(dl, it["unit"], it["pack"])
            if q is None:
                checks.append(_check("Quantity", "warn",
                                     f"{dl.description}: cannot read the delivered quantity in {it['unit']}"))
                continue
            if assumed and dl.uom:
                checks.append(_check("Unit", "warn",
                                     f"{dl.description}: unit '{dl.uom}' is not PCS/CTN - counted as {it['unit']}"))
            if dl.unclear:
                checks.append(_check("Readability", "warn",
                                     f"{dl.description}: AI was not confident reading this line"))
            rep["matched"] += 1
            do_lines.append({"rep": rep, "do_no": do_id, "do_date": do.do_date, "pidx": pidx, "po_line": po_line,
                             "qty": q, "conv": conv, "line": dl, "raw": q if mixed else _raw(dl), "printed": _printed_unit(dl),
                             "assumed": assumed, "mixed": _mixed_written(src) if mixed else None,
                             "written": _mixed_written(src) if mixed else _written(dl, it["unit"])})
        do_reports.append(rep)

    # ---- supplier invoices: lines matched to PO items
    use_invoices = invoices is not None
    inv_reports: List[Dict[str, Any]] = []
    inv_lines: List[Dict[str, Any]] = []
    header: List[Dict[str, str]] = [n for n in (notices or []) if not n.get("group")]
    if use_invoices:
        by_inv = {m.invoice_index: m for m in (inv_matches or [])}
        i = -1
        for k, inv in enumerate(invoices):
            label = invoice_label(inv, k)
            checks = [po_ref_check(inv.po_reference, "invoice")]
            checks += [{kk: v for kk, v in n.items() if kk != "group"} for n in (notices or []) if n.get("group") == label]
            if inv.is_handwritten:
                checks.append(_check("Document", "info", "Handwritten invoice - verify figures marked unclear"))
            if inv.notes:
                checks.append(_check("AI notes", "info", inv.notes))
            rep = {"invoice_no": label, "invoice_date": inv.invoice_date, "files": inv.source_files,
                   "total": inv.total_amount, "currency": inv.currency, "lines": len(inv.lines), "matched": 0,
                   "checks": checks}
            for src in inv.lines:
                i += 1
                m = by_inv.get(i)
                po_line = m.po_index if m else None
                if po_line is None or not 0 <= po_line < len(po.lines):
                    unmatched.append({"source": "Invoice", "do_no": label, "description": src.description,
                                      "qty": src.qty, "uom": src.uom, "reason": m.reason if m else "Not matched"})
                    checks.append(_check("Item", "fail", f"{src.description}: not on the PO"))
                    continue
                pidx = item_of[po_line]
                it = items[pidx]
                line, mixed = _split_mixed_qty(src, it["pack"])
                q, _, assumed = _qty_as(line, it["unit"], it["pack"])
                if line.unclear:
                    checks.append(_check("Readability", "warn",
                                         f"{line.description}: AI was not confident reading this line"))
                rep["matched"] += 1
                inv_lines.append({"label": label, "pidx": pidx, "po_line": po_line, "qty": q, "line": line,
                                  "raw": q if mixed else _raw(line), "printed": _printed_unit(line), "assumed": assumed,
                                  "mixed": _mixed_written(src) if mixed else None,
                                  "written": _mixed_written(src) if mixed else _written(line, it["unit"])})
            rep["status"] = _worst([c["status"] for c in checks])
            inv_reports.append(rep)
        if not invoices:
            header.append(_check("Supplier invoice", "warn",
                                 "No supplier invoice uploaded - deli note quantities were deducted without the invoice check"))

    # ---- quantities printed without a unit: decide PCS or CTN from evidence, for the whole document
    def known_totals(lines: List[Dict[str, Any]]) -> Dict[int, float]:
        out: Dict[int, float] = {}
        for x in lines:
            if not x["assumed"] and x["qty"] is not None:
                out[x["pidx"]] = out.get(x["pidx"], 0) + x["qty"]
        return out
    if use_invoices and invoices:
        _resolve_units(inv_lines, "label", "invoice", "deli note", items, po, doc_units, known_totals(do_lines), True)
    _resolve_units(do_lines, "do_no", "deli note", "invoice", items, po, doc_units, known_totals(inv_lines), False)

    # ---- step 1: invoice vs deli note, per PO item
    reconcile: List[Dict[str, Any]] = []
    if use_invoices and invoices:
        counted = set()
        for p in sorted({x["pidx"] for x in do_lines} | {x["pidx"] for x in inv_lines}):
            it = items[p]
            dls = [x for x in do_lines if x["pidx"] == p]
            ils = [x for x in inv_lines if x["pidx"] == p]
            dq = sum(x["qty"] for x in dls) if dls and all(x["qty"] is not None for x in dls) else None
            iq = sum(x["qty"] for x in ils) if ils and all(x["qty"] is not None for x in ils) else None
            u, pack = it["unit"], it["pack"]
            other_u = "CTN" if u == "PCS" else "PCS"
            def written(lines):
                """How the lines print their quantities, when any isn't simply in the PO unit: every part."""
                if not any(x["written"] for x in lines):
                    return None
                return " + ".join(x["written"] or f"{_fmt_num(x['qty'])} {u}" for x in lines)
            inv_written, deli_written = written(ils), written(dls)
            # The quantity as written (whatever the unit), and whether the document printed no unit at all
            r_inv = sum(x["raw"] for x in ils) if ils and all(x["raw"] is not None for x in ils) else None
            r_deli = sum(x["raw"] for x in dls) if dls and all(x["raw"] is not None for x in dls) else None
            inv_unitless = bool(ils) and all(x["assumed"] for x in ils)
            deli_unitless = bool(dls) and all(x["assumed"] for x in dls)

            def said(q, unitless, raw):
                """How a note names a document's quantity: no unit printed -> say so, don't pretend it's CTN."""
                return f"{_fmt_num(raw)}, no unit printed" if unitless and raw is not None else _both_units(q, u, pack)

            def readings(q, unitless, raw):
                """Quantity in the PO unit: one reading, or two (as PCS and as CTN) when no unit is printed."""
                if unitless and raw is not None and pack and pack > 1 and u in ("PCS", "CTN"):
                    return [(_num(_convert(raw, uu, u, pack)), uu) for uu in (u, other_u)]
                return [(q, None)]

            # The deli note is what physically arrived: its quantity is deducted from the PO even when the invoice
            # differs (suppliers deliver part of an order at a time). A difference is a warning to follow up.
            if not ils:
                state, status = "no_invoice", "warn"
                note = (f"On the deli note ({said(dq, deli_unitless, r_deli)}) but not on the supplier invoice - "
                        f"the delivered quantity is deducted from the PO; ask the supplier to invoice it")
                counted.add(p)
            elif not dls:
                state, status = "no_deli", "fail"
                note = f"On the invoice ({said(iq, inv_unitless, r_inv)}) but not on any deli note - nothing delivered"
            elif dq is None:
                state, status = "unknown", "warn"
                note = "The delivered quantity could not be read on the deli note - not deducted, check manually"
            elif iq is None:
                state, status = "unknown", "warn"
                note = (f"The invoice quantity could not be read - the delivered {_both_units(dq, u, pack)} is "
                        f"deducted from the PO, check the invoice")
                counted.add(p)
            elif abs(dq - iq) <= 1e-4:
                state, status = "match", "pass"
                note = f"Invoice and deli note agree: {_both_units(dq, u, pack)} - deducted from the PO"
                counted.add(p)
            else:
                # Not the same number: one document may count pieces and the other cartons. Compare them
                # through pieces per carton (master data PcsPerCtn), e.g. invoice 17,000 PCS = deli note 170 CTN.
                # 1) A quantity printed without a unit is tried as PCS and as CTN (invoice "17,000" = 170 CTN).
                found = next(((a, ua, b, ub) for a, ua in readings(iq, inv_unitless, r_inv)
                              for b, ub in readings(dq, deli_unitless, r_deli)
                              if a is not None and b is not None and abs(a - b) <= 1e-4), None)
                # 2) Both print a unit but one is really the other unit (invoice "17,000 CTN" = deli note 170 CTN)
                same_kind = len({x["printed"] for x in ils}) == 1 and len({x["printed"] for x in dls}) == 1
                mix = _unit_mixup(r_inv, r_deli, pack) if same_kind and not found else None
                if found:
                    iq, inv_u, dq, deli_u = found
                    if deli_u:   # the deli note printed no unit: deduct it in the reading that agrees
                        for x in dls:
                            x["qty"] = _num(_convert(x["raw"], deli_u, u, pack))
                            x["conv"] = deli_u != u
                    read = []
                    if inv_u:
                        inv_written = f"{_fmt_num(r_inv)}, no unit printed: read as {inv_u}"
                        read.append(f"invoice {_fmt_num(r_inv)} read as {inv_u}")
                    if deli_u:
                        deli_written = f"{_fmt_num(r_deli)}, no unit printed: read as {deli_u}"
                        read.append(f"deli note {_fmt_num(r_deli)} read as {deli_u}")
                    state, status = "match", "pass"
                    note = (f"No unit printed - {' and '.join(read)} = {_both_units(iq, u, pack)} at "
                            f"{_fmt_num(pack)} pcs/ctn ({it['pack_src']}): invoice and deli note agree, deducted "
                            f"from the PO")
                    counted.add(p)
                elif mix:
                    inv_u, deli_u = mix
                    for x in dls:   # deduct the deli note's quantity in the PO unit
                        x["qty"] = _num(_convert(x["raw"], deli_u, u, pack))
                        x["conv"] = deli_u != u
                    iq, dq = _num(_convert(r_inv, inv_u, u, pack)), _num(_convert(r_deli, deli_u, u, pack))
                    if inv_u != u:   # show how it was written when that isn't the compared unit
                        inv_written = f"{_fmt_num(r_inv)} {inv_u}"
                    if deli_u != u:
                        deli_written = f"{_fmt_num(r_deli)} {deli_u}"
                    state, status = "match", "pass"
                    note = (f"Invoice {_fmt_num(r_inv)} {inv_u} = deli note {_fmt_num(r_deli)} {deli_u} at "
                            f"{_fmt_num(pack)} pcs/ctn ({it['pack_src']}) - agree, {_both_units(dq, u, pack)} "
                            f"deducted from the PO")
                    counted.add(p)
                else:
                    # Different quantities: the delivered (deli note) quantity is still deducted - a partial
                    # delivery is normal - and the difference is shown so the invoice can be followed up.
                    state, status = "mismatch", "warn"
                    counted.add(p)
                    also = (f", also when converted at {_fmt_num(pack)} pcs/ctn ({it['pack_src']})"
                            if pack and pack > 1 else "")
                    deducted = f"the delivered {_both_units(dq, u, pack)} is deducted from the PO"
                    diff = _both_units(_num(abs(iq - dq)), u, pack)
                    if inv_unitless or deli_unitless:
                        # a quantity without a unit has no single "difference": it was tried as PCS and as CTN
                        note = (f"Invoice {said(iq, inv_unitless, r_inv)} vs deli note "
                                f"{said(dq, deli_unitless, r_deli)}: not the same as PCS or as CTN{also} - "
                                f"{deducted}; check the invoice")
                    elif iq > dq:
                        note = (f"Invoice {_both_units(iq, u, pack)} vs deli note {_both_units(dq, u, pack)}: "
                                f"{diff} invoiced but not delivered yet (partial delivery) - {deducted}")
                    else:
                        note = (f"Deli note {_both_units(dq, u, pack)} is {diff} more than the invoice "
                                f"{_both_units(iq, u, pack)} - {deducted}; ask the supplier for a corrected invoice")
            sim = max((similarity(a["line"].description, b["line"].description) for a in ils for b in dls), default=None)
            if sim is None:
                desc_state, desc_status = None, None
            elif sim >= 0.97:
                desc_state, desc_status = "same", "pass"
            elif sim >= 0.8:
                desc_state, desc_status = "similar", "pass"
            else:
                desc_state, desc_status = "different", "warn"
            reconcile.append({
                "po_index": p, "description": it["description"], "sap_code": it["sap_code"], "unit": u,
                "pack": it["pack"], "pack_src": it["pack_src"], "invoice_qty": iq, "deli_qty": dq,
                "invoice_alt": _other_unit(iq, u, it["pack"]), "deli_alt": _other_unit(dq, u, it["pack"]),
                "invoice_written": inv_written, "deli_written": deli_written,
                "invoice_desc": list(dict.fromkeys(x["line"].description for x in ils)),
                "deli_desc": list(dict.fromkeys(x["line"].description for x in dls)),
                "invoice_lines": len(ils), "deli_lines": len(dls),
                "invoices": sorted({x["label"] for x in ils}), "deli_notes": sorted({x["do_no"] for x in dls}),
                "state": state, "status": status, "note": note, "desc_state": desc_state, "desc_status": desc_status,
                "counted": p in counted,
            })
    else:
        counted = {x["pidx"] for x in do_lines}  # old flow: deli note quantities count directly

    # ---- step 2: deduct the delivered (deli note) quantities from the PO
    for x in do_lines:
        if x["pidx"] not in counted:
            continue
        it, dl = items[x["pidx"]], x["line"]
        x["rep"]["counted"] += 1
        it["deliveries"].append({"do_no": x["do_no"], "do_date": x["do_date"], "qty": x["qty"], "source": "upload",
                                 "converted": x["conv"], "unclear": dl.unclear, "batch_no": dl.batch_no,
                                 "mfg_date": dl.mfg_date, "exp_date": dl.exp_date})
        save_rows.append({"po_key": pkey, "do_no": x["do_no"], "do_date": x["do_date"], "item_key": it["key"],
                          "sap_code": it["sap_code"], "description": it["description"], "qty": x["qty"],
                          "unit": it["unit"]})
    for rep in do_reports:
        if not rep["skipped"] and use_invoices and invoices and rep["matched"] > rep["counted"]:
            rep["checks"].append(_check("Not deducted", "warn",
                                        f"{rep['matched'] - rep['counted']} line(s) not deducted - "
                                        f"the delivered quantity could not be read"))
        rep.setdefault("status", None)
        if not rep["skipped"]:
            rep["status"] = _worst([c["status"] for c in rep["checks"]])

    # Remarks printed on the invoice / deli note lines (e.g. "1.5%, FOC -INV-000307"), per item. When the item has
    # several lines on that document the remark is for one part of it, so that part's quantity is added: "(12 CTN)".
    for lines in (inv_lines, do_lines):
        for x in lines:
            text = " ".join((x["line"].remark or "").split())
            if not text:
                continue
            it = items[x["pidx"]]
            seen_texts = it.setdefault("_remark_texts", set())
            if text.lower() in seen_texts:
                continue
            seen_texts.add(text.lower())
            parts = sum(1 for y in lines if y["pidx"] == x["pidx"])
            qty = _qty_label(x, it["unit"]) if parts > 1 else None
            it["doc_remarks"].append(f"{text} ({qty})" if qty else text)
    for it in items:
        it.pop("_remark_texts", None)

    # Deliveries saved earlier for this PO (excluding DOs uploaded now)
    previous_dos: Dict[str, Dict[str, Any]] = {}
    for r in previous_rows:
        if db._norm_do(r["do_no"]) in seen:
            continue
        for it in items:
            if it["key"] != r["item_key"]:
                continue
            q = _convert(r["qty"], r["unit"], it["unit"], it["pack"])
            if q is None:
                continue
            it["deliveries"].append({"do_no": r["do_no"], "do_date": r["do_date"], "qty": q, "source": "history",
                                     "check_id": r["check_id"], "saved_at": r["check_created_at"]})
            previous_dos.setdefault(r["do_no"], {"do_no": r["do_no"], "do_date": r["do_date"],
                                                 "check_id": r["check_id"], "saved_at": r["check_created_at"]})
            break

    # Totals per item
    for it in items:
        it["deliveries"].sort(key=lambda d: (d.get("do_date") or "", d["do_no"] or ""))
        delivered = sum(d["qty"] for d in it["deliveries"])
        it["delivered"] = delivered
        ordered = it["ordered"]
        if ordered is None or ordered <= 0:
            it.update(remaining=None, progress=None, state="unknown")
        else:
            it["remaining"] = ordered - delivered
            it["progress"] = round(delivered / ordered * 100, 1)
            if delivered > ordered + EPS:
                it["state"] = "over"
            elif abs(delivered - ordered) <= EPS:
                it["state"] = "complete"
            elif delivered > 0:
                it["state"] = "partial"
            else:
                it["state"] = "open"
        it["status"] = ITEM_STATUS[it["state"]]
        it["ordered_alt"] = _other_unit(ordered, it["unit"], it["pack"])
        it["delivered_alt"] = _other_unit(delivered, it["unit"], it["pack"])
        it["remaining_alt"] = _other_unit(it["remaining"], it["unit"], it["pack"])
        if it["state"] == "over":
            it["remark"] = f"Over-delivered by {_fmt_num(-it['remaining'])} {it['unit']}"
        elif it["state"] == "complete":
            it["remark"] = "Fully delivered"
        elif it["state"] == "partial":
            it["remark"] = f"Balance {_fmt_num(it['remaining'])} {it['unit']} still to deliver"
        elif it["state"] == "open":
            it["remark"] = "Not delivered yet"
        else:
            it["remark"] = "Ordered quantity unknown - check the PO"

    # Overall progress: weighted by pieces when every item can be expressed in PCS, else average of items
    pcs_pairs = []
    for it in items:
        o = _convert(it["ordered"], it["unit"], "PCS", it["pack"])
        d = _convert(it["delivered"], it["unit"], "PCS", it["pack"])
        pcs_pairs.append((o, d))
    if items and all(o for o, _ in pcs_pairs):
        tot_o = sum(o for o, _ in pcs_pairs)
        tot_d = sum(min(d, o) for o, d in pcs_pairs)
        progress = tot_d / tot_o * 100
        totals = {"ordered_pcs": tot_o, "delivered_pcs": sum(d for _, d in pcs_pairs),
                  "remaining_pcs": max(tot_o - tot_d, 0)}
    else:
        known = [min(it["progress"], 100) for it in items if it["progress"] is not None]
        progress = sum(known) / len(known) if known else 0.0
        totals = None

    states = {k: 0 for k in ITEM_STATUS}
    for it in items:
        states[it["state"]] += 1
    overall = _worst([r["status"] for r in do_reports] + [r["status"] for r in inv_reports]
                     + [r["status"] for r in reconcile] + [r["desc_status"] for r in reconcile if r["desc_status"]]
                     + [c["status"] for c in header] + [it["status"] for it in items])
    differ = sum(1 for r in reconcile if r["state"] != "match")
    if states["over"]:
        headline = "Over-delivery detected"
    elif differ:
        headline = "Invoice and deli note do not agree"
    elif items and states["complete"] == len(items):
        headline = "PO fully delivered"
    elif states["complete"] or states["partial"]:
        headline = "Delivery in progress"
    else:
        headline = "No deliveries matched yet"

    return {
        "overall": overall,
        "headline": headline,
        "progress": round(progress, 1),
        "totals": totals,
        "states": states,
        "items": items,
        "dos": do_reports,
        "invoices": inv_reports,
        "invoice_check": bool(use_invoices and invoices),
        "reconcile": reconcile,
        "reconcile_summary": {"items": len(reconcile), "match": len(reconcile) - differ, "differ": differ},
        "header_checks": header,
        "previous_dos": list(previous_dos.values()),
        "unmatched": unmatched,
        "_save_rows": save_rows,
    }
