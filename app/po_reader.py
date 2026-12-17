"""Turn an uploaded PO spreadsheet into plain text Claude can read.

The PO layout varies between suppliers and exports, so instead of hard-coding
column positions we hand Claude every non-empty cell with its coordinate.
"""
import csv
import datetime as dt
import io

import openpyxl

MAX_ROWS_PER_SHEET = 1000
MAX_CHARS = 400_000


def _fmt(value) -> str:
    if isinstance(value, (dt.datetime, dt.date)):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).replace("\n", " ").strip()


def spreadsheet_to_text(filename: str, data: bytes, kind: str = "PO") -> str:
    """Spreadsheet -> cell-coordinate=value text for Claude. `kind` names the document in error messages."""
    name = filename.lower()
    parts = []
    if name.endswith(".csv"):
        text = data.decode("utf-8-sig", errors="replace")
        for r, row in enumerate(csv.reader(io.StringIO(text)), start=1):
            cells = [f"C{c}={v.strip()}" for c, v in enumerate(row, start=1) if v.strip()]
            if cells:
                parts.append(f"R{r}: " + " | ".join(cells))
            if r >= MAX_ROWS_PER_SHEET:
                break
        out = "\n".join(parts)
    elif name.endswith((".xlsx", ".xlsm")):
        try:
            wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True, read_only=True)
        except Exception as e:
            raise ValueError(f"Could not open the {kind} file - is it a valid Excel workbook (and not password-protected)?") from e
        for ws in wb.worksheets:
            parts.append(f"### Sheet: {ws.title}")
            for r, row in enumerate(ws.iter_rows(values_only=True), start=1):
                cells = [
                    f"{openpyxl.utils.get_column_letter(c)}{r}={_fmt(v)}"
                    for c, v in enumerate(row, start=1)
                    if v is not None and _fmt(v) != ""
                ]
                if cells:
                    parts.append(" | ".join(cells))
                if r >= MAX_ROWS_PER_SHEET:
                    parts.append("(sheet truncated)")
                    break
        out = "\n".join(parts)
    else:
        raise ValueError(f"{kind} file must be .xlsx, .xlsm or .csv (save .xls files as .xlsx first).")

    if len(out) > MAX_CHARS:
        raise ValueError(f"{kind} spreadsheet is too large to check in one pass; please upload only the {kind} sheet.")
    if not out.strip():
        raise ValueError(f"{kind} spreadsheet appears to be empty.")
    return out
