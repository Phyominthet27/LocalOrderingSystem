"""Product master data: how each supplier names each SAP item.

Uploaded once (Excel or CSV) and kept in the shared SQLite database, so every user of this
server works with the same copy. It is used to:
- tell the AI matcher which supplier description belongs to which SAP item,
- check each matched PO / invoice description pair (SAP Description <-> Supplier Product Description),
- fill gaps: SAP code, storage temperature, and the invoice unit when the invoice does not print it.
"""
import csv
import difflib
import io
import re
import unicodedata
from collections import Counter
from typing import Any, Dict, List, Optional, Sequence, Tuple

import openpyxl

from . import db
from .schemas import LineMatch, PurchaseOrder

MAX_ROWS = 20000
REQUIRED = ("sap_description", "supplier_description")
LABELS = {
    "supplier": "Principal / Supplier", "brand": "Brand", "sap_code": "SAP Code", "sap_description": "SAP Description",
    "supplier_code": "Supplier Product Code", "supplier_description": "Supplier Product Description",
    "pcs_per_ctn": "PcsPerCtn", "storage_temperature": "Storage Temperature", "po_uom": "UOM in PO",
    "invoice_uom": "UOM in Invoice", "remarks": "Remarks", "additional_remark": "Additional Remark",
}
STRONG = 0.97     # practically the same name: master data decides the PO line, even over the AI
CANDIDATE = 0.80  # similar enough to be the same product name


# ---------------------------------------------------------------- reading the uploaded file

def _words(h: Any) -> List[str]:
    return re.findall(r"[a-z0-9]+", str(h or "").lower())


def _field_for(header: Any) -> Optional[str]:
    """Which master field a header cell is, e.g. 'Supplier Product Description ' -> supplier_description."""
    w = _words(header)
    if not w:
        return None
    s, j = set(w), " ".join(w)
    sup = bool(s & {"supplier", "vendor", "principal"})
    if sup and (s & {"description", "desc"} or j in ("supplier product name", "supplier item name", "vendor product name")):
        return "supplier_description"
    if sup and "code" in s:
        return "supplier_code"
    if ("sap" in s and s & {"description", "desc", "name"}) or j in ("material description", "material desc"):
        return "sap_description"
    if ("sap" in s and s & {"code", "material", "no", "number", "item"}) or j in ("material", "material code", "material no"):
        return "sap_code"
    if "uom" not in s and (j in ("pcsperctn", "pcperctn", "pcspercarton", "pcs ctn", "pack qty", "case pack")
                           or ("per" in s and s & {"ctn", "carton", "cartons", "case", "cs"})):
        return "pcs_per_ctn"  # "PcsPerCtn", "Pcs per Ctn", "Units per carton", "Qty per case"
    if s & {"uom", "unit"} and s & {"invoice", "deli", "delivery", "dn"}:
        return "invoice_uom"
    if s & {"uom", "unit"} and "po" in s:
        return "po_uom"
    if "temperature" in s or "storage" in s or j.startswith("cold chain"):
        return "storage_temperature"
    if j in ("principal", "supplier", "supplier name", "vendor", "vendor name", "principal name"):
        return "supplier"
    if j in ("brand", "brand name"):
        return "brand"
    if j.startswith("additional remark"):
        return "additional_remark"
    if w[0] in ("remark", "remarks"):
        return "remarks"
    return None


def _cell(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)  # SAP codes stored as numbers: 131205440050.0 -> "131205440050"
    s = str(v).strip()
    return "" if s in ("-", "–", "—", "N/A", "n/a", "NA") else s


def _sheets(filename: str, data: bytes) -> List[List[Sequence[Any]]]:
    name = filename.lower()
    if name.endswith(".csv"):
        for enc in ("utf-8-sig", "cp1252", "latin-1"):
            try:
                return [list(csv.reader(io.StringIO(data.decode(enc))))]
            except UnicodeDecodeError:
                continue
    if not name.endswith((".xlsx", ".xlsm")):
        raise ValueError("Master data must be an Excel (.xlsx) or CSV file.")
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as e:
        raise ValueError("Could not open the master data file - is it a valid Excel workbook (and not password-protected)?") from e
    try:
        return [list(ws.iter_rows(values_only=True)) for ws in wb.worksheets]
    finally:
        wb.close()


def parse_master(filename: str, data: bytes) -> Tuple[List[Dict[str, str]], List[str]]:
    """Read the master data file: (rows, recognised column labels). The header row is found automatically."""
    for rows in _sheets(filename, data):
        cols: Dict[str, int] = {}
        for h_idx, row in enumerate(rows[:25]):
            cols = {}
            for c, v in enumerate(row):
                f = _field_for(v)
                if f and f not in cols:
                    cols[f] = c
            if all(f in cols for f in REQUIRED):
                break
        else:
            continue
        items = []
        for row in rows[h_idx + 1:]:
            item = {f: (_cell(row[c]) if c < len(row) else "") for f, c in cols.items()}
            if not (item.get("sap_description") or item.get("supplier_description")):
                continue
            items.append(item)
            if len(items) > MAX_ROWS:
                raise ValueError(f"Master data has more than {MAX_ROWS:,} rows.")
        if not items:
            raise ValueError("The master data file has the right columns but no product rows.")
        return items, [LABELS[f] for f in LABELS if f in cols]
    raise ValueError("Could not find the master data columns. The file needs a header row with "
                     "'SAP Description' and 'Supplier Product Description' (and ideally 'SAP Code').")


def upload_notes(rows: List[Dict[str, str]]) -> List[str]:
    """Things worth telling the uploader (not errors)."""
    notes = []
    no_code = sum(1 for r in rows if not r.get("sap_code"))
    if no_code:
        notes.append(f"{no_code} row(s) have no SAP Code - they are matched by SAP Description only.")
    dup = [c for c, n in Counter(_code(r.get("sap_code")) for r in rows if r.get("sap_code")).items() if n > 1]
    if dup:
        notes.append(f"{len(dup)} SAP Code(s) appear more than once - the first row is used.")
    if any("pcs_per_ctn" in r for r in rows):
        blank = sum(1 for r in rows if pack_of(r) is None)
        if blank:
            notes.append(f"{blank} row(s) have no PcsPerCtn - the packing size on the PO/invoice is used for them.")
    return notes


def pack_of(row: Optional[Dict[str, Any]]) -> Optional[float]:
    """PcsPerCtn of a master row as a number (None when blank or not a positive number)."""
    v = str((row or {}).get("pcs_per_ctn") or "").strip()
    nums = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", v)]
    if not nums:
        return None
    n = 1.0
    for x in nums:  # "60" -> 60, "1x60" -> 60
        n *= x
    if n <= 0:
        return None
    return int(n) if n.is_integer() else n


# ---------------------------------------------------------------- comparing names

_ZERO_WIDTH = dict.fromkeys(map(ord, "​‌‍⁠﻿"), None)


def norm(s: Optional[str]) -> str:
    """Lower-case words (Myanmar letters kept); punctuation and AI translations in [brackets] removed."""
    s = unicodedata.normalize("NFC", str(s or "")).translate(_ZERO_WIDTH).casefold()
    s = re.sub(r"\[[^\]]*\]", " ", s)
    s = "".join(ch if unicodedata.category(ch)[0] in "LMN" else " " for ch in s)
    s = re.sub(r"(?<=\d)(?=[^\W\d_])|(?<=[^\W\d_])(?=\d)", " ", s)  # "1kg" -> "1 kg"
    return " ".join(s.split())


def _code(s: Any) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(s or "").upper()).lstrip("0")


def similarity(a: Optional[str], b: Optional[str]) -> float:
    """0..1 how alike two product names are; sizes that clearly differ (35g vs 70g) score low."""
    na, nb = norm(a), norm(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    score = difflib.SequenceMatcher(None, na, nb).ratio()
    ta, tb = set(na.split()), set(nb.split())
    if ta <= tb or tb <= ta:  # one name fully contained in the other ("TARO" in "Taro ice cream")
        score = max(score, 0.9 if min(len(ta), len(tb)) >= 2 else 0.85)
    nums_a = {t for t in ta if t.isdigit()}
    nums_b = {t for t in tb if t.isdigit()}
    if nums_a and nums_b and nums_a.isdisjoint(nums_b):
        score = min(score, 0.75)
    return score


def _same_supplier(a: Optional[str], b: Optional[str]) -> bool:
    x = re.sub(r"[^A-Z0-9]", "", (a or "").upper())
    y = re.sub(r"[^A-Z0-9]", "", (b or "").upper())
    if len(x) < 3 or len(y) < 3:
        return False
    return x in y or y in x or difflib.SequenceMatcher(None, x, y).ratio() >= 0.6


def label(r: Dict[str, Any]) -> str:
    return " ".join(x for x in ("SAP", r.get("sap_code") or "", r.get("sap_description") or "") if x).strip()


# ---------------------------------------------------------------- lookups for one check

class Master:
    def __init__(self, rows: List[Dict[str, Any]]):
        self.rows = rows
        self.by_code: Dict[str, Dict[str, Any]] = {}
        self.by_sap_desc: Dict[str, Dict[str, Any]] = {}
        for r in rows:
            c = _code(r.get("sap_code"))
            if c:
                self.by_code.setdefault(c, r)
            d = norm(r.get("sap_description"))
            if d:
                self.by_sap_desc.setdefault(d, r)
        self._desc_keys = list(self.by_sap_desc)

    def find_sap(self, sap_code: Optional[str], description: Optional[str]) -> Optional[Dict[str, Any]]:
        """Master row for a PO line: by SAP code, else by (nearly) the same SAP description."""
        c = _code(sap_code)
        if c and c in self.by_code:
            return self.by_code[c]
        d = norm(description)
        if not d:
            return None
        if d in self.by_sap_desc:
            return self.by_sap_desc[d]
        close = difflib.get_close_matches(d, self._desc_keys, n=1, cutoff=0.92)
        return self.by_sap_desc[close[0]] if close else None


class MasterContext:
    """Master data narrowed to one PO: its items and every other item of the same supplier."""

    def __init__(self, master: Master, po: PurchaseOrder, supplier_names: Sequence[Optional[str]] = ()):
        self.master = master
        self.total = len(master.rows)
        self.po_rows: List[Optional[Dict[str, Any]]] = [master.find_sap(l.sap_code, l.description) for l in po.lines]
        self.po_descriptions = [l.description for l in po.lines]
        principals = {norm(r.get("supplier")) for r in self.po_rows if r and r.get("supplier")}
        if not principals:  # PO items not in master: find the supplier by name instead
            names = [n for n in (po.supplier_name, *supplier_names) if n]
            principals = {norm(r.get("supplier")) for r in master.rows if r.get("supplier") and any(
                _same_supplier(r.get("supplier"), n) or _same_supplier(r.get("brand"), n) for n in names)}
        self.pool = [r for r in master.rows if principals and norm(r.get("supplier")) in principals]
        ids = {id(r) for r in self.pool}
        self.pool += [r for r in self.po_rows if r is not None and id(r) not in ids]
        self.supplier_known = bool(self.pool)

    # -- the AI matcher gets the supplier's names as reference
    def hints(self, limit: int = 250) -> str:
        seen, rows = set(), []
        for r in [r for r in self.po_rows if r] + self.pool:
            if id(r) not in seen:
                seen.add(id(r))
                rows.append(r)
        out = []
        for r in rows[:limit]:
            s = f'- {label(r)}  <=  supplier name: "{r.get("supplier_description") or r.get("sap_description")}"'
            if r.get("supplier_code"):
                s += f" | supplier code {r['supplier_code']}"
            out.append(s)
        return "\n".join(out)

    def candidates(self, description: Optional[str], item_code: Optional[str] = None) -> Tuple[float, List[Dict[str, Any]]]:
        """Master rows of this supplier whose product name (or code) fits a document line."""
        code = _code(item_code)
        if len(code) >= 4:
            hit = [r for r in self.pool if code in (_code(r.get("supplier_code")), _code(r.get("sap_code")))]
            if hit:
                return 1.0, hit
        scored = []
        for r in self.pool:
            s = max(similarity(description, r.get("supplier_description")), similarity(description, r.get("sap_description")))
            if s >= CANDIDATE:
                scored.append((s, r))
        if not scored:
            return 0.0, []
        best = max(s for s, _ in scored)
        return best, [r for s, r in scored if s >= best - 0.02]

    def refine(self, matches: List[LineMatch], doc) -> List[LineMatch]:
        """Master data is the reference: a (practically) identical supplier name decides the PO line."""
        by_doc = {m.invoice_index: m for m in matches}
        out = []
        for i, line in enumerate(doc.lines):
            m = by_doc.get(i) or LineMatch(invoice_index=i, po_index=None, description_status="no_match",
                                           reason="Not matched")
            best, cands = self.candidates(line.description, getattr(line, "item_code", None))
            if best >= STRONG:
                ids = {id(r) for r in cands}
                hits = [j for j, r in enumerate(self.po_rows) if r is not None and id(r) in ids]
                if len(hits) == 1 and m.po_index != hits[0]:
                    r, old = self.po_rows[hits[0]], m.po_index
                    m = LineMatch(invoice_index=i, po_index=hits[0], description_status="same" if best == 1 else "similar",
                                  reason=f"Master data: this supplier product is {label(r)}"
                                         + (f" (AI had suggested PO line {old + 1})" if old is not None else ""))
            out.append(m)
        return out

    def row(self, po_index: Optional[int]) -> Optional[Dict[str, Any]]:
        if po_index is None or not 0 <= po_index < len(self.po_rows):
            return None
        return self.po_rows[po_index]

    def check_line(self, po_index: Optional[int], description: str, item_code: Optional[str] = None) -> Dict[str, Any]:
        """Is this supplier description the master data name of the matched PO item?"""
        row = self.row(po_index)
        best, cands = self.candidates(description, item_code)
        ids = {id(r) for r in cands}
        if row is not None and id(row) in ids:
            return {"status": "pass", "row": row,
                    "detail": f"Master data: '{description}' is the supplier name of {label(row)}"}
        if cands:
            names = ", ".join(label(r) for r in cands[:2])
            if po_index is None:
                return {"status": "info", "row": None,
                        "detail": f"Master data: this is {names} - not on this PO"}
            if row is None:
                return {"status": "warn", "row": None,
                        "detail": f"PO item is not in master data; master data says this supplier product is {names}"}
            return {"status": "fail" if best >= 0.9 else "warn", "row": row,
                    "detail": f"Master data says '{description}' is {names}, but it was matched to {label(row)}"}
        if po_index is None:
            return {"status": "pass", "row": None, "detail": ""}
        if row is not None:
            expected = row.get("supplier_description") or row.get("sap_description")
            return {"status": "warn", "row": row,
                    "detail": f"Description differs from master data: the supplier name of {label(row)} is '{expected}'"}
        if self.supplier_known:
            return {"status": "warn", "row": None,
                    "detail": "Item is not in master data - matched by AI only. Add it to the master data."}
        return {"status": "info", "row": None, "detail": "Supplier is not in master data - matched by AI only"}

    def po_description_issue(self, po_index: int) -> Optional[str]:
        """PO description vs the master SAP Description of the same SAP code."""
        row = self.row(po_index)
        desc = self.po_descriptions[po_index] if 0 <= po_index < len(self.po_descriptions) else None
        if row is None or not row.get("sap_description") or not desc:
            return None
        if similarity(desc, row["sap_description"]) >= CANDIDATE:
            return None
        return f"PO description '{desc}' differs from the master SAP Description '{row['sap_description']}'"

    def storage_temperature(self, po_indices: Sequence[int]) -> Tuple[Optional[str], List[str]]:
        temps = [r.get("storage_temperature") for r in (self.row(j) for j in po_indices) if r and r.get("storage_temperature")]
        if not temps:
            return None, []
        c = Counter(temps)
        return c.most_common(1)[0][0], sorted(c)

    def summary(self) -> Tuple[int, int]:
        """(PO items found in master data, PO items)."""
        return sum(1 for r in self.po_rows if r is not None), len(self.po_rows)


def load_context(po: PurchaseOrder, supplier_names: Sequence[Optional[str]] = ()) -> Optional[MasterContext]:
    rows = db.master_rows()
    return MasterContext(Master(rows), po, supplier_names) if rows else None
