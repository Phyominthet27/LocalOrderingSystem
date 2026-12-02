"""Check history stored in a local SQLite file (data/history.db).

Tables
- checks         one row per invoice check or delivery check (full JSON snapshot for review)
- price_records  one row per checked item price (used for "last price vs current price")
- deliveries     one row per delivered item per delivery order (used for cumulative delivery progress)
- master_items   product master data (SAP item <-> supplier product name), one shared copy for all users
- master_meta    which file the master data came from and when it was uploaded
- sessions       who is signed in through the Access Portal (only when PORTAL_URL is set; see sso.py)
"""
import datetime as dt
import json
import re
import sqlite3
import time
from contextlib import contextmanager
from typing import Any, Dict, Iterable, List, Optional, Tuple

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS checks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    created_at TEXT NOT NULL,
    po_key TEXT,
    po_no TEXT,
    sap_po_no TEXT,
    supplier TEXT,
    doc_no TEXT,
    overall TEXT,
    summary TEXT,
    files TEXT,
    po_json TEXT,
    docs_json TEXT,
    report_json TEXT,
    packing_list_json TEXT,
    packing_list_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_checks_po ON checks(po_key);
CREATE TABLE IF NOT EXISTS price_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    check_id INTEGER NOT NULL REFERENCES checks(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    item_key TEXT NOT NULL,
    sap_code TEXT,
    description TEXT,
    unit TEXT,
    price REAL NOT NULL,
    invoice_no TEXT,
    po_no TEXT,
    supplier TEXT
);
CREATE INDEX IF NOT EXISTS ix_price_item ON price_records(item_key);
CREATE TABLE IF NOT EXISTS deliveries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    check_id INTEGER NOT NULL REFERENCES checks(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    po_key TEXT NOT NULL,
    do_no TEXT,
    do_date TEXT,
    item_key TEXT NOT NULL,
    sap_code TEXT,
    description TEXT,
    qty REAL,
    unit TEXT
);
CREATE INDEX IF NOT EXISTS ix_deliv_po ON deliveries(po_key);
CREATE TABLE IF NOT EXISTS master_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    supplier TEXT,
    brand TEXT,
    sap_code TEXT,
    sap_description TEXT,
    supplier_code TEXT,
    supplier_description TEXT,
    pcs_per_ctn TEXT,
    storage_temperature TEXT,
    po_uom TEXT,
    invoice_uom TEXT,
    remarks TEXT,
    additional_remark TEXT
);
CREATE TABLE IF NOT EXISTS master_meta (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    filename TEXT,
    uploaded_at TEXT,
    row_count INTEGER,
    columns TEXT
);
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    user_json TEXT NOT NULL,
    refresh_token TEXT,
    access_expires REAL NOT NULL,
    expires REAL NOT NULL,
    created_at TEXT NOT NULL
);
"""

MASTER_FIELDS = ["supplier", "brand", "sap_code", "sap_description", "supplier_code", "supplier_description",
                 "pcs_per_ctn", "storage_temperature", "po_uom", "invoice_uom", "remarks", "additional_remark"]


def po_key(po_no: Optional[str], sap_po_no: Optional[str] = None) -> str:
    return re.sub(r"[^A-Z0-9]", "", (po_no or sap_po_no or "").upper())


@contextmanager
def _conn():
    config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(config.DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    try:
        yield con
        con.commit()
    finally:
        con.close()


def init() -> None:
    with _conn() as con:
        con.executescript(SCHEMA)
        # columns added after the first release
        have = {r["name"] for r in con.execute("PRAGMA table_info(master_items)").fetchall()}
        for col in MASTER_FIELDS:
            if col not in have:
                con.execute(f"ALTER TABLE master_items ADD COLUMN {col} TEXT")


def _now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def save_check(kind: str, po: Dict[str, Any], docs: List[Dict[str, Any]], report: Dict[str, Any],
               files: List[str], doc_no: str, summary: Dict[str, Any]) -> int:
    with _conn() as con:
        cur = con.execute(
            """INSERT INTO checks (kind, created_at, po_key, po_no, sap_po_no, supplier, doc_no, overall,
                                   summary, files, po_json, docs_json, report_json)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (kind, _now(), po_key(po.get("po_no"), po.get("sap_po_no")), po.get("po_no"), po.get("sap_po_no"),
             po.get("supplier_name") or (docs[0].get("supplier_name") if docs else None), doc_no,
             report.get("overall"), json.dumps(summary), json.dumps(files), json.dumps(po), json.dumps(docs),
             json.dumps(report)),
        )
        return cur.lastrowid


def list_checks(q: str = "", kind: str = "", limit: int = 300) -> List[Dict[str, Any]]:
    sql = """SELECT id, kind, created_at, po_no, sap_po_no, supplier, doc_no, overall, summary, files,
                    packing_list_at FROM checks WHERE 1=1"""
    args: List[Any] = []
    if kind in ("invoice", "delivery"):
        sql += " AND kind = ?"
        args.append(kind)
    if q:
        like = f"%{q.strip()}%"
        sql += " AND (po_no LIKE ? OR sap_po_no LIKE ? OR supplier LIKE ? OR doc_no LIKE ? OR files LIKE ?)"
        args += [like] * 5
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(limit)
    with _conn() as con:
        rows = con.execute(sql, args).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["summary"] = json.loads(d["summary"] or "{}")
        d["files"] = json.loads(d["files"] or "[]")
        out.append(d)
    return out


def get_check(check_id: int) -> Optional[Dict[str, Any]]:
    with _conn() as con:
        r = con.execute("SELECT * FROM checks WHERE id = ?", (check_id,)).fetchone()
    if not r:
        return None
    d = dict(r)
    for k in ("summary", "files", "po_json", "docs_json", "report_json", "packing_list_json"):
        d[k] = json.loads(d[k]) if d[k] else None
    return {
        "id": d["id"], "kind": d["kind"], "created_at": d["created_at"], "files": d["files"],
        "summary": d["summary"], "po": d["po_json"], "docs": d["docs_json"] or [], "report": d["report_json"],
        "packing_list": d["packing_list_json"], "packing_list_at": d["packing_list_at"],
    }


def delete_check(check_id: int) -> bool:
    with _conn() as con:
        return con.execute("DELETE FROM checks WHERE id = ?", (check_id,)).rowcount > 0


def save_packing_list(check_id: int, data: Dict[str, Any]) -> None:
    with _conn() as con:
        con.execute("UPDATE checks SET packing_list_json = ?, packing_list_at = ? WHERE id = ?",
                    (json.dumps(data), _now(), check_id))


def known_pos() -> List[Dict[str, Any]]:
    """Latest check per PO number (used to pick a PO for the delivery check without re-uploading)."""
    with _conn() as con:
        rows = con.execute(
            """SELECT id, kind, created_at, po_no, sap_po_no, supplier FROM checks
               WHERE id IN (SELECT MAX(id) FROM checks WHERE po_json IS NOT NULL AND po_key != '' GROUP BY po_key)
               ORDER BY id DESC""").fetchall()
    return [dict(r) for r in rows]


# ---------- prices ----------

def add_price_records(check_id: int, records: Iterable[Dict[str, Any]]) -> None:
    now = _now()
    with _conn() as con:
        con.executemany(
            """INSERT INTO price_records (check_id, created_at, item_key, sap_code, description, unit, price,
                                          invoice_no, po_no, supplier) VALUES (?,?,?,?,?,?,?,?,?,?)""",
            [(check_id, now, r["item_key"], r.get("sap_code"), r.get("description"), r.get("unit"), r["price"],
              r.get("invoice_no"), r.get("po_no"), r.get("supplier")) for r in records])


def last_price(item_key: str, unit: Optional[str], exclude_invoice_no: Optional[str]) -> Tuple[Optional[Dict[str, Any]], bool]:
    """Most recent earlier price of this item: (record, same_unit). Re-checks of the same invoice are skipped."""
    with _conn() as con:
        rows = con.execute(
            """SELECT * FROM price_records WHERE item_key = ? ORDER BY id DESC LIMIT 50""", (item_key,)).fetchall()
    ex = re.sub(r"[^A-Z0-9]", "", (exclude_invoice_no or "").upper())
    rows = [dict(r) for r in rows
            if not ex or re.sub(r"[^A-Z0-9]", "", (r["invoice_no"] or "").upper()) != ex]
    for r in rows:
        if r["unit"] == unit:
            return r, True
    return (rows[0], False) if rows else (None, False)


# ---------- deliveries ----------

def add_deliveries(check_id: int, rows: Iterable[Dict[str, Any]]) -> None:
    now = _now()
    with _conn() as con:
        con.executemany(
            """INSERT INTO deliveries (check_id, created_at, po_key, do_no, do_date, item_key, sap_code,
                                       description, qty, unit) VALUES (?,?,?,?,?,?,?,?,?,?)""",
            [(check_id, now, r["po_key"], r["do_no"], r.get("do_date"), r["item_key"], r.get("sap_code"),
              r.get("description"), r["qty"], r.get("unit")) for r in rows])


def _norm_do(do_no: Optional[str]) -> str:
    return re.sub(r"[^A-Z0-9]", "", (do_no or "").upper())


def previous_deliveries(pkey: str) -> List[Dict[str, Any]]:
    """Delivered rows saved for this PO; when a DO was recorded more than once, only its latest check counts."""
    if not pkey:
        return []
    with _conn() as con:
        rows = [dict(r) for r in con.execute(
            """SELECT d.*, c.created_at AS check_created_at FROM deliveries d JOIN checks c ON c.id = d.check_id
               WHERE d.po_key = ? ORDER BY d.check_id DESC""", (pkey,)).fetchall()]
    latest_check: Dict[str, int] = {}
    for r in rows:
        latest_check.setdefault(_norm_do(r["do_no"]), r["check_id"])
    return [r for r in rows if latest_check[_norm_do(r["do_no"])] == r["check_id"]]


# ---------- product master data (one shared copy for every user of this server) ----------

def replace_master(rows: List[Dict[str, Any]], filename: str, columns: List[str]) -> Dict[str, Any]:
    """Replace the whole master data with a newly uploaded file (one transaction)."""
    cols = ", ".join(MASTER_FIELDS)
    marks = ", ".join("?" for _ in MASTER_FIELDS)
    with _conn() as con:
        con.execute("DELETE FROM master_items")
        con.executemany(f"INSERT INTO master_items ({cols}) VALUES ({marks})",
                        [tuple(r.get(f) or "" for f in MASTER_FIELDS) for r in rows])
        con.execute("INSERT OR REPLACE INTO master_meta (id, filename, uploaded_at, row_count, columns) VALUES (1,?,?,?,?)",
                    (filename, _now(), len(rows), json.dumps(columns)))
    return master_meta()


def master_rows() -> List[Dict[str, Any]]:
    with _conn() as con:
        return [dict(r) for r in con.execute(
            f"SELECT id, {', '.join(MASTER_FIELDS)} FROM master_items ORDER BY id").fetchall()]


def master_meta() -> Optional[Dict[str, Any]]:
    with _conn() as con:
        r = con.execute("SELECT filename, uploaded_at, row_count, columns FROM master_meta WHERE id = 1").fetchone()
        if not r or not r["row_count"]:
            return None
        stats = con.execute(
            """SELECT COUNT(DISTINCT NULLIF(supplier, '')) AS suppliers, COUNT(DISTINCT NULLIF(brand, '')) AS brands
               FROM master_items""").fetchone()
    d = dict(r)
    d["columns"] = json.loads(d["columns"] or "[]")
    d.update(dict(stats))
    return d


# ---------------------------------------------------------------- sign-in sessions (Access Portal)
# id = sha256 of the browser's cookie value, so a copy of this file can't be used to sign in.

def session_create(sid_hash: str, user: Dict[str, Any], refresh_token: Optional[str],
                   access_expires: float, expires: float) -> None:
    with _conn() as con:
        con.execute("DELETE FROM sessions WHERE expires < ?", (time.time(),))
        con.execute("""INSERT INTO sessions (id, user_json, refresh_token, access_expires, expires, created_at)
                       VALUES (?,?,?,?,?,?)""",
                    (sid_hash, json.dumps(user), refresh_token, access_expires, expires, _now()))


def session_get(sid_hash: str) -> Optional[Dict[str, Any]]:
    with _conn() as con:
        r = con.execute("SELECT * FROM sessions WHERE id = ? AND expires > ?", (sid_hash, time.time())).fetchone()
    if not r:
        return None
    return {"user": json.loads(r["user_json"]), "refresh_token": r["refresh_token"],
            "access_expires": r["access_expires"], "expires": r["expires"]}


def session_update(sid_hash: str, user: Dict[str, Any], refresh_token: Optional[str],
                   access_expires: float, expires: float) -> None:
    with _conn() as con:
        con.execute("UPDATE sessions SET user_json = ?, refresh_token = ?, access_expires = ?, expires = ? WHERE id = ?",
                    (json.dumps(user), refresh_token, access_expires, expires, sid_hash))


def session_delete(sid_hash: str) -> None:
    with _conn() as con:
        con.execute("DELETE FROM sessions WHERE id = ?", (sid_hash,))


init()
