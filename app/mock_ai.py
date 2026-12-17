"""Offline stand-in for ai.py, enabled with MOCK_AI=1.

Returns fixed sample data (based on the sample packing list) so the UI and
Excel output can be demoed or tested without an Anthropic API key.

Invoice file names pick the demo data:
- "new-price"  -> invoice INV-2611-0612 with a higher BBQ price (shows the unusual price alert)
- "second"     -> a second invoice INV-2611-0458 with the remaining 10 ctn of Seaweed
- "page2"      -> a later page without an invoice number (joined to the file before it)
- "kansein"    -> a Kan Sein invoice counted in PCS (use with a PO file that contains "TAMARIND")
- "DO-001" etc -> the invoice for that demo deli note (add "short" for 200 pcs less seaweed than delivered,
                  "unitmix" for seaweed written as 20 cartons without a unit while the deli note says 1,200 PCS)
- anything else -> invoice INV-2611-0457
Deli note file names: "batch" -> a deli note with MFG/EXP dates (BBQ in two batches); others mirror DO-001 etc.
"""
import re
from typing import List

from .ai import AIError  # noqa: F401  (re-exported so main.py can catch it)
from .schemas import (DeliveryOrder, DeliveryOrderLine, Invoice, InvoiceLine, LineMatch, POLine,
                      PurchaseOrder)


async def extract_po(po_text: str) -> PurchaseOrder:
    if "TAMARIND" in po_text.upper():  # PO in cartons, priced per carton only (like the SAP PO)
        return PurchaseOrder(
            supplier_name="KAN SEIN FOOD", po_no="KS261101", po_date="2026-11-20", currency="MMK", lines=[
                POLine(line_no="10", sap_code="131301440081", description="KAN SEIN TAMARIND FLAKE 180G",
                       qty=6.3, uom="CTN", unit_price=36000, amount=226800),
                POLine(line_no="20", sap_code="131301440077", description="KAN SEIN TAMARIND FLAKE 140G",
                       qty=10, uom="CTN", unit_price=48000, amount=480000),
            ])
    return PurchaseOrder(
        supplier_name="Honesty", po_no="HS261002", sap_po_no="22581", po_date="2026-10-20", currency="MMK",
        lines=[
            POLine(line_no="10", sap_code="4001111002", description="Moshi Potato Chips BBQ Original 65g (1x60pcs)",
                   qty=6600, uom="PCS", unit_price=1200, amount=7920000, packing_size="1x60",
                   qty_pcs=6600, qty_ctn=110, price_pcs=1200, price_ctn=72000),
            POLine(line_no="20", sap_code="4001111003", description="Moshi Potato Chips Seaweed 65g (1x60pcs)",
                   qty=3000, uom="PCS", unit_price=1200, amount=3600000, packing_size="1x60",
                   qty_pcs=3000, qty_ctn=50, price_pcs=1200, price_ctn=72000),
            POLine(line_no="30", sap_code="4001111010", description="Moshi Corn Snack Cheese 40g (1x100pcs)",
                   qty=5000, uom="PCS", unit_price=700, amount=3500000, packing_size="1x100"),
        ])


async def extract_invoice(filename: str, data: bytes) -> Invoice:
    name = filename.lower()
    do_ref = re.search(r"do-?\d+", name)
    if do_ref:  # the invoice for a demo deli note: same items and quantities ("short" = 200 pcs less seaweed)
        first = "1" in do_ref.group(0)
        bbq, seaweed = (60 if first else 50), (1000 if "short" in name else 1200)
        if "unitmix" in name:  # seaweed written as cartons without a unit (20), the deli note says 1,200 PCS
            return Invoice(
                supplier_name="Honesty Trading Co., Ltd", invoice_no=f"INV-{do_ref.group(0).upper()}",
                invoice_date="2026-11-05", po_reference="HS261002", currency="MMK", lines=[
                    InvoiceLine(description="Moshi BBQ Original Chips 65g", qty=bbq, uom="CTN", unit_price=72000,
                                amount=bbq * 72000, packing_size="1x60"),
                    InvoiceLine(description="Moshi Seaweed Chips 65g", qty=seaweed / 60, unit_price=72000,
                                amount=seaweed * 1200),
                ])
        return Invoice(
            supplier_name="Honesty Trading Co., Ltd", invoice_no=f"INV-{do_ref.group(0).upper()}",
            invoice_date="2026-11-05" if first else "2026-11-12", po_reference="HS261002", currency="MMK",
            total_amount=bbq * 72000 + seaweed * 1200, lines=[
                InvoiceLine(description="Moshi BBQ Original Chips 65g", qty=bbq, uom="CTN", unit_price=72000,
                            amount=bbq * 72000, packing_size="1x60"),
                InvoiceLine(description="Moshi Seaweed Chips 65g", qty=seaweed, uom="PCS", unit_price=1200,
                            amount=seaweed * 1200, packing_size="1x60"),
            ])
    if "kansein" in name:  # supplier invoices in pieces, price per piece
        return Invoice(supplier_name="Kan Sein Food", invoice_no="KS-INV-0391", invoice_date="2026-11-28",
                       po_reference="KS261101", currency="MMK", total_amount=706800, is_handwritten=True, lines=[
                           InvoiceLine(description="KAN SEIN TAMARIND FLAKE 180G", qty=189, uom="PCS", unit_price=1200,
                                       amount=226800, mfg_date="2026-11-01", exp_date="2027-11-01"),
                           InvoiceLine(description="KAN SEIN TAMARIND FLAKE 140G", qty=400, uom="PCS", unit_price=1200,
                                       amount=480000, mfg_date="2026-11-03", exp_date="2027-11-03"),
                       ])
    if "page2" in name:
        return Invoice(supplier_name="Honesty Trading Co., Ltd", total_amount=None, lines=[
            InvoiceLine(description="Moshi Corn Cheese 40g", qty=5000, uom="PCS", unit_price=700, amount=3500000,
                        packing_size="1x100", mfg_date="2026-10-20", exp_date="2027-04-20"),
        ])
    if "second" in name:
        return Invoice(
            supplier_name="Honesty Trading Co., Ltd", invoice_no="INV-2611-0458", invoice_date="2026-11-06",
            po_reference="HS261002", currency="MMK", total_amount=720000, lines=[
                InvoiceLine(description="Moshi Seaweed Chips 65g", qty=10, uom="CTN", unit_price=72000,
                            amount=720000, packing_size="1x60", mfg_date="2026-10-25", exp_date="2027-04-25"),
            ])
    new_price = "new-price" in name
    bbq_price = 82000 if new_price else 72000
    return Invoice(
        supplier_name="Honesty Trading Co., Ltd", invoice_no="INV-2611-0612" if new_price else "INV-2611-0457",
        invoice_date="2026-11-18" if new_price else "2026-11-04",
        po_reference="HS261002", currency="MMK", total_amount=bbq_price * 110 + 2880000, is_handwritten=False,
        lines=[
            InvoiceLine(description="Moshi BBQ Original Chips 65g", qty=110, uom="CTN", unit_price=bbq_price,
                        amount=bbq_price * 110, packing_size="1x60", mfg_date="2026-10-16", exp_date="2027-04-16"),
            InvoiceLine(description="Moshi Seaweed Chips 65g", qty=40, uom="CTN", unit_price=72000,
                        amount=2880000, packing_size="1x60", mfg_date="2026-10-18", exp_date="2027-04-18"),
        ])


async def extract_delivery_order(filename: str, data: bytes) -> DeliveryOrder:
    stem = filename.rsplit(".", 1)[0]
    if "batch" in stem.lower():  # a deli note with MFG/EXP dates: BBQ in two batches, seaweed in one
        return DeliveryOrder(
            supplier_name="Honesty Trading Co., Ltd", do_no=stem.upper(), do_date="2026-11-05", po_reference="HS261002",
            source_file=filename, lines=[
                DeliveryOrderLine(description="Moshi BBQ Original Chips 65g", qty=70, uom="CTN", qty_ctn=70,
                                  mfg_date="2026-10-16", exp_date="2027-04-16", batch_no="B1016"),
                DeliveryOrderLine(description="Moshi BBQ Original Chips 65g", qty=40, uom="CTN", qty_ctn=40,
                                  mfg_date="2026-10-20", exp_date="2027-04-20", batch_no="B1020"),
                DeliveryOrderLine(description="Moshi Seaweed Chips 65g", qty=2430, uom="PCS", qty_pcs=2430,
                                  mfg_date="2026-10-18", exp_date="2027-04-18"),
            ])
    first = "1" in stem
    return DeliveryOrder(
        supplier_name="Honesty Trading Co., Ltd", do_no=stem.upper(), do_date="2026-11-05" if first else "2026-11-12",
        po_reference="HS261002", source_file=filename,
        lines=[
            DeliveryOrderLine(description="Moshi BBQ Original Chips 65g", qty=60 if first else 50, uom="CTN",
                              qty_ctn=60 if first else 50, packing_size="1x60"),
            DeliveryOrderLine(description="Moshi Seaweed Chips 65g", qty=1200, uom="PCS", qty_pcs=1200,
                              packing_size="1x60"),
        ])


def _words(s: str) -> set:
    return set(re.findall(r"[a-z0-9]+", s.lower()))


async def match_lines(po: PurchaseOrder, doc, allow_repeat: bool = False, hints: str = "") -> List[LineMatch]:
    """Demo matcher: the PO line sharing the most words (at least 2) with the document line."""
    out = []
    for i, line in enumerate(doc.lines):
        scores = [(len(_words(line.description) & _words(p.description)), j) for j, p in enumerate(po.lines)]
        best, j = max(scores, default=(0, None))
        hit = best >= 2
        out.append(LineMatch(invoice_index=i, po_index=j if hit else None,
                             description_status="similar" if hit else "no_match",
                             reason="Same product: same brand, variant and size." if hit else "No PO item with this product."))
    return out
