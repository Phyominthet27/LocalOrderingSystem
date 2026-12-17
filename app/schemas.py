"""Data shapes shared by the API, the AI layer and the Excel writer."""
from typing import List, Optional

from pydantic import BaseModel


class POLine(BaseModel):
    line_no: Optional[str] = None
    sap_code: Optional[str] = None
    description: str
    qty: Optional[float] = None
    uom: Optional[str] = None
    unit_price: Optional[float] = None
    amount: Optional[float] = None
    packing_size: Optional[str] = None
    # Per-unit values when the PO shows them separately (e.g. both a PCS price and a CTN price)
    qty_pcs: Optional[float] = None
    qty_ctn: Optional[float] = None
    price_pcs: Optional[float] = None
    price_ctn: Optional[float] = None
    remark: Optional[str] = None  # the line's Remark column, e.g. "1.5% replacement stock for MKT"


class PurchaseOrder(BaseModel):
    supplier_name: Optional[str] = None
    po_no: Optional[str] = None
    sap_po_no: Optional[str] = None
    po_date: Optional[str] = None
    currency: Optional[str] = None
    lines: List[POLine] = []


class InvoiceLine(BaseModel):
    description: str
    item_code: Optional[str] = None  # supplier's product code printed on the line, if any
    qty: Optional[float] = None
    uom: Optional[str] = None
    unit_price: Optional[float] = None
    amount: Optional[float] = None
    packing_size: Optional[str] = None
    mfg_date: Optional[str] = None
    exp_date: Optional[str] = None
    batch_no: Optional[str] = None
    qty_pcs: Optional[float] = None
    qty_ctn: Optional[float] = None
    price_pcs: Optional[float] = None
    price_ctn: Optional[float] = None
    unclear: bool = False  # AI could not read this line with confidence (e.g. handwriting)
    invoice_ref: Optional[str] = None  # which invoice this line came from (set when several invoices are checked)
    remark: Optional[str] = None  # the line's Remark column, e.g. "1.5%, FOC -INV-000307"


class Invoice(BaseModel):
    supplier_name: Optional[str] = None
    invoice_no: Optional[str] = None
    invoice_date: Optional[str] = None
    po_reference: Optional[str] = None
    currency: Optional[str] = None
    total_amount: Optional[float] = None
    is_handwritten: bool = False
    notes: Optional[str] = None
    source_files: List[str] = []  # uploaded files (pages/photos) this invoice was read from
    lines: List[InvoiceLine] = []


class DeliveryOrderLine(BaseModel):
    description: str
    item_code: Optional[str] = None
    qty: Optional[float] = None
    uom: Optional[str] = None
    packing_size: Optional[str] = None
    mfg_date: Optional[str] = None
    exp_date: Optional[str] = None
    batch_no: Optional[str] = None
    qty_pcs: Optional[float] = None
    qty_ctn: Optional[float] = None
    unclear: bool = False
    remark: Optional[str] = None  # the line's Remark column, e.g. "FOC"


class DeliveryOrder(BaseModel):
    supplier_name: Optional[str] = None
    do_no: Optional[str] = None
    do_date: Optional[str] = None
    po_reference: Optional[str] = None
    is_handwritten: bool = False
    notes: Optional[str] = None
    source_file: Optional[str] = None
    lines: List[DeliveryOrderLine] = []


class LineMatch(BaseModel):
    invoice_index: int
    po_index: Optional[int] = None
    description_status: str  # "same" | "similar" | "different" | "no_match"
    reason: str


class PackingListHeader(BaseModel):
    supplier_name: str = ""
    po_no: str = ""
    sap_po_no: str = ""
    remark: str = ""
    deli_date: str = ""
    storage_temperature: str = "Dry"


class PackingListLine(BaseModel):
    sap_code: str = ""
    description: str = ""
    packing_size: str = ""
    mfg_date: Optional[str] = None  # ISO yyyy-mm-dd
    exp_date: Optional[str] = None
    qty_ctn: Optional[float] = None  # whole cartons
    qty_pcs: Optional[float] = None  # loose pieces of a part carton only (6.3 ctn at 30/ctn -> 6 ctn + 9 pcs)
    remarks: str = ""
    pcs_per_ctn: Optional[float] = None  # used by the editor to split part cartons; not written to Excel


class PackingListRequest(BaseModel):
    header: PackingListHeader
    lines: List[PackingListLine]
    check_id: Optional[int] = None  # history record to attach the packing list to


class ValidateRequest(BaseModel):
    po: PurchaseOrder
    invoice: Optional[Invoice] = None
    invoices: List[Invoice] = []
