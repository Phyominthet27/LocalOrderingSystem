"""Write the 'Packing List (to WH)' Excel file in the same layout as the sample template."""
import datetime as dt
import io
from typing import Optional

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.styles.colors import Color

from .schemas import PackingListRequest

FONT_NAME = "Aptos Narrow"
FONT = Font(name=FONT_NAME, size=10)
FONT_BOLD = Font(name=FONT_NAME, size=10, bold=True)
# Theme colour 3 (Text 2) at 90% tint - same light shade as the template
SHADE = PatternFill(fill_type="solid", fgColor=Color(theme=3, tint=0.8999908444471572))
LEFT = Alignment(horizontal="left", vertical="center")
CENTER = Alignment(horizontal="center", vertical="center")
CENTER_WRAP = Alignment(horizontal="center", vertical="center", wrap_text=True)
RIGHT = Alignment(horizontal="right", vertical="center")

COLUMNS = ["SAP Code", "Descriptions", "Packing Size", "MFG Date", "EXP Date",
           "Sum of Arrival Qty (By Ctn)", "Sum of Arrival Qty (By Pcs)", "Remarks"]
WIDTHS = {"A": 20.27, "B": 38.09, "C": 13, "D": 11.36, "E": 11.09, "F": 13, "G": 10.36, "H": 15}


def _parse_date(value: Optional[str]) -> Optional[dt.date]:
    if not value:
        return None
    try:
        return dt.date.fromisoformat(value[:10])
    except ValueError:
        return None


def _deli_date_text(value: str) -> str:
    d = _parse_date(value)
    return f"{d.day} {d:%b}'{d:%y}" if d else value


def _number_or_text(value: str):
    v = (value or "").strip()
    return int(v) if v.isdigit() and not v.startswith("0") else v


def _num(value: Optional[float]):
    if value is None:
        return None
    return int(value) if float(value).is_integer() else value


def build_packing_list(req: PackingListRequest) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Packing List (to WH)"

    h = req.header
    header_rows = [
        ("Supplier Name ", h.supplier_name),
        ("PO No.", h.po_no),
        ("SAP PO No.", _number_or_text(h.sap_po_no)),
        ("Remark", h.remark),
        ("Deli Date", _deli_date_text(h.deli_date)),
        ("Storagage Temperature", h.storage_temperature),
    ]
    for i, (label, value) in enumerate(header_rows, start=2):
        a = ws.cell(row=i, column=1, value=label)
        a.font, a.fill = FONT_BOLD, SHADE
        b = ws.cell(row=i, column=2, value=value if value != "" else None)
        b.font, b.fill, b.alignment = FONT, SHADE, LEFT

    head_row = 10
    for c, title in enumerate(COLUMNS, start=1):
        cell = ws.cell(row=head_row, column=c, value=title)
        cell.font, cell.fill = FONT_BOLD, SHADE
        if c >= 4:
            cell.alignment = CENTER_WRAP if c in (6, 7) else CENTER
    ws.row_dimensions[head_row].height = 39

    r = head_row + 1
    for line in req.lines:
        values = [
            line.sap_code, line.description, line.packing_size,
            _parse_date(line.mfg_date), _parse_date(line.exp_date),
            _num(line.qty_ctn), _num(line.qty_pcs), line.remarks or None,
        ]
        for c, v in enumerate(values, start=1):
            cell = ws.cell(row=r, column=c, value=v)
            cell.font = FONT
            if c in (1, 2):
                cell.alignment = LEFT
                if c == 1:
                    cell.number_format = "@"
            elif c in (4, 5):
                cell.alignment = CENTER
                cell.number_format = "mm-dd-yy"
            elif c in (6, 7):
                cell.alignment = RIGHT
                cell.number_format = "#,##0"
        r += 1

    first, last = head_row + 1, r - 1
    total_row = r
    for c in range(1, 9):
        cell = ws.cell(row=total_row, column=c)
        cell.font, cell.fill = (FONT_BOLD if c >= 7 else FONT), SHADE
    ws.cell(row=total_row, column=1, value="Grand Total")
    for c, col in ((6, "F"), (7, "G")):
        cell = ws.cell(row=total_row, column=c,
                       value=f"=SUM({col}{first}:{col}{last})" if last >= first else 0)
        cell.alignment = RIGHT
        cell.number_format = "#,##0"

    for col, w in WIDTHS.items():
        ws.column_dimensions[col].width = w

    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
