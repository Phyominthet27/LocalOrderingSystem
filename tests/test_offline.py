"""Offline tests (no API key needed): run with  .venv\\Scripts\\python -m pytest tests"""
import asyncio
import io
import os
import tempfile

os.environ["MOCK_AI"] = "1"
os.environ["LOCAL_ORDER_DB"] = os.path.join(tempfile.mkdtemp(), "test_history.db")

import openpyxl  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import mock_ai  # noqa: E402
from app.main import app  # noqa: E402
from app.po_reader import spreadsheet_to_text  # noqa: E402
from app.schemas import InvoiceLine, LineMatch  # noqa: E402
from app.validation import pcs_per_carton, validate  # noqa: E402

LOCAL = ("127.0.0.1", 50000)  # requests from the PC the app runs on (no sign-in without PORTAL_URL)


def test_pack_size():
    assert pcs_per_carton("1x60") == 60
    assert pcs_per_carton("1x60pcs") == 60
    assert pcs_per_carton("12x24") == 288
    assert pcs_per_carton("6x4x50g") == 24
    assert pcs_per_carton(None) is None


def _sample():
    po = asyncio.run(mock_ai.extract_po(""))
    inv = asyncio.run(mock_ai.extract_invoice("x.pdf", b""))
    return po, inv


def test_happy_path_with_partial_and_open_line():
    po, inv = _sample()
    rep = validate(po, inv, asyncio.run(mock_ai.match_lines(po, inv)))
    l0, l1 = rep["lines"]
    assert l0["status"] == "info"                     # 110 ctn x 60 = 6600 pcs, price 72000/60 = 1200
    assert l1["status"] == "warn"                     # 40 ctn = 2400 of 3000 pcs -> partial delivery
    assert any("balance 10 CTN" in c["detail"] for c in l1["checks"])   # price 72000 = PO CTN price -> compare in CTN
    assert l0["compare"]["basis"] == "CTN"
    assert rep["overall"] == "warn"
    assert len(rep["not_delivered"]) == 1             # corn snack not delivered
    d = rep["packing_list_draft"]["lines"][0]
    # whole cartons only: Qty (Pcs) is just for the loose pieces of a part carton
    assert d["qty_ctn"] == 110 and d["qty_pcs"] is None and d["sap_code"] == "4001111002"
    v = l0["compare"]["po_view"]
    assert v["ctn"] == 110 and v["pcs"] == 6600 and v["price_ctn"] == 72000 and v["price_pcs"] == 1200


def test_over_delivery_and_price_change_fail():
    po, inv = _sample()
    inv.lines[0] = InvoiceLine(description="Moshi BBQ", qty=120, uom="CTN", unit_price=75000, amount=9000000,
                               packing_size="1x60", mfg_date="2026-10-16", exp_date="2027-04-16")
    rep = validate(po, inv, asyncio.run(mock_ai.match_lines(po, inv)))
    checks = {c["check"]: c for c in rep["lines"][0]["checks"]}
    assert checks["Quantity"]["status"] == "fail"
    assert checks["Unit price"]["status"] == "fail"
    assert rep["overall"] == "fail"


def _one_line(inv_line):
    from app.schemas import Invoice, POLine, PurchaseOrder
    po = PurchaseOrder(po_no="P1", lines=[POLine(sap_code="1", description="Item", qty=6600, uom="PCS", packing_size="1x60",
                                                 qty_pcs=6600, qty_ctn=110, price_pcs=680, price_ctn=1000)])
    inv = Invoice(po_reference="P1", lines=[inv_line])
    rep = validate(po, inv, [LineMatch(invoice_index=0, po_index=0, description_status="same", reason="ok")])
    return rep["lines"][0], {c["check"]: c for c in rep["lines"][0]["checks"]}


def test_price_basis_pcs_when_invoice_price_equals_po_pcs_price():
    # User rule: PO has 680/pcs and 1000/ctn, invoice says 680 -> use 680, compare qty in PCS
    line, checks = _one_line(InvoiceLine(description="Item", qty=6000, uom="PCS", unit_price=680, amount=4080000))
    assert line["compare"]["basis"] == "PCS" and line["compare"]["po_price"] == 680
    assert checks["Unit price"]["status"] == "pass"
    assert "balance 600 PCS" in checks["Quantity"]["detail"]
    assert "Line amount" not in checks


def test_price_basis_ctn_when_invoice_price_equals_po_ctn_price():
    # Invoice price 1000 with no unit printed -> matches PO CTN price, so qty is compared in CTN
    line, checks = _one_line(InvoiceLine(description="Item", qty=110, uom=None, unit_price=1000, amount=110000))
    assert line["compare"]["basis"] == "CTN"
    assert checks["Quantity"]["status"] == "pass" and "110 CTN" in checks["Quantity"]["detail"]


def test_price_not_equal_to_any_po_price_fails():
    line, checks = _one_line(InvoiceLine(description="Item", qty=6600, uom="PCS", unit_price=690, amount=4554000))
    assert checks["Unit price"]["status"] == "fail"
    assert "680/PCS" in checks["Unit price"]["detail"] and "1,000/CTN" in checks["Unit price"]["detail"]


def test_unmatched_invoice_line_fails():
    po, inv = _sample()
    rep = validate(po, inv, [LineMatch(invoice_index=0, po_index=0, description_status="same", reason="ok"),
                             LineMatch(invoice_index=1, po_index=None, description_status="no_match", reason="Unknown item")])
    assert rep["lines"][1]["status"] == "fail"


def test_po_reader_xlsx():
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["PO No.", "HS261002"])
    ws.append(["SAP Code", "Description", "Qty"])
    ws.append(["4001111002", "Moshi", 6600])
    buf = io.BytesIO()
    wb.save(buf)
    text = spreadsheet_to_text("po.xlsx", buf.getvalue())
    assert "B1=HS261002" in text and "C3=6600" in text


def test_end_to_end_api_and_excel():
    client = TestClient(app, client=LOCAL)
    wb = openpyxl.Workbook()
    wb.active.append(["dummy", 1])
    buf = io.BytesIO()
    wb.save(buf)
    r = client.post("/api/check", files={"po_file": ("po.xlsx", buf.getvalue()), "invoice_file": ("inv.pdf", b"%PDF-1.4")})
    assert r.status_code == 200, r.text
    draft = r.json()["report"]["packing_list_draft"]
    draft["header"].update(remark="1st Time Delivery", deli_date="2026-11-05")
    r = client.post("/api/packing-list", json=draft)
    assert r.status_code == 200
    ws = openpyxl.load_workbook(io.BytesIO(r.content))["Packing List (to WH)"]
    assert ws["A2"].value == "Supplier Name " and ws["B2"].value == "Honesty"
    assert ws["B4"].value == 22581
    assert ws["B6"].value == "5 Nov'26"
    assert ws["A10"].value == "SAP Code" and ws["G10"].value == "Sum of Arrival Qty (By Pcs)"
    assert ws["A11"].value == "4001111002" and ws["F11"].value == 110 and ws["G11"].value is None
    assert ws["A13"].value == "Grand Total" and ws["G13"].value == "=SUM(G11:G12)"
    assert ws["D11"].value.year == 2026


# ---------------------------------------------------------------- history, price history, delivery

def _xlsx_bytes():
    wb = openpyxl.Workbook()
    wb.active.append(["dummy", 1])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_history_saved_and_packing_list_attached():
    client = TestClient(app, client=LOCAL)
    r = client.post("/api/check", files={"po_file": ("po.xlsx", _xlsx_bytes()), "invoice_file": ("inv.pdf", b"%PDF")})
    data = r.json()
    cid = data["check_id"]
    assert "price_history" in data["report"]
    hist = client.get("/api/history").json()
    assert hist[0]["id"] == cid and hist[0]["kind"] == "invoice" and hist[0]["po_no"] == "HS261002"
    draft = data["report"]["packing_list_draft"]
    client.post("/api/packing-list", json={**draft, "check_id": cid})
    item = client.get(f"/api/history/{cid}").json()
    assert item["packing_list"]["lines"][0]["sap_code"] == "4001111002"
    assert client.get("/api/history?kind=delivery").json() == [] or all(
        h["kind"] == "delivery" for h in client.get("/api/history?kind=delivery").json())


def test_unusual_price_change_flagged_red():
    from app import db, price_history
    po = asyncio.run(mock_ai.extract_po(""))
    inv = asyncio.run(mock_ai.extract_invoice("x.pdf", b""))
    matches = asyncio.run(mock_ai.match_lines(po, inv))
    inv.invoice_no = "PRICE-TEST-1"
    rep1 = validate(po, inv, matches)
    recs = price_history.compare_and_flag(po, inv, rep1)
    cid = db.save_check("invoice", po.model_dump(), [inv.model_dump()], rep1, [], inv.invoice_no, {})
    db.add_price_records(cid, recs)

    # Next invoice: BBQ carton price 72,000 -> 82,000 (+13.9%), PO updated to the same new price
    inv2 = inv.model_copy(deep=True)
    inv2.invoice_no = "PRICE-TEST-2"
    inv2.lines[0].unit_price = 82000
    inv2.lines[0].amount = 82000 * 110
    po2 = po.model_copy(deep=True)
    po2.lines[0].price_ctn = 82000
    rep2 = validate(po2, inv2, matches)
    price_history.compare_and_flag(po2, inv2, rep2)
    bbq = next(r for r in rep2["price_history"] if r["sap_code"] == "4001111002")
    assert bbq["unusual"] and bbq["trend"] == "up" and bbq["change_pct"] == 13.89
    assert bbq["last"]["price"] == 72000
    assert any(c["check"] == "Price history" for c in rep2["lines"][0]["checks"])
    seaweed = next(r for r in rep2["price_history"] if r["sap_code"] == "4001111003")
    assert seaweed["trend"] == "same" and not seaweed["unusual"]


def test_same_item_same_price_on_two_invoice_lines_is_one_price_row():
    """Screenshot case: the item is on two invoice lines (e.g. two batches) at the same price -> one row."""
    from app import db, price_history
    po = asyncio.run(mock_ai.extract_po(""))
    inv = asyncio.run(mock_ai.extract_invoice("x.pdf", b""))
    inv.invoice_no = "DUP-TEST-1"
    rep1 = validate(po, inv, asyncio.run(mock_ai.match_lines(po, inv)))
    cid = db.save_check("invoice", po.model_dump(), [inv.model_dump()], rep1, [], inv.invoice_no, {})
    db.add_price_records(cid, price_history.compare_and_flag(po, inv, rep1))

    # Next invoice: BBQ on two lines (two batches), both 82,000 per CTN (+13.9% vs 72,000)
    inv2 = inv.model_copy(deep=True)
    inv2.invoice_no = "DUP-TEST-2"
    inv2.lines[0].unit_price, inv2.lines[0].qty, inv2.lines[0].amount = 82000, 60, 82000 * 60
    batch2 = inv2.lines[0].model_copy(update={"qty": 50, "amount": 82000 * 50, "mfg_date": "2026-10-20"})
    inv2.lines.insert(1, batch2)
    po2 = po.model_copy(deep=True)
    po2.lines[0].price_ctn = 82000
    rep2 = validate(po2, inv2, asyncio.run(mock_ai.match_lines(po2, inv2)))
    recs = price_history.compare_and_flag(po2, inv2, rep2)
    bbq = [r for r in rep2["price_history"] if r["sap_code"] == "4001111002"]
    assert len(bbq) == 1 and bbq[0]["lines"] == 2 and bbq[0]["unusual"]
    assert rep2["unusual_prices"] == 1                                        # counted once
    assert sum(1 for r in recs if r["sap_code"] == "4001111002") == 1          # saved once
    flagged = [l for l in rep2["lines"] if any(c["check"] == "Price history" for c in l["checks"])]
    assert len(flagged) == 2                                                  # each invoice line keeps its flag


def test_delivery_progress_multiple_files_and_history():
    client = TestClient(app, client=LOCAL)
    files = [("do_files", ("DO-001.pdf", b"%PDF")), ("do_files", ("DO-002.pdf", b"%PDF")),
             ("po_file", ("po.xlsx", _xlsx_bytes()))]
    r = client.post("/api/delivery-check", files=files, data={"include_history": "true"})
    assert r.status_code == 200, r.text
    rep = r.json()["report"]
    bbq, seaweed, corn = rep["items"]
    # BBQ ordered 6600 PCS; DO-001 60 ctn + DO-002 50 ctn = 110 ctn = 6600 pcs -> complete
    assert bbq["unit"] == "PCS" and bbq["delivered"] == 6600 and bbq["state"] == "complete"
    # Seaweed 1200 + 1200 of 3000 -> partial, balance 600, 80%
    assert seaweed["remaining"] == 600 and seaweed["progress"] == 80.0 and seaweed["state"] == "partial"
    assert corn["state"] == "open" and corn["remaining"] == 5000
    assert rep["progress"] == round((6600 + 2400) / 14600 * 100, 1)

    # Later: one more DO for the same PO, PO picked from history -> earlier DOs are counted too
    po_check = r.json()["check_id"]
    r2 = client.post("/api/delivery-check", files=[("do_files", ("DO-003.pdf", b"%PDF"))],
                     data={"po_check_id": str(po_check), "include_history": "true"})
    rep2 = r2.json()["report"]
    sw = rep2["items"][1]
    assert {d["do_no"] for d in sw["deliveries"]} == {"DO-001", "DO-002", "DO-003"}
    assert sw["delivered"] == 3600 and sw["state"] == "over"      # 3 x 1200 > 3000
    assert rep2["overall"] == "fail"
    assert len(rep2["previous_dos"]) == 2


# ---------------------------------------------------------------- delivery check: invoice vs deli note, then PO

def test_delivery_check_deducts_the_deli_note_even_when_the_invoice_differs():
    client = TestClient(app, client=LOCAL)
    for h in client.get("/api/history?kind=delivery").json():  # start this PO from zero deliveries
        client.delete(f"/api/history/{h['id']}")
    po_id = client.post("/api/check", files={"po_file": ("po.xlsx", _xlsx_bytes()),
                                             "invoice_files": ("x.pdf", b"%PDF-x")}).json()["check_id"]
    # Delivery 1: invoice and deli note agree -> deducted (BBQ 60 ctn = 3,600 pcs, seaweed 1,200 pcs)
    r = client.post("/api/delivery-check", data={"po_check_id": str(po_id), "include_history": "true"},
                    files=[("invoice_files", ("Invoice for DO-101.pdf", b"%PDF-i1")),
                           ("do_files", ("DO-101.pdf", b"%PDF-d1"))])
    assert r.status_code == 200, r.text
    rep = r.json()["report"]
    assert rep["invoice_check"] and rep["reconcile_summary"] == {"items": 2, "match": 2, "differ": 0}
    assert all(x["counted"] and x["desc_state"] == "same" for x in rep["reconcile"])
    bbq, seaweed, corn = rep["items"]
    assert bbq["delivered"] == 3600 and seaweed["delivered"] == 1200 and corn["state"] == "open"
    first_progress = rep["progress"]

    # Delivery 2: invoice says 1,000 pcs seaweed, deli note 1,200 -> the delivered 1,200 is still deducted (warning)
    r = client.post("/api/delivery-check", data={"po_check_id": str(po_id), "include_history": "true"},
                    files=[("invoice_files", ("Invoice for DO-202 short.pdf", b"%PDF-i2")),
                           ("do_files", ("DO-202.pdf", b"%PDF-d2"))])
    rep2 = r.json()["report"]
    sw = next(x for x in rep2["reconcile"] if x["po_index"] == 1)
    assert sw["state"] == "mismatch" and sw["status"] == "warn" and sw["counted"]
    assert sw["invoice_qty"] == 1000 and sw["deli_qty"] == 1200
    assert "ask the supplier for a corrected invoice" in sw["note"]
    bbq2, sw2, _ = rep2["items"]
    assert bbq2["delivered"] == 6600 and bbq2["state"] == "complete"      # 60 + 50 ctn: previous + this delivery
    assert sw2["delivered"] == 2400                                       # 1,200 + 1,200 delivered
    assert rep2["headline"] == "Invoice and deli note do not agree" and rep2["overall"] == "warn"
    assert rep2["progress"] > first_progress

    # The PO balance is available before the next delivery
    st = client.get(f"/api/po-status/{po_id}").json()
    assert st["deliveries"] == 2 and st["progress"] == rep2["progress"]


def test_delivery_check_deli_note_without_invoice_line_is_still_deducted():
    from app.delivery import build_report
    from app.schemas import Invoice
    po = asyncio.run(mock_ai.extract_po(""))
    do = asyncio.run(mock_ai.extract_delivery_order("DO-101.pdf", b""))
    inv = asyncio.run(mock_ai.extract_invoice("inv DO-101.pdf", b""))
    inv.lines = inv.lines[:1]                                              # seaweed missing on the invoice
    do_m = asyncio.run(mock_ai.match_lines(po, do))
    inv_m = asyncio.run(mock_ai.match_lines(po, Invoice(lines=inv.lines)))
    rep = build_report(po, [do], [do_m], [], invoices=[inv], inv_matches=inv_m)
    sw = next(x for x in rep["reconcile"] if x["po_index"] == 1)
    assert sw["state"] == "no_invoice" and sw["status"] == "warn" and sw["counted"]
    assert rep["items"][1]["delivered"] == 1200 and rep["items"][0]["delivered"] == 3600


def _fish_paste_delivery(po_qty, po_uom, inv_qty, inv_uom, deli, pack=100):
    """One PO item (May Yee Mon fish paste, 100 pcs/ctn in the master data), one invoice line, deli note lines."""
    from app.delivery import build_report
    from app.schemas import DeliveryOrder, DeliveryOrderLine, Invoice, InvoiceLine, LineMatch, POLine, PurchaseOrder
    po = PurchaseOrder(po_no="PG-0345", lines=[POLine(sap_code="3202111001", qty=po_qty, uom=po_uom,
                                                       description="May Yee Mon Rakhine Fish Paste (1x5x20 packs)")])
    inv = Invoice(invoice_no="INV-1", po_reference="PG-0345",
                  lines=[InvoiceLine(description="SLY Fried Rakhine Fish Paste", qty=inv_qty, uom=inv_uom)])
    dos = [DeliveryOrder(do_no=f"DN00000061{k + 2}", po_reference="PG-0345",
                         lines=[DeliveryOrderLine(description="May Yee Mon Rakhine Fish paste (1*5*20packs)",
                                                  **(d if isinstance(d, dict) else {"qty": d[0], "uom": d[1]}))])
            for k, d in enumerate(deli)]
    match = [LineMatch(invoice_index=0, po_index=0, description_status="similar", reason="")]
    return build_report(po, dos, [match] * len(dos), [], [pack], invoices=[inv], inv_matches=match)


def test_delivery_invoice_in_pcs_deli_note_in_ctn_agree_through_pcsperctn():
    # Invoice 17,000 (pieces, no unit printed) vs deli note 170 CTN at 100 pcs/ctn = the same quantity
    rep = _fish_paste_delivery(500, "CTN", 17000, None, [(170, "CTN")])
    x = rep["reconcile"][0]
    assert x["state"] == "match" and x["status"] == "pass" and x["counted"]
    assert x["invoice_qty"] == 170 and x["deli_qty"] == 170
    assert x["invoice_written"] == "17,000, no unit printed: read as PCS (matches the deli note)"
    assert "Invoice and deli note agree: 170 CTN (17,000 PCS)" in x["note"]
    item = rep["items"][0]
    assert item["delivered"] == 170 and item["remaining"] == 330 and item["state"] == "partial"


def test_delivery_deli_note_in_ctn_on_a_pcs_po_is_deducted_in_pcs():
    # PO and invoice in PCS; the deli note writes 170 without a unit (cartons): 170 CTN = 17,000 PCS
    rep = _fish_paste_delivery(50000, "PCS", 17000, "PCS", [(170, None)])
    x = rep["reconcile"][0]
    assert x["state"] == "match" and x["counted"] and x["deli_written"] == "170, no unit printed: read as CTN (matches the invoice)"
    assert rep["items"][0]["delivered"] == 17000                        # deducted in the PO unit, PCS
    assert rep["items"][0]["deliveries"][0]["converted"] is True


def test_delivery_invoice_without_unit_vs_deli_note_printing_both_units():
    # As read on the server: invoice "17,000" (no unit); deli note 170 CTN and 17,000 PCS on the same line
    rep = _fish_paste_delivery(500, "CTN", 17000, None,
                               [{"qty": 17000, "uom": "PCS", "qty_ctn": 170, "qty_pcs": 17000, "packing_size": "1x5x20"}])
    x = rep["reconcile"][0]
    assert x["state"] == "match" and x["counted"] and x["invoice_qty"] == 170 and x["deli_qty"] == 170
    assert rep["items"][0]["delivered"] == 170


def test_delivery_still_differs_after_pcsperctn_is_not_deducted():
    # Fish sauce: invoice 32,500 vs deli notes 150 + 125 CTN = 275 CTN (27,500 PCS): not the same in any unit
    rep = _fish_paste_delivery(500, "CTN", 32500, None, [(150, "CTN"), (125, "CTN")])
    x = rep["reconcile"][0]
    assert x["state"] == "mismatch" and x["status"] == "warn" and x["counted"]
    assert rep["items"][0]["delivered"] == 275                          # partial delivery: what arrived is deducted
    # as CTN the invoice would be 32,500 CTN, far more than the 500 ordered: so it is 32,500 PCS = 325 CTN
    assert x["invoice_written"] == "32,500, no unit printed: read as PCS (as CTN it would be far more than ordered)"
    assert ("Invoice 325 CTN (32,500 PCS) vs deli note 275 CTN (27,500 PCS): 50 CTN (5,000 PCS) invoiced but not "
            "delivered yet (partial delivery) - the delivered 275 CTN (27,500 PCS) is deducted from the PO" in x["note"])


def test_delivery_unit_without_unit_applies_to_the_whole_invoice():
    """Screenshot case: one SLY invoice prints 17,000 / 20,500 / 32,500 with no unit; the deli notes print CTN.

    Fish paste matches the deli note as PCS, so the same invoice's other lines are PCS too (not 20,500 CTN)."""
    from app.delivery import build_report
    from app.schemas import DeliveryOrder, DeliveryOrderLine, Invoice, InvoiceLine, LineMatch, POLine, PurchaseOrder
    names = ["Rakhine Fish Paste", "Marine Fish Paste", "Fish Sauce"]
    po = PurchaseOrder(po_no="PG-0345", lines=[POLine(description=f"May Yee Mon {n} (1x5x20 packs)", qty=99999, uom="CTN")
                                               for n in names])          # ordered too large to tell the unit
    inv = Invoice(invoice_no="PG-0345", lines=[InvoiceLine(description=f"SLY Fried {n}", qty=q)
                                               for n, q in zip(names, (17000, 20500, 32500))])
    dn612 = DeliveryOrder(do_no="DN000000612", lines=[
        DeliveryOrderLine(description="May Yee Mon Rakhine Fish paste", qty=17000, uom="PCS", qty_ctn=170, qty_pcs=17000),
        DeliveryOrderLine(description="May Yee Mon Fish sauce", qty=150, uom="CTN")])
    dn613 = DeliveryOrder(do_no="DN000000613", lines=[DeliveryOrderLine(description="May Yee Mon Fish sauce", qty=125, uom="CTN")])
    m = lambda pairs: [LineMatch(invoice_index=i, po_index=j, description_status="similar", reason="") for i, j in pairs]
    rep = build_report(po, [dn612, dn613], [m([(0, 0), (1, 2)]), m([(0, 2)])], [], [100, 100, 100],
                       invoices=[inv], inv_matches=m([(0, 0), (1, 1), (2, 2)]))
    paste, marine, sauce = rep["reconcile"]
    assert paste["state"] == "match" and paste["counted"] and paste["invoice_qty"] == 170
    assert marine["state"] == "no_deli" and marine["invoice_qty"] == 205              # 20,500 PCS, not 20,500 CTN
    assert marine["invoice_written"] == "20,500, no unit printed: read as PCS (same invoice: its other lines are in PCS)"
    assert "On the invoice (205 CTN (20,500 PCS))" in marine["note"]
    assert sauce["state"] == "mismatch" and sauce["invoice_qty"] == 325 and sauce["deli_qty"] == 275
    assert "50 CTN (5,000 PCS) invoiced but not delivered yet" in sauce["note"] and sauce["counted"]
    assert [i["delivered"] for i in rep["items"]] == [170, 0, 275]


def test_delivery_invoice_price_decides_the_unit():
    """Invoice price per piece = PO price per CTN / 100: the quantity without a unit is pieces."""
    from app.delivery import build_report
    from app.schemas import Invoice, InvoiceLine, LineMatch, POLine, PurchaseOrder
    po = PurchaseOrder(lines=[POLine(description="Fish Paste", qty=99999, uom="CTN", unit_price=36000)])
    inv = Invoice(invoice_no="I1", lines=[InvoiceLine(description="Fish Paste", qty=20500, unit_price=360)])
    rep = build_report(po, [], [], [], [100], invoices=[inv],
                       inv_matches=[LineMatch(invoice_index=0, po_index=0, description_status="same", reason="")])
    x = rep["reconcile"][0]
    assert x["invoice_qty"] == 205 and "its price is the PO price per PCS" in x["invoice_written"]


def test_delivery_more_delivered_than_invoiced_is_deducted_with_a_warning():
    rep = _fish_paste_delivery(500, "CTN", 250, "CTN", [(300, "CTN")])
    x = rep["reconcile"][0]
    assert x["state"] == "mismatch" and x["status"] == "warn" and x["counted"]
    assert "Deli note 300 CTN (30,000 PCS) is 50 CTN (5,000 PCS) more than the invoice 250 CTN" in x["note"]
    assert "ask the supplier for a corrected invoice" in x["note"] and rep["items"][0]["delivered"] == 300


def test_delivery_pcsperctn_of_one_never_converts():
    rep = _fish_paste_delivery(500, "CTN", 170, None, [(17, "CTN")], pack=1)
    assert rep["reconcile"][0]["state"] == "mismatch"


def _phwer_htwe():
    """PH260402-YGN as read from the sample files: the PO orders Spicy 35g as 800 + 12 CTN (1.5% replacement stock)
    and Classic as 210 + 6.3 CTN (3%); the invoice marks those lines "FOC"; the deli note lists batches."""
    from app.schemas import DeliveryOrder, DeliveryOrderLine, Invoice, InvoiceLine, LineMatch, POLine, PurchaseOrder
    bean, spicy, classic = ("Phwer Htwe Pickled Tea with Fried Bean Spicy 90g (1x5packsx16)",
                            "Phwer Htwe Pickled Tea Spicy 35g (1x30 Streamer)",
                            "Phwer Htwe Pickeld Tea Leaves Classic 36g (1x10x30)")
    po = PurchaseOrder(po_no="PH260402-YGN", supplier_name="Phwer Htwe", lines=[
        POLine(sap_code="4201111005", description=bean, packing_size="80", qty=100, uom="CTN"),
        POLine(sap_code="4201111007", description=spicy, packing_size="30", qty=800, uom="CTN"),
        POLine(sap_code="4201111007", description=spicy, packing_size="30", qty=12, uom="CTN",
               remark="1.5% replacement stock for MKT"),
        POLine(sap_code="4201111009", description=classic, packing_size="30", qty=210, uom="CTN"),
        POLine(sap_code="4201111009", description=classic, packing_size="30", qty=6.3, uom="CTN",
               remark="3% replacement stock for MKT")])
    inv = Invoice(invoice_no="INV-000307", po_reference="PH260402-YGN", lines=[
        InvoiceLine(item_code="CL211045", description="Phwar Htwe Pickled Tea Leaves Spicy & Sour", qty=800,
                    uom="Ctns (1x30 Streamers)", qty_ctn=800),
        InvoiceLine(item_code="CL211045", description="Phwar Htwe Pickled Tea Leaves Spicy & Sour", qty=12,
                    uom="Ctns (1x30 Streamers)", qty_ctn=12, remark="1.5%, FOC -INV-000307"),
        InvoiceLine(item_code="CL211073", description="Phwer Htwe Pickeld Tea Leaves Classic", qty=210,
                    uom="Ctns (1x10,30)", qty_ctn=210),
        InvoiceLine(item_code="CL211073", description="Phwer Htwe Pickeld Tea Leaves Classic", qty=189,
                    uom="Pcs (6.3x30)", qty_pcs=189, remark="3%, FOC -INV-000307"),
        InvoiceLine(item_code="CL211600", description="Phwar Htwe Pickled Tea Leaves Spicy & Double Fried Bean",
                    qty=100, uom="Ctns (1x5packsx16)", qty_ctn=100)])
    dl = lambda name, ctn, mfg, exp, pcs=None: DeliveryOrderLine(  # noqa: E731
        description=name, qty=ctn, uom="CTN", qty_ctn=ctn, qty_pcs=pcs, mfg_date=mfg, exp_date=exp)
    do = DeliveryOrder(po_reference="PH260402-YGN", do_date="2026-05-05",
                       source_file="PG Packing List for PH260402-YGN 5.05.2026.xlsx", lines=[
        dl("Phwar Htwe Pickled Tea Leaves Spicy & Sour", 509, "2026-05-02", "2027-01-01"),
        dl("Phwar Htwe Pickled Tea Leaves Spicy & Sour", 303, "2026-05-03", "2027-01-02"),
        dl("Phwar Htwe Pickled Tea Leaves Spicy & Double Fried Bean +Shwe Ou (1x80)", 100, "2026-05-04", "2026-11-03"),
        dl("Phwer Htwe Pickeld Tea Leaves Classic", 94, "2026-05-04", "2026-11-03", pcs=9),
        dl("Phwer Htwe Pickeld Tea Leaves Classic", 65, "2026-05-03", "2026-11-02"),
        dl("Phwer Htwe Pickeld Tea Leaves Classic", 52, "2026-04-29", "2026-10-28"),
        dl("Phwer Htwe Pickeld Tea Leaves Classic", 5, "2026-04-26", "2026-10-25")])
    m = lambda pairs: [LineMatch(invoice_index=i, po_index=j, description_status="similar", reason="")  # noqa: E731
                       for i, j in enumerate(pairs)]
    # As matched on the server: the 303 CTN batch went to the 12 CTN FOC line, one Classic batch to the 6.3 line
    return po, inv, do, m([1, 2, 3, 4, 0]), m([1, 2, 0, 3, 3, 4, 3])


def test_delivery_same_item_on_several_po_lines_is_one_row():
    """Screenshot case: Spicy 35g showed 509 of 800 "in progress" and 303 of 12 "over-delivered" (2,525%)."""
    from app.delivery import build_report
    po, inv, do, inv_m, do_m = _phwer_htwe()
    rep = build_report(po, [do], [do_m], [], [80, 30, 30, 30, 30], invoices=[inv], inv_matches=inv_m)
    bean, spicy, classic = rep["items"]                     # 5 PO lines, 3 items
    assert spicy["ordered"] == 812 and spicy["delivered"] == 812 and spicy["state"] == "complete"
    assert [p["ordered"] for p in spicy["po_lines"]] == [800, 12] and spicy["po_indexes"] == [1, 2]
    assert spicy["po_lines"][1]["remark"] == "1.5% replacement stock for MKT"
    # Classic: 210 + 6.3 CTN ordered; 94 CTN + 9 loose PCS + 65 + 52 + 5 delivered = 216.3 CTN
    assert classic["ordered"] == 216.3 and abs(classic["delivered"] - 216.3) < 1e-6 and classic["state"] == "complete"
    assert bean["state"] == "complete" and rep["states"]["over"] == 0 and rep["progress"] == 100
    assert rep["headline"] == "PO fully delivered"
    # Invoice vs deli note per item: 800 + 12 = 509 + 303; 210 CTN + 189 PCS = the four Classic batches
    assert [r["state"] for r in rep["reconcile"]] == ["match", "match", "match"]
    sr, cr = rep["reconcile"][1], rep["reconcile"][2]
    assert sr["invoice_qty"] == 812 and sr["deli_qty"] == 812 and len(sr["invoice_desc"]) == 1
    assert cr["invoice_written"] == "210 CTN + 189 PCS" and cr["deli_written"].startswith("94 CTN + 9 PCS + 65 CTN")
    # Remarks printed on the invoice lines, with the part they are for
    assert spicy["doc_remarks"] == ["1.5%, FOC -INV-000307 (12 CTN)"]
    assert classic["doc_remarks"] == ["3%, FOC -INV-000307 (189 PCS)"] and bean["doc_remarks"] == []
    saved = {}
    for r in rep["_save_rows"]:
        saved[r["sap_code"]] = saved.get(r["sap_code"], 0) + r["qty"]
    assert saved["4201111007"] == 812


def test_delivery_packing_list_takes_the_remark_from_the_invoice():
    from app.delivery import build_report, packing_list_draft
    po, inv, do, inv_m, do_m = _phwer_htwe()
    rep = build_report(po, [do], [do_m], [], [80, 30, 30, 30, 30], invoices=[inv], inv_matches=inv_m)
    pl = packing_list_draft(po, [do], [do_m], None, rep, [inv])
    assert pl["header"]["remark"] == "Full Delivery" and pl["header"]["deli_date"] == "2026-05-05"
    rows = [(r["sap_code"], r["mfg_date"], r["qty_ctn"], r["qty_pcs"], r["remarks"]) for r in pl["lines"]]
    assert rows == [
        ("4201111005", "2026-05-04", 100, None, ""),
        ("4201111007", "2026-05-02", 509, None, "1.5%, FOC -INV-000307 (12 CTN)"),   # on the item's first row
        ("4201111007", "2026-05-03", 303, None, ""),
        ("4201111009", "2026-04-26", 5, None, "3%, FOC -INV-000307 (189 PCS)"),
        ("4201111009", "2026-04-29", 52, None, ""),
        ("4201111009", "2026-05-03", 65, None, ""),
        ("4201111009", "2026-05-04", 94, 9, ""),
    ]


def test_delivery_remark_on_the_deli_note_is_used_too():
    from app.delivery import build_report, packing_list_draft
    po, inv, do, inv_m, do_m = _phwer_htwe()
    for line in inv.lines:
        line.remark = None
    do.lines[2].remark = "Damaged 2 ctn replaced"
    rep = build_report(po, [do], [do_m], [], [80, 30, 30, 30, 30], invoices=[inv], inv_matches=inv_m)
    assert rep["items"][0]["doc_remarks"] == ["Damaged 2 ctn replaced"] and rep["items"][1]["doc_remarks"] == []
    pl = packing_list_draft(po, [do], [do_m], None, rep, [inv])
    assert pl["lines"][0]["remarks"] == "Damaged 2 ctn replaced"

# ---------------------------------------------------------------- several invoices in one check

def test_multiple_invoice_files_pages_and_totals():
    client = TestClient(app, client=LOCAL)
    files = [("po_file", ("po.xlsx", _xlsx_bytes())),
             ("invoice_files", ("inv.pdf", b"%PDF-a")),
             ("invoice_files", ("inv-page2.pdf", b"%PDF-b")),      # no invoice no. -> page 2 of inv.pdf
             ("invoice_files", ("inv-second.pdf", b"%PDF-c")),     # another invoice: remaining 10 ctn seaweed
             ("invoice_files", ("copy-of-inv.pdf", b"%PDF-a"))]    # the very same file again
    r = client.post("/api/check", files=files)
    assert r.status_code == 200, r.text
    data = r.json()
    rep = data["report"]
    assert [i["invoice_no"] for i in data["invoices"]] == ["INV-2611-0457", "INV-2611-0458"]
    assert data["invoices"][0]["source_files"] == ["inv.pdf", "inv-page2.pdf"]
    assert rep["invoice_count"] == 2 and len(rep["lines"]) == 4
    seaweed = [l for l in rep["lines"] if l["po_index"] == 1]
    assert len(seaweed) == 2
    for l in seaweed:  # 40 ctn + 10 ctn = 50 ctn = PO
        q = next(c for c in l["checks"] if c["check"] == "Quantity")
        assert q["status"] == "pass" and "= 50 CTN" in q["detail"]
    assert rep["not_delivered"] == []                       # corn came on page 2
    checks = {(c.get("group"), c["check"]): c for c in rep["header_checks"]}
    assert checks[("INV-2611-0457", "Pages")]["status"] == "info"
    assert checks[(None, "Duplicate file")]["status"] == "warn"
    assert len(rep["packing_list_draft"]["lines"]) == 4
    hist = client.get(f"/api/history/{data['check_id']}").json()
    assert len(hist["docs"]) == 2 and hist["summary"]["invoice_no"] == "INV-2611-0457, INV-2611-0458"


def test_over_delivery_across_two_invoices():
    from app.validation import group_invoices
    po, inv1 = _sample()
    inv2 = asyncio.run(mock_ai.extract_invoice("second.pdf", b""))
    inv2.lines[0].qty = 20                                   # 40 + 20 = 60 ctn > 50 ctn ordered
    inv2.lines[0].amount = 20 * 72000
    invoices, _ = group_invoices([("a.pdf", inv1), ("b.pdf", inv2)])
    combined = [l for i in invoices for l in i.lines]
    from app.schemas import Invoice
    rep = validate(po, invoices, asyncio.run(mock_ai.match_lines(po, Invoice(lines=combined))))
    sw = [l for l in rep["lines"] if l["po_index"] == 1]
    assert all(next(c for c in l["checks"] if c["check"] == "Quantity")["status"] == "fail" for l in sw)
    assert rep["overall"] == "fail"


def test_same_invoice_uploaded_twice_counts_once():
    from app.validation import group_invoices
    _, a = _sample()
    _, b = _sample()
    invoices, notices = group_invoices([("scan.pdf", a), ("photo.jpg", b)])
    assert len(invoices) == 1 and len(invoices[0].lines) == 2
    assert notices[0]["check"] == "Duplicate copy" and notices[0]["status"] == "warn"


# ---------------------------------------------------------------- master data

def _master_xlsx(rows):
    """Same layout as the team's 'Master Data for Local Supplier.xlsx': a note row, then the header row."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append([None, None, None, None, None, None, None, None, "to check cold chain of MVE"])
    ws.append(["No", "Author", "Principal", "Brand", "SAP Code ", "SAP Description ", "Supplier Product Code",
               "Supplier Product Description ", "PcsPerCtn", "Cold Chain (Storage Temperature)", "UOM (Ctn /Pcs) in PO",
               "UOM (Ctn /Pcs) in Deli Note/Invoice", "Deli Note Type", "Invoice Type", "Remarks"])
    for r in rows:
        ws.append(r[:8] + [PACKS.get(r[4], "")] + r[8:])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


HONESTY_ROWS = [
    [1, "A", "Honesty", "Moshi", 4001111002, "Moshi Potato Chips BBQ Original 65g (1x60pcs)", "-",
     "Moshi BBQ Original Chips 65g", "Aircon", "Ctn", "Ctn", "Computerized", "Computerized", "Standard Format"],
    [2, "A", "Honesty", "Moshi", 4001111003, "Moshi Potato Chips Seaweed 65g (1x60pcs)", "-",
     "Moshi Seaweed Chips 65g", "Aircon", "Ctn", "Ctn", "Computerized", "Computerized", "Standard Format"],
    [3, "A", "Other Co", "Other", "131205440050", "MASTER KING MALA HOT POT SAUCE 1KG", "-",
     "Malar Hot Pot Paste မာလာ‌‌ဟော့ပေါ့ (1kg)", "Dry", "Ctn", "Pcs", "Computerized", "Handwritten", "Manual"],
]
PACKS = {4001111002: 60, 4001111003: 60}  # PcsPerCtn column; blank for the third row


def test_master_parse_team_layout():
    from app.master_data import norm, parse_master, similarity
    rows, cols = parse_master("master.xlsx", _master_xlsx(HONESTY_ROWS))
    assert len(rows) == 3 and "SAP Description" in cols and "Supplier Product Description" in cols
    assert rows[0]["sap_code"] == "4001111002" and rows[0]["supplier_code"] == "" and rows[0]["supplier"] == "Honesty"
    assert rows[2]["invoice_uom"] == "Pcs" and rows[0]["storage_temperature"] == "Aircon"
    assert rows[0]["pcs_per_ctn"] == "60" and rows[2]["pcs_per_ctn"] == "" and "PcsPerCtn" in cols
    # Myanmar text with zero-width joiners and an AI translation in [brackets] still matches
    assert similarity("Malar Hot Pot Paste မာလာဟော့ပေါ့ (1 kg) [Mala hot pot paste]", rows[2]["supplier_description"]) == 1.0
    assert norm("Tom Yum Paste (5kg)") == "tom yum paste 5 kg"
    assert similarity("Omi Yam Chips BBQ 35g", "Omi Yam Chips BBQ 70g") < 0.8   # different size


def test_master_upload_is_shared_and_used_by_checks():
    from app import db
    client = TestClient(app, client=LOCAL)
    try:
        r = client.post("/api/master", files={"file": ("Master Data.xlsx", _master_xlsx(HONESTY_ROWS))})
        assert r.status_code == 200, r.text
        assert client.get("/api/status").json()["master"]["row_count"] == 3   # every user sees the same copy
        assert len(client.get("/api/master").json()["items"]) == 3

        r = client.post("/api/check", files={"po_file": ("po.xlsx", _xlsx_bytes()), "invoice_files": ("inv.pdf", b"%PDF")})
        rep = r.json()["report"]
        desc = next(c for c in rep["lines"][0]["checks"] if c["check"] == "Description")
        assert desc["status"] == "pass" and "Master data" in desc["detail"] and "4001111002" in desc["detail"]
        md = next(c for c in rep["header_checks"] if c["check"] == "Master data")
        assert md["detail"].startswith("2 of 3 PO items found")              # corn snack is not in master data
        assert rep["packing_list_draft"]["header"]["storage_temperature"] == "Aircon"

        bad = client.post("/api/master", files={"file": ("x.xlsx", _xlsx_bytes())})
        assert bad.status_code == 400 and "SAP Description" in bad.json()["detail"]
    finally:
        db.replace_master([], "", [])
    assert client.get("/api/status").json()["master"] is None


def test_master_data_corrects_ai_match_and_flags_mismatch():
    from app.master_data import Master, MasterContext, parse_master
    from app.schemas import Invoice, InvoiceLine
    rows, _ = parse_master("m.xlsx", _master_xlsx(HONESTY_ROWS))
    po = asyncio.run(mock_ai.extract_po(""))
    ctx = MasterContext(Master(rows), po)
    doc = Invoice(lines=[InvoiceLine(description="Moshi Seaweed Chips 65g", qty=1, uom="CTN")])
    wrong = [LineMatch(invoice_index=0, po_index=0, description_status="similar", reason="AI guess")]
    fixed = ctx.refine(wrong, doc)
    assert fixed[0].po_index == 1 and "Master data" in fixed[0].reason      # master data wins over the AI
    assert ctx.check_line(0, "Moshi Seaweed Chips 65g")["status"] == "fail"
    assert ctx.check_line(1, "Moshi Seaweed Chips 65g")["status"] == "pass"


def test_master_invoice_unit_used_when_unit_not_printed():
    from app.master_data import Master, MasterContext
    from app.schemas import Invoice, POLine, PurchaseOrder
    po = PurchaseOrder(po_no="P1", lines=[POLine(sap_code="9001", description="Item", qty=6600, uom="PCS",
                                                 qty_pcs=6600, price_pcs=680, price_ctn=1000)])
    ctx = MasterContext(Master([{"supplier": "S", "sap_code": "9001", "sap_description": "Item",
                                 "supplier_description": "Item", "invoice_uom": "Pcs"}]), po)
    inv = Invoice(po_reference="P1", lines=[InvoiceLine(description="Item", qty=6600, uom=None, unit_price=690)])
    rep = validate(po, inv, [LineMatch(invoice_index=0, po_index=0, description_status="same", reason="ok")], ctx)
    checks = {c["check"]: c for c in rep["lines"][0]["checks"]}
    assert checks["Unit price"]["status"] == "fail"                         # price still has to match exactly
    assert checks["Unit"]["status"] == "info" and rep["lines"][0]["compare"]["basis"] == "PCS"
    assert checks["Quantity"]["status"] == "pass"


# ---------------------------------------------------------------- PcsPerCtn: invoice in PCS, PO in CTN

def _ctn_po_pcs_invoice(inv_line, pcs_per_ctn=30, packing_size=None):
    from app.master_data import Master, MasterContext
    from app.schemas import Invoice, POLine, PurchaseOrder
    po = PurchaseOrder(po_no="P1", lines=[POLine(sap_code="7001", description="Tamarind Flake 180G", qty=6.3, uom="CTN",
                                                 unit_price=36000, packing_size=packing_size)])
    ctx = MasterContext(Master([{"supplier": "S", "sap_code": "7001", "sap_description": "Tamarind Flake 180G",
                                 "supplier_description": "Tamarind Flake 180G", "pcs_per_ctn": str(pcs_per_ctn),
                                 "invoice_uom": "Pcs"}]), po)
    inv = Invoice(po_reference="P1", lines=[inv_line])
    rep = validate(po, inv, [LineMatch(invoice_index=0, po_index=0, description_status="same", reason="ok")], ctx)
    line = rep["lines"][0]
    return rep, line, {c["check"]: c for c in line["checks"]}


def test_invoice_in_pcs_uses_master_pcsperctn_for_po_pcs_price_and_amount():
    # PO 6.3 CTN at 36,000/CTN; invoice 189 PCS at 1,200/PCS; PcsPerCtn 30 -> PO = 189 PCS, 1,200/PCS
    rep, line, checks = _ctn_po_pcs_invoice(InvoiceLine(description="Tamarind Flake 180G", qty=189, uom="PCS",
                                                         unit_price=1200, amount=226800))
    c = line["compare"]
    assert checks["Unit price"]["status"] == "pass" and "30 pcs/ctn" in checks["Unit price"]["detail"]
    assert c["basis"] == "PCS" and c["pack"] == 30 and c["pack_source"] == "PcsPerCtn in master data"
    assert checks["Quantity"]["status"] == "pass" and "189 PCS matches PO" in checks["Quantity"]["detail"]
    po_v, inv_v = c["po_view"], c["inv_view"]
    assert po_v["ctn"] == 6.3 and po_v["pcs"] == 189 and po_v["price_pcs"] == 1200 and po_v["amount"] == 226800
    assert {"pcs", "price_pcs", "amount"} <= set(po_v["calc"])
    assert inv_v["ctn"] == 6.3 and inv_v["split"] == [6, 9] and inv_v["price_ctn"] == 36000
    d = rep["packing_list_draft"]["lines"][0]
    assert d["qty_ctn"] == 6 and d["qty_pcs"] == 9 and d["pcs_per_ctn"] == 30   # 6.3 ctn = 6 ctn + 9 pcs


def test_invoice_pcs_price_that_does_not_convert_still_fails():
    _, _, checks = _ctn_po_pcs_invoice(InvoiceLine(description="x", qty=189, uom="PCS", unit_price=1300))
    assert checks["Unit price"]["status"] == "fail" and "30 pcs/ctn" in checks["Unit price"]["detail"]


def test_cartons_plus_loose_pieces_on_one_line():
    # "2 ctns and 20 pcs" at 30 pcs/ctn = 80 pcs
    rep, line, checks = _ctn_po_pcs_invoice(InvoiceLine(description="x", qty_ctn=2, qty_pcs=20, unit_price=1200))
    assert checks["Quantity units"]["status"] == "info"
    assert line["compare"]["inv_qty"] == 80
    d = rep["packing_list_draft"]["lines"][0]
    assert d["qty_ctn"] == 2 and d["qty_pcs"] == 20


def test_master_pcsperctn_wins_over_packing_size_with_a_note():
    _, line, checks = _ctn_po_pcs_invoice(InvoiceLine(description="x", qty=189, uom="PCS", unit_price=1200),
                                          pcs_per_ctn=30, packing_size="24X1KG")
    assert line["compare"]["pack"] == 30 and checks["PcsPerCtn"]["status"] == "info"
    assert "24X1KG means 24" in checks["PcsPerCtn"]["detail"]


def test_packing_qty_split():
    from app.validation import packing_qty
    assert packing_qty({"ctn": 6.3, "pcs": 189}, 30) == (6, 9)
    assert packing_qty({"ctn": 6.3}, 30) == (6, 9)
    assert packing_qty({"ctn": 110, "pcs": 6600}, 60) == (110, None)
    assert packing_qty({"pcs": 75}, None) == (None, 75)
    assert packing_qty({"ctn": 2.5}, None) == (2.5, None)


# ---------------------------------------------------------------- sign-in through the Access Portal (UAM)

PORTAL = "http://portal.test"
APP = "http://app.test"


class FakePortal:
    """Stands in for the Access Portal's /oauth/token and /oauth/revoke (no network)."""

    def __init__(self, ttl=900, roles=("user",)):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.private = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                         serialization.NoEncryption())
        self.public = key.public_key().public_bytes(serialization.Encoding.PEM,
                                                    serialization.PublicFormat.SubjectPublicKeyInfo).decode()
        self.ttl, self.roles, self.aud, self.force_nonce, self.down = ttl, list(roles), "local-order", None, False
        self.codes, self.refresh, self.calls = {}, {}, []
        # what the next tokens look like (tests change these to make bad tokens)
        self.iss, self.email, self.sign_with = PORTAL, "aye@pahtama.com", self.private
        self.permissions = ["checks.run", "history.view", "history.delete", "masterdata.view", "masterdata.upload"]

    @staticmethod
    def other_key():
        """A key that isn't the portal's: tokens signed with it have a bad signature."""
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        return rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())

    def approve(self, authorize_url):
        """The user signs in at the portal: returns (code, state) as the portal sends them back."""
        from urllib.parse import parse_qs, urlsplit
        q = {k: v[0] for k, v in parse_qs(urlsplit(authorize_url).query).items()}
        assert q["client_id"] == "local-order" and q["code_challenge_method"] == "S256"
        assert q["response_type"] == "code" and q["scope"] == "openid profile email roles"
        code = f"code-{len(self.codes)}-{q['state'][:6]}"
        self.codes[code] = q
        return code, q["state"]

    def _tokens(self, nonce=None):
        import jwt
        import time
        now = int(time.time())
        claims = {"iss": self.iss, "aud": self.aud, "sub": "7", "preferred_username": "aye", "name": "Aye Aye",
                  "roles": self.roles, "permissions": self.permissions, "iat": now, "exp": now + self.ttl}
        if self.email:                                       # only when the account has one, like UAM
            claims["email"] = self.email
        id_claims = {**claims, **({"nonce": self.force_nonce or nonce} if nonce else {})}
        rt = f"rt-{len(self.calls)}"
        self.refresh[rt] = True
        return {"access_token": jwt.encode(claims, self.sign_with, algorithm="RS256"),
                "id_token": jwt.encode(id_claims, self.sign_with, algorithm="RS256"),
                "refresh_token": rt, "expires_in": self.ttl, "token_type": "Bearer"}

    async def post(self, url, data):
        import base64
        import hashlib
        import httpx
        self.calls.append((url.rsplit("/", 1)[-1], data.get("grant_type"), dict(data)))
        if self.down:
            raise httpx.ConnectError("portal is down")
        if url.endswith("/oauth/revoke"):
            self.refresh.pop(data["token"], None)
            return 200, {}
        if data["grant_type"] == "authorization_code":
            q = self.codes.pop(data["code"], None)
            challenge = base64.urlsafe_b64encode(hashlib.sha256(data["code_verifier"].encode()).digest()).rstrip(b"=")
            if not q or q["redirect_uri"] != data["redirect_uri"] or challenge.decode() != q["code_challenge"]:
                return 400, {"error": "invalid_grant"}
            return 200, self._tokens(q["nonce"])
        if data["grant_type"] == "refresh_token":
            if not self.refresh.pop(data["refresh_token"], None) or not self.roles:
                return 400, {"error": "invalid_grant", "error_description": "User no longer has access"}
            return 200, self._tokens()
        return 400, {"error": "unsupported_grant_type"}


def _portal(monkeypatch, tmp_path, **kw):
    from app import config, sso
    portal = FakePortal(**kw)
    key_file = tmp_path / "portal_public_key.pem"
    key_file.write_text(portal.public)
    for name, value in {"PORTAL_URL": PORTAL, "PORTAL_ISSUER": PORTAL, "PORTAL_INTERNAL_URL": PORTAL,
                        "PORTAL_CLIENT_ID": "local-order", "PORTAL_CLIENT_SECRET": "", "APP_URL": APP,
                        "PORTAL_PUBLIC_KEY_FILE": str(key_file)}.items():
        monkeypatch.setattr(config, name, value)
    monkeypatch.setattr(sso, "_post", portal.post)
    monkeypatch.setattr(sso, "_key", {})
    return portal


def _sign_in(client, portal, next_path="/"):
    r = client.get("/auth/login", params={"next": next_path}, follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"].startswith(PORTAL + "/oauth/authorize?")
    code, state = portal.approve(r.headers["location"])
    return client.get("/auth/callback", params={"code": code, "state": state}, follow_redirects=False)


def test_portal_sign_in(monkeypatch, tmp_path):
    from app import sso
    portal = _portal(monkeypatch, tmp_path)
    c = TestClient(app, client=("10.0.0.25", 50000))
    r = c.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/auth/login?next=%2F"
    r = c.get("/api/history")
    assert r.status_code == 401 and r.json()["sign_in"] is True
    assert c.get("/healthz").json() == {"ok": True}                       # server check without signing in
    r = _sign_in(c, portal, "/")
    assert r.status_code == 303 and r.headers["location"] == "/"
    assert "httponly" in r.headers["set-cookie"].lower() and sso.COOKIE in r.headers["set-cookie"]
    assert c.get("/api/history").status_code == 200
    assert 'id="view-invoice"' in c.get("/").text
    s = c.get("/api/status").json()
    assert s["sign_in"] is True and s["can_set_key"] is False
    assert s["user"] == {"name": "Aye Aye", "username": "aye", "email": "aye@pahtama.com", "employee_no": "",
                         "roles": ["user"]}
    # the API key can't be changed from a browser on the server
    assert c.post("/api/settings/api-key", json={"api_key": "sk-ant-" + "x" * 30}).status_code == 403
    # the server PC itself has to sign in too
    assert TestClient(app, client=LOCAL).get("/api/history").status_code == 401


def test_portal_sign_in_refuses_bad_answers(monkeypatch, tmp_path):
    portal = _portal(monkeypatch, tmp_path)
    c = TestClient(app, client=("10.0.0.25", 50000))
    # a callback that this browser didn't start
    r = c.get("/auth/callback", params={"code": "x", "state": "made-up"})
    assert r.status_code == 400 and "Sign in again" in r.text
    # the portal says the user has no role in this app
    r = c.get("/auth/callback", params={"error": "access_denied"})
    assert r.status_code == 403 and "No access yet" in r.text
    # a token issued for another app (e.g. PAF) is not accepted here
    portal.aud = "promotion-approval"
    assert "Sign-in didn&#x27;t work" in _sign_in(c, portal).text
    # a replayed ID token (wrong nonce) is not accepted
    portal.aud, portal.force_nonce = "local-order", "someone-elses-nonce"
    r = _sign_in(c, portal)
    assert r.status_code == 400 and "nonce" in r.text
    assert c.get("/api/history").status_code == 401
    # only pages of this app after signing in, never another website
    from app.sso import safe_next
    assert [safe_next(p) for p in ("//evil.example", "https://evil.example", "/auth/login", "/x?y=1")] == \
        ["/", "/", "/", "/x?y=1"]


def _token_runs_out():
    """Make every session due for a re-check with the portal (as after 15 minutes)."""
    import time
    from app import db
    with db._conn() as con:
        con.execute("UPDATE sessions SET access_expires = ?", (time.time() - 1,))


def test_portal_access_is_rechecked_when_the_token_runs_out(monkeypatch, tmp_path):
    portal = _portal(monkeypatch, tmp_path)
    c = TestClient(app, client=("10.0.0.25", 50000))
    _sign_in(c, portal)
    assert c.get("/api/history").status_code == 200
    assert not [x for x in portal.calls if x[1] == "refresh_token"]       # not due yet: no call to the portal
    _token_runs_out()
    assert c.get("/api/history").status_code == 200
    refreshes = [x for x in portal.calls if x[1] == "refresh_token"]
    assert len(refreshes) == 1 and refreshes[0][2]["refresh_token"] == "rt-1"
    _token_runs_out()
    portal.down = True                                      # portal briefly unreachable: stay signed in
    assert c.get("/api/history").status_code == 200
    _token_runs_out()
    portal.down, portal.roles = False, []                   # role removed in the portal: access ends
    r = c.get("/api/history")
    assert r.status_code == 401 and r.json()["sign_in"] is True
    assert c.get("/api/history").status_code == 401         # and the session is gone

def test_portal_sign_out(monkeypatch, tmp_path):
    portal = _portal(monkeypatch, tmp_path)
    c = TestClient(app, client=("10.0.0.25", 50000))
    _sign_in(c, portal)
    assert c.get("/api/history").status_code == 200
    r = c.post("/auth/logout", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == (PORTAL + "/oauth/logout?client_id=local-order&post_logout_redirect_uri="
                                     "http%3A%2F%2Fapp.test%2F")
    assert any(x[0] == "revoke" for x in portal.calls)      # its refresh token is cancelled at the portal
    assert c.get("/api/history").status_code == 401


def test_without_portal_only_this_pc(monkeypatch):
    from app import config
    monkeypatch.setattr(config, "PORTAL_URL", "")
    other_pc = TestClient(app, client=("10.0.0.25", 50000))
    assert other_pc.get("/api/history").status_code == 403
    r = other_pc.get("/")
    assert r.status_code == 403 and "Not available from this computer" in r.text
    assert other_pc.get("/healthz").status_code == 200
    this_pc = TestClient(app, client=LOCAL)
    assert this_pc.get("/api/history").status_code == 200
    s = this_pc.get("/api/status").json()
    assert s["sign_in"] is False and s["can_set_key"] is True and s["user"] is None
    assert len(s["permissions"]) == 5                       # own PC: everything


# ---------------------------------------------------------------- the UAM integration guide's checks

def test_uam_guide_token_checks(monkeypatch, tmp_path):
    """Good token; wrong issuer, wrong audience, expired and bad signature are refused (guide, step 6)."""
    portal = _portal(monkeypatch, tmp_path)

    def sign_in():
        c = TestClient(app, client=("10.0.0.25", 50000))
        return _sign_in(c, portal), c

    r, c = sign_in()                                            # good token
    assert r.status_code == 303 and c.get("/api/history").status_code == 200
    bad = {"wrong issuer": {"iss": "http://another-portal.test"},
           "wrong audience": {"aud": "promotion-approval"},
           "expired": {"ttl": -120},                            # more than the 60 s clock difference allowed
           "bad signature": {"sign_with": FakePortal.other_key()}}
    for case, change in bad.items():
        saved = {k: getattr(portal, k) for k in change}
        for k, v in change.items():
            setattr(portal, k, v)
        r, c = sign_in()
        assert r.status_code == 400 and "Sign-in didn" in r.text, case
        assert c.get("/api/history").status_code == 401, case
        for k, v in saved.items():
            setattr(portal, k, v)


def test_uam_guide_missing_permission_is_403(monkeypatch, tmp_path):
    portal = _portal(monkeypatch, tmp_path)
    portal.roles, portal.permissions = ["viewer"], ["history.view", "masterdata.view"]
    c = TestClient(app, client=("10.0.0.25", 50000))
    _sign_in(c, portal)
    assert c.get("/api/history").status_code == 200
    assert c.get("/api/master").status_code == 200
    r = c.delete("/api/history/999999")
    assert r.status_code == 403 and "history.delete" in r.json()["detail"]
    assert c.post("/api/master", files={"file": ("m.xlsx", b"x")}).status_code == 403
    assert c.post("/api/check", files={"po_file": ("po.xlsx", b"x"), "invoice_files": ("inv.pdf", b"x")}).status_code == 403
    assert c.post("/api/delivery-check", files={"do_files": ("do.pdf", b"x")}).status_code == 403
    assert c.get("/api/pos").status_code == 403
    assert c.get("/api/status").json()["permissions"] == ["history.view", "masterdata.view"]


def test_uam_guide_user_without_email(monkeypatch, tmp_path):
    """Some staff have only an Employee No.: they can use the app (identified by sub, not email)."""
    from app import db, sso
    portal = _portal(monkeypatch, tmp_path)
    portal.email = None
    c = TestClient(app, client=("10.0.0.25", 50000))
    assert _sign_in(c, portal).status_code == 303
    assert c.get("/api/history").status_code == 200
    assert c.get("/api/status").json()["user"]["email"] == ""
    session = db.session_get(sso._hash(c.cookies.get(sso.COOKIE)))
    assert session["user"]["sub"] == "7"


# ---------------------------------------------------------------- Send the packing list by email

class FakeSMTP:
    """Stands in for the mail server: keeps what would have been sent."""
    sent, logins, tls = [], [], []

    def __init__(self, host, port, timeout=None):
        self.host, self.port = host, port

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def ehlo(self):
        pass

    def starttls(self, context=None):
        FakeSMTP.tls.append(True)

    def login(self, user, password):
        FakeSMTP.logins.append(user)

    def send_message(self, msg, to_addrs=None):
        FakeSMTP.sent.append((msg, list(to_addrs)))
        return {}


PL_BODY = {"header": {"supplier_name": "Honesty", "po_no": "HS261002", "sap_po_no": "22581", "deli_date": "2026-12-07",
                      "remark": "1st Time Delivery", "storage_temperature": "Dry"},
           "lines": [{"sap_code": "4001111002", "description": "Moshi BBQ 65g", "packing_size": "1x60",
                      "mfg_date": "2026-10-16", "exp_date": "2027-04-16", "qty_ctn": 110}]}


def _mail_setup(monkeypatch, host="smtp.test"):
    from app import config, mailer
    for name, value in {"SMTP_HOST": host, "SMTP_PORT": 587, "SMTP_USER": "orders@pahtama.test",
                        "SMTP_PASSWORD": "x", "SMTP_FROM": "Local Order Verification <orders@pahtama.test>",
                        "SMTP_USE_TLS": True}.items():
        monkeypatch.setattr(config, name, value)
    monkeypatch.setattr(mailer.smtplib, "SMTP", FakeSMTP)
    FakeSMTP.sent, FakeSMTP.logins, FakeSMTP.tls = [], [], []


def test_email_packing_list_without_generating_it_first(monkeypatch):
    _mail_setup(monkeypatch)
    c = TestClient(app, client=LOCAL)
    assert c.get("/api/status").json()["email"] == {"enabled": True,
                                                    "from": "Local Order Verification <orders@pahtama.test>"}
    r = c.post("/api/packing-list/email", json={"to": "wh@pahtama.com; boss@pahtama.com",
                                                "cc": ["qa@pahtama.com", "WH@pahtama.com"], "subject": "",
                                                "message": "Dear team,\n\nPlease see attached.", "packing_list": PL_BODY})
    assert r.status_code == 200, r.text
    assert r.json()["to"] == ["wh@pahtama.com", "boss@pahtama.com"] and r.json()["cc"] == ["qa@pahtama.com"]
    msg, rcpts = FakeSMTP.sent[0]
    assert rcpts == ["wh@pahtama.com", "boss@pahtama.com", "qa@pahtama.com"]
    assert msg["To"] == "wh@pahtama.com, boss@pahtama.com" and msg["Cc"] == "qa@pahtama.com"
    assert msg["Subject"] == "Packing List - PO HS261002 - Honesty" and msg["Reply-To"] is None
    assert FakeSMTP.tls and FakeSMTP.logins == ["orders@pahtama.test"]
    files = [p for p in msg.iter_attachments()]
    assert len(files) == 1 and files[0].get_filename().startswith("Packing List_HS261002_")
    data = files[0].get_payload(decode=True)
    assert data[:2] == b"PK"                                                   # a real .xlsx file
    wb = openpyxl.load_workbook(io.BytesIO(data))
    assert any("Moshi BBQ 65g" == cell.value for row in wb.active.iter_rows() for cell in row)
    text = msg.get_body(preferencelist=("plain",)).get_content()
    assert "Please see attached." in text and "PO No.: HS261002" in text


def test_email_refuses_bad_or_missing_addresses_and_no_mail_server(monkeypatch):
    _mail_setup(monkeypatch)
    c = TestClient(app, client=LOCAL)
    send = lambda **kw: c.post("/api/packing-list/email", json={"packing_list": PL_BODY, **kw})  # noqa: E731
    r = send(to="warehouse, wh@pahtama.com")
    assert r.status_code == 400 and "Not an email address: warehouse" in r.json()["detail"]
    assert send(to="").status_code == 400
    assert send(to=[f"u{i}@pahtama.com" for i in range(21)]).status_code == 400
    assert send(to="wh@pahtama.com", packing_list={"header": {}, "lines": []}).status_code in (400, 422)
    assert not FakeSMTP.sent
    _mail_setup(monkeypatch, host="")                                          # email not set up
    r = send(to="wh@pahtama.com")
    assert r.status_code == 503 and "SMTP_HOST" in r.json()["detail"]
    assert c.get("/api/status").json()["email"]["enabled"] is False


def test_email_reply_goes_to_the_signed_in_user(monkeypatch, tmp_path):
    portal = _portal(monkeypatch, tmp_path)
    _mail_setup(monkeypatch)
    c = TestClient(app, client=("10.0.0.25", 50000))
    _sign_in(c, portal)
    r = c.post("/api/packing-list/email", json={"to": "wh@pahtama.com", "packing_list": PL_BODY})
    assert r.status_code == 200, r.text
    msg, _ = FakeSMTP.sent[0]
    assert msg["Reply-To"] == "aye@pahtama.com"
    assert "Sent by Aye Aye from Local Order Verification" in msg.get_body(preferencelist=("plain",)).get_content()


# ---------------------------------------------------------------- packing list: MFG/EXP dates from deli notes

def test_packing_list_rows_from_deli_notes_one_row_per_batch():
    from app.validation import rows_from_deli_notes
    po = asyncio.run(mock_ai.extract_po(""))
    do = asyncio.run(mock_ai.extract_delivery_order("DO-batch.pdf", b""))
    r = rows_from_deli_notes(po, [do], [asyncio.run(mock_ai.match_lines(po, do))])
    rows = [(x["sap_code"], x["mfg_date"], x["exp_date"], x["qty_ctn"], x["qty_pcs"]) for x in r["rows"]]
    assert rows == [("4001111002", "2026-10-16", "2027-04-16", 70, None),       # BBQ batch 1: 70 CTN
                    ("4001111002", "2026-10-20", "2027-04-20", 40, None),       # BBQ batch 2: 40 CTN
                    ("4001111003", "2026-10-18", "2027-04-18", 40, 30)]         # 2,430 PCS at 60/ctn = 40 CTN + 30 PCS
    assert r["rows"][0]["description"] == po.lines[0].description and r["rows"][0]["pcs_per_ctn"] == 60
    assert [(i["sap_code"], i["batches"], i["dated"]) for i in r["items"]] == [("4001111002", 2, True),
                                                                               ("4001111003", 1, True)]
    assert r["deli_notes"][0]["do_no"] == "DO-BATCH" and r["deli_notes"][0]["dated"] == 3 and not r["unmatched"]
    # the same deli note again (e.g. its PDF and its Excel) counts once
    twice = rows_from_deli_notes(po, [do, do], [asyncio.run(mock_ai.match_lines(po, do))] * 2)
    assert [x["qty_ctn"] for x in twice["rows"]] == [70, 40, 40] and twice["deli_notes"][1]["skipped"]


def test_delivery_check_makes_the_packing_list_from_the_deli_notes():
    client = TestClient(app, client=LOCAL)
    for h in client.get("/api/history?kind=delivery").json():            # this PO starts with no deliveries
        client.delete(f"/api/history/{h['id']}")
    po_id = client.post("/api/check", files={"po_file": ("po.xlsx", _xlsx_bytes()),
                                             "invoice_files": ("x.pdf", b"%PDF-x")}).json()["check_id"]
    r = client.post("/api/delivery-check", data={"po_check_id": str(po_id), "include_history": "true"},
                    files=[("invoice_files", ("x.pdf", b"%PDF-i")), ("do_files", ("DO-batch.pdf", b"%PDF-d")),
                           ("do_files", ("DO-batch.xlsx", b"PK-excel"))])     # its Excel too: same deli note number
    assert r.status_code == 200, r.text
    check_id, pl = r.json()["check_id"], r.json()["report"]["packing_list_draft"]
    assert pl["header"] == {"supplier_name": "Honesty", "po_no": "HS261002", "sap_po_no": "22581",
                            "remark": "1st Time Delivery", "deli_date": "2026-11-05", "storage_temperature": "Dry"}
    rows = [(l["sap_code"], l["mfg_date"], l["exp_date"], l["qty_ctn"], l["qty_pcs"]) for l in pl["lines"]]
    assert rows == [("4001111002", "2026-10-16", "2027-04-16", 70, None),   # BBQ batch 1
                    ("4001111002", "2026-10-20", "2027-04-20", 40, None),   # BBQ batch 2
                    ("4001111003", "2026-10-18", "2027-04-18", 40, 30)]     # 2,430 PCS = 40 CTN + 30 PCS
    saved = client.get(f"/api/history/{check_id}").json()
    assert saved["report"]["packing_list_draft"]["lines"] == pl["lines"]
    r = client.post("/api/packing-list", json={"header": pl["header"], "lines": pl["lines"], "check_id": check_id})
    assert r.status_code == 200 and r.content[:2] == b"PK"
    assert client.get(f"/api/history/{check_id}").json()["packing_list"]["lines"][1]["mfg_date"] == "2026-10-20"


def test_delivery_remark_from_the_delivery_count():
    from app.delivery import _ordinal
    assert [_ordinal(n) for n in (1, 2, 3, 4, 11, 12, 13, 21, 22, 23)] == \
        ["1st", "2nd", "3rd", "4th", "11th", "12th", "13th", "21st", "22nd", "23rd"]

def test_excel_and_csv_deli_notes_are_read_as_cell_text():
    from app import ai
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Item", "Qty", "Unit", "MFG", "EXP"])
    ws.append(["Moshi BBQ 65g", 70, "CTN", "2026-10-16", "2027-04-16"])
    buf = io.BytesIO()
    wb.save(buf)
    block = ai._doc_block("DO-0612.xlsx", buf.getvalue(), "Delivery order")
    assert block["type"] == "text" and "delivery order is a spreadsheet" in block["text"]
    assert "A2=Moshi BBQ 65g" in block["text"] and "E2=2027-04-16" in block["text"]
    csv_block = ai._doc_block("DO-0613.csv", b"Item,Qty\nFish sauce,150\n", "Delivery order")
    assert "C1=Fish sauce" in csv_block["text"] and "C2=150" in csv_block["text"]
    import pytest
    with pytest.raises(ValueError, match="PDF, an image .* or an Excel/CSV file"):
        ai._doc_block("DO-0614.docx", b"x", "Delivery order")