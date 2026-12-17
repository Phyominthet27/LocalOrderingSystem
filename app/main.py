"""Local Order Document Verification - web server.

Run:  python -m uvicorn app.main:app --port 8000   (or double-click "Start Local Order System.bat")
"""
import asyncio
import datetime as dt
import hashlib
import html
import logging
import os
import re
from typing import List, Optional, Union

from urllib.parse import urlencode

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import config, db, delivery, mailer, master_data, price_history, sso

if os.environ.get("MOCK_AI") == "1":
    from . import mock_ai as ai
else:
    from . import ai
from .packing_list import build_packing_list
from .po_reader import spreadsheet_to_text
from .schemas import Invoice, PackingListRequest, PurchaseOrder, ValidateRequest
from .validation import group_invoices, rows_from_deli_notes, validate

log = logging.getLogger("local_order")
app = FastAPI(title="Local Order Document Verification")
STATIC = config.BASE_DIR / "app" / "static"
app.mount("/static", StaticFiles(directory=STATIC), name="static")


# ---------------------------------------------------------------- sign-in (company Access Portal, see sso.py)

@app.middleware("http")
async def require_sign_in(request: Request, call_next):
    """Every page and API call needs a sign-in through the Access Portal, except the sign-in pages themselves
    and the static files. Without PORTAL_URL (your own PC) there is no sign-in, but only this PC is answered."""
    path = request.url.path
    request.state.user = None
    if sso.is_open(path):
        return await call_next(request)
    if not sso.enabled():
        if sso.is_local(request):
            return await call_next(request)
        msg = ("This app only opens on the computer it runs on. To share it, the admin connects it to the "
               "Access Portal (PORTAL_URL in .env).")
        if path.startswith("/api/"):
            return JSONResponse({"detail": msg}, status_code=403)
        return sso.message_page("Not available from this computer", msg, status=403, retry=False)
    user = await sso.current_user(request)
    if user:
        request.state.user = user
        return await call_next(request)
    if path.startswith("/api/"):
        return JSONResponse({"detail": "Your sign-in has ended. Please sign in again.", "sign_in": True},
                            status_code=401)
    return RedirectResponse("/auth/login?" + urlencode({"next": path}), status_code=303)


# Permissions checked before each action. The names are a contract with the Access Portal: the UAM admin creates
# exactly these for Local Order Verification and gives them to roles (README: "Roles and permissions").
CHECKS_RUN = "checks.run"                # invoice + delivery checks, packing lists
HISTORY_VIEW = "history.view"            # History tab, saved checks, PO delivery progress
HISTORY_DELETE = "history.delete"        # delete a saved check
MASTER_VIEW = "masterdata.view"          # see the master data
MASTER_UPLOAD = "masterdata.upload"      # replace the master data for everyone
PERMISSIONS = [CHECKS_RUN, HISTORY_VIEW, HISTORY_DELETE, MASTER_VIEW, MASTER_UPLOAD]


def user_permissions(request: Request) -> List[str]:
    """What this user may do: from the Access Portal token, or everything on a PC without sign-in."""
    if not sso.enabled():
        return list(PERMISSIONS)
    return list((request.state.user or {}).get("permissions") or [])


def need(permission: str):
    """Route guard: 403 unless the signed-in user's portal roles grant this permission."""
    def check(request: Request):
        if permission not in user_permissions(request):
            raise HTTPException(403, f"You don't have permission for this ({permission}). Ask the Access Portal "
                                     "admin to give you a role that includes it.")
    return Depends(check)


@app.get("/healthz")
def healthz():
    """For the server check (curl): answers without signing in."""
    return {"ok": True}


@app.get("/auth/login")
def auth_login(request: Request, next: str = "/"):
    if not sso.enabled():
        return RedirectResponse("/", status_code=303)
    url, state = sso.start(request, next)
    response = RedirectResponse(url, status_code=302)
    response.set_cookie(sso.STATE_COOKIE, state, max_age=sso.PENDING_SECONDS, httponly=True, samesite="lax",
                        secure=sso.cookie_secure(request), path="/auth")
    return response


@app.get("/auth/callback")
async def auth_callback(request: Request, code: str = "", state: str = "", error: str = "",
                        error_description: str = ""):
    if not sso.enabled():
        return RedirectResponse("/", status_code=303)
    if error:
        if error == "access_denied":
            return sso.message_page("No access yet", "Your account has no role in Local Order Verification. Ask "
                                    "the Access Portal admin to give you one.", status=403)
        return sso.message_page("Sign-in didn't work", error_description or error)
    try:
        sid, next_path = await sso.finish(request, code, state)
    except sso.PortalDown as e:
        return sso.message_page("Can't reach the Access Portal", f"{e} Try again in a minute.", status=503)
    except sso.SignInError as e:
        return sso.message_page("Sign-in didn't work", str(e))
    response = RedirectResponse(next_path, status_code=303)
    response.set_cookie(sso.COOKIE, sid, max_age=int(config.SESSION_HOURS * 3600), httponly=True, samesite="lax",
                        secure=sso.cookie_secure(request), path="/")
    response.delete_cookie(sso.STATE_COOKIE, path="/auth")
    return response


@app.post("/auth/logout")
async def auth_logout(request: Request):
    """Sign out here and at the Access Portal (every company system), then back to this app's sign-in."""
    target = await sso.logout(request) if sso.enabled() else "/"
    response = RedirectResponse(target, status_code=303)
    response.delete_cookie(sso.COOKIE, path="/")
    return response


async def _read_upload(f: UploadFile) -> bytes:
    data = await f.read()
    if not data:
        raise HTTPException(400, f"{f.filename} is empty.")
    if len(data) > config.MAX_UPLOAD_MB * 1024 * 1024:
        raise HTTPException(400, f"{f.filename} is larger than {config.MAX_UPLOAD_MB} MB.")
    return data


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/api/status")
def status(request: Request):
    mock = os.environ.get("MOCK_AI") == "1"
    user = request.state.user
    return {"mock": mock, "api_key_set": mock or bool(os.environ.get("ANTHROPIC_API_KEY", "").startswith("sk-ant-")),
            "model": config.CLAUDE_MODEL, "unusual_price_pct": config.UNUSUAL_PRICE_PCT, "master": db.master_meta(),
            "sign_in": sso.enabled(), "can_set_key": not sso.enabled(), "permissions": user_permissions(request),
            "email": {"enabled": mailer.enabled(), "from": mailer.sender()},
            "user": {k: user.get(k) or ([] if k == "roles" else "")
                     for k in ("name", "username", "email", "employee_no", "roles")} if user else None}


class _KeyBody(BaseModel):
    api_key: str


@app.post("/api/settings/api-key")
def set_api_key(body: _KeyBody):
    """Save the Anthropic API key to .env - only on a PC without sign-in (it answers only that PC).

    On the server the admin puts the key in the server's .env; it can't be changed from a browser.
    """
    if sso.enabled():
        raise HTTPException(403, "On the server the API key is set by the admin in the server's .env file.")
    key = body.api_key.strip()
    if not re.fullmatch(r"sk-ant-[A-Za-z0-9_\-]{20,}", key):
        raise HTTPException(400, "That does not look like an Anthropic API key (it should start with sk-ant-).")
    config.save_env_value("ANTHROPIC_API_KEY", key)
    os.environ["ANTHROPIC_API_KEY"] = key
    if hasattr(ai, "reset_client"):
        ai.reset_client()
    return {"ok": True}


# ---------------------------------------------------------------- invoice check

async def _match_invoices(po: PurchaseOrder, invoices: List[Invoice]):
    """Match the lines of all invoices to the PO, using the shared master data when it exists."""
    master = master_data.load_context(po, [i.supplier_name for i in invoices])
    combined = Invoice(lines=[l for inv in invoices for l in inv.lines])
    # allow_repeat: the same PO item may be on several invoices (or batches) - quantities are added up
    matches = await ai.match_lines(po, combined, allow_repeat=True, hints=master.hints() if master else "")
    if master:
        matches = master.refine(matches, combined)
    return matches, master


@app.post("/api/check", dependencies=[need(CHECKS_RUN)])
async def check(po_file: UploadFile = File(...), invoice_files: Optional[List[UploadFile]] = File(None),
                invoice_file: Optional[UploadFile] = File(None)):
    """Read the PO + one or more invoice files with Claude, validate, compare prices, save to history."""
    uploads = [f for f in (invoice_files or []) + ([invoice_file] if invoice_file else []) if f and f.filename]
    if not uploads:
        raise HTTPException(400, "Upload at least one supplier invoice.")
    if len(uploads) > config.MAX_INVOICE_FILES:
        raise HTTPException(400, f"Upload at most {config.MAX_INVOICE_FILES} invoice files at a time.")
    po_bytes = await _read_upload(po_file)
    files, notices, seen = [], [], {}
    for f in uploads:
        data = await _read_upload(f)
        digest = hashlib.sha1(data).hexdigest()
        if digest in seen:  # the very same file twice: read it once
            notices.append({"check": "Duplicate file", "status": "warn",
                            "detail": f"{f.filename} is the same file as {seen[digest]} - read once"})
            continue
        seen[digest] = f.filename
        files.append((f.filename, data))
    try:
        po_text = spreadsheet_to_text(po_file.filename or "", po_bytes)
        po, *read = await asyncio.gather(ai.extract_po(po_text), *[ai.extract_invoice(n, b) for n, b in files])
        if not po.lines:
            raise HTTPException(422, "No product lines were found in the PO file.")
        invoices, grouped = group_invoices([(n, inv) for (n, _), inv in zip(files, read)])
        if not any(inv.lines for inv in invoices):
            raise HTTPException(422, "No product lines were found on the invoice(s).")
        matches, master = await _match_invoices(po, invoices)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except ai.AIError as e:
        raise HTTPException(502, str(e))

    report = validate(po, invoices, matches, master, notices + grouped)
    price_records = price_history.compare_and_flag(po, invoices, report)
    inv_nos = [i.invoice_no for i in invoices if i.invoice_no]
    summary = {"lines": len(report["lines"]), **report["counts"], "unusual": report["unusual_prices"],
               "invoice_no": ", ".join(inv_nos), "invoices": len(invoices)}
    check_id = db.save_check("invoice", po.model_dump(), [i.model_dump() for i in invoices], report,
                             [po_file.filename] + [f.filename for f in uploads], ", ".join(inv_nos), summary)
    db.add_price_records(check_id, price_records)
    return {"check_id": check_id, "created_at": dt.datetime.now().isoformat(timespec="seconds"),
            "po": po.model_dump(), "invoice": invoices[0].model_dump(),
            "invoices": [i.model_dump() for i in invoices], "report": report}


@app.post("/api/validate", dependencies=[need(CHECKS_RUN)])
async def revalidate(req: ValidateRequest):
    """Re-run matching and checks after the reviewer corrects extracted values (not saved)."""
    invoices = req.invoices or ([req.invoice] if req.invoice else [])
    if not invoices:
        raise HTTPException(400, "No invoice given.")
    try:
        matches, master = await _match_invoices(req.po, invoices)
    except ai.AIError as e:
        raise HTTPException(502, str(e))
    return {"po": req.po.model_dump(), "invoices": [i.model_dump() for i in invoices],
            "report": validate(req.po, invoices, matches, master)}


def _packing_list_name(req: PackingListRequest) -> str:
    po = re.sub(r"[^A-Za-z0-9_-]", "", req.header.po_no or req.header.sap_po_no or "PO") or "PO"
    return f"Packing List_{po}_{dt.date.today():%Y%m%d}.xlsx"


@app.post("/api/packing-list", dependencies=[need(CHECKS_RUN)])
def packing_list(req: PackingListRequest):
    if not req.lines:
        raise HTTPException(400, "Packing list has no lines.")
    content = build_packing_list(req)
    if req.check_id:
        db.save_packing_list(req.check_id, req.model_dump(exclude={"check_id"}))
    name = _packing_list_name(req)
    return Response(
        content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


@app.post("/api/packing-list/deli-notes", dependencies=[need(CHECKS_RUN)])
async def packing_list_deli_notes(do_files: List[UploadFile] = File(...), po_json: str = Form(...)):
    """Read deli notes (PDF, photo or Excel/CSV) for the packing list: MFG/EXP dates per item, one row per batch."""
    try:
        po = PurchaseOrder.model_validate_json(po_json)
    except ValueError:
        raise HTTPException(400, "The purchase order of this check could not be read - run the check again.")
    if not po.lines:
        raise HTTPException(400, "This check has no PO lines.")
    if len(do_files) > config.MAX_DELIVERY_FILES:
        raise HTTPException(400, f"Upload at most {config.MAX_DELIVERY_FILES} deli notes at a time.")
    files, seen = [], set()
    for i, f in enumerate(do_files):
        data = await _read_upload(f)
        digest = hashlib.sha1(data).hexdigest()
        if digest not in seen:                           # the very same file twice: read it once
            seen.add(digest)
            files.append((f.filename or f"Deli note {i + 1}.pdf", data))
    try:
        dos = list(await asyncio.gather(*[ai.extract_delivery_order(n, b) for n, b in files]))
        master = master_data.load_context(po, [d.supplier_name for d in dos])
        hints = master.hints() if master else ""
        matches = list(await asyncio.gather(*[ai.match_lines(po, d, allow_repeat=True, hints=hints) for d in dos]))
        if master:
            matches = [master.refine(m, d) for m, d in zip(matches, dos)]
    except ValueError as e:
        raise HTTPException(400, str(e))
    except ai.AIError as e:
        raise HTTPException(502, str(e))
    return rows_from_deli_notes(po, dos, matches, master)


class _EmailRequest(BaseModel):
    to: Union[str, List[str]] = ""
    cc: Union[str, List[str]] = ""
    subject: str = ""
    message: str = ""
    packing_list: PackingListRequest


def _email_bodies(req: PackingListRequest, message: str, sender_name: str) -> tuple:
    """Plain text and HTML body: the user's message, then the packing list's key facts."""
    h = req.header
    facts = [("PO No.", h.po_no), ("SAP PO No.", h.sap_po_no), ("Supplier", h.supplier_name),
             ("Deli date", h.deli_date), ("Remark", h.remark), ("Storage temperature", h.storage_temperature),
             ("Items", str(len(req.lines))),
             ("Total cartons", f"{sum(l.qty_ctn or 0 for l in req.lines):,.0f}")]
    facts = [(k, v) for k, v in facts if v]
    signature = f"Sent by {sender_name} from Local Order Verification" if sender_name else \
        "Sent from Local Order Verification"
    text = (message.strip() + "\n\n" if message.strip() else "") + \
        "\n".join(f"{k}: {v}" for k, v in facts) + f"\n\nThe packing list is attached (Excel).\n\n{signature}\n"
    e = html.escape
    rows = "".join(f'<tr><td style="padding:3px 14px 3px 0;color:#667">{e(k)}</td><td style="padding:3px 0">'
                   f'<b>{e(str(v))}</b></td></tr>' for k, v in facts)
    msg_html = "".join(f"<p style='margin:0 0 10px'>{e(p)}</p>" for p in message.strip().split("\n\n") if p.strip())
    msg_html = msg_html.replace("\n", "<br>")
    body = (f'<div style="font:14px/1.5 Segoe UI,Arial,sans-serif;color:#1a1f36">{msg_html}'
            f'<table style="border-collapse:collapse;margin:14px 0;font-size:13px">{rows}</table>'
            f'<p style="margin:0 0 14px">The packing list is attached (Excel).</p>'
            f'<p style="margin:0;color:#889;font-size:12px">{e(signature)}</p></div>')
    return text, body


@app.post("/api/packing-list/email", dependencies=[need(CHECKS_RUN)])
async def packing_list_email(body: _EmailRequest, request: Request):
    """Email the packing list Excel (made from the table on screen - no need to download it first)."""
    if not mailer.enabled():
        raise HTTPException(503, "Email is not set up on this server yet. Ask the admin to add the mail settings "
                                 "(SMTP_HOST, SMTP_USER, SMTP_PASSWORD, SMTP_FROM) to the server's .env.")
    try:
        to, cc = mailer.parse_addresses(body.to), mailer.parse_addresses(body.cc)
    except ValueError as e:
        raise HTTPException(400, str(e))
    cc = [a for a in cc if a.lower() not in {t.lower() for t in to}]
    if not to:
        raise HTTPException(400, "Enter at least one email address to send to.")
    if len(to) + len(cc) > config.MAIL_MAX_RECIPIENTS:
        raise HTTPException(400, f"Send to at most {config.MAIL_MAX_RECIPIENTS} addresses (To and CC together).")
    req = body.packing_list
    if not req.lines:
        raise HTTPException(400, "Packing list has no lines.")
    content = build_packing_list(req)
    if req.check_id:
        db.save_packing_list(req.check_id, req.model_dump(exclude={"check_id"}))
    name = _packing_list_name(req)
    user = request.state.user or {}
    po = req.header.po_no or req.header.sap_po_no or ""
    subject = body.subject.strip() or " - ".join(x for x in ("Packing List", f"PO {po}" if po else "",
                                                             req.header.supplier_name) if x)
    text, html_body = _email_bodies(req, body.message, user.get("name", ""))
    msg = mailer.build_message(to, cc, subject[:250], text, html_body, name, content,
                               reply_to=user.get("email") or None)
    try:
        await asyncio.to_thread(mailer.send, msg, to + cc)
    except mailer.MailError as e:
        raise HTTPException(502, str(e))
    log.info("Packing list %s emailed by %s to %d recipient(s)", name, user.get("username") or "this PC", len(to + cc))
    return {"ok": True, "to": to, "cc": cc, "file": name}


# ---------------------------------------------------------------- delivery check

def _saved_po(check_id: int) -> PurchaseOrder:
    saved = db.get_check(check_id)
    if not saved or not saved.get("po"):
        raise HTTPException(404, "The selected PO was not found in history.")
    return PurchaseOrder.model_validate(saved["po"])


@app.post("/api/delivery-check", dependencies=[need(CHECKS_RUN)])
async def delivery_check(
    do_files: List[UploadFile] = File(...),
    invoice_files: Optional[List[UploadFile]] = File(None),
    po_file: Optional[UploadFile] = File(None),
    po_check_id: Optional[int] = Form(None),
    include_history: bool = Form(True),
):
    """Step 1: supplier invoice(s) vs deli note(s). Step 2: delivered quantities deducted from the PO balance.

    Saved to history, so the next delivery for the same PO continues from the remaining balance.
    """
    if not do_files:
        raise HTTPException(400, "Upload at least one deli note.")
    if len(do_files) > config.MAX_DELIVERY_FILES:
        raise HTTPException(400, f"Upload at most {config.MAX_DELIVERY_FILES} deli notes at a time.")
    inv_uploads = [f for f in (invoice_files or []) if f and f.filename]
    if len(inv_uploads) > config.MAX_INVOICE_FILES:
        raise HTTPException(400, f"Upload at most {config.MAX_INVOICE_FILES} invoice files at a time.")
    do_data = [(f.filename or f"DO{i + 1}.pdf", await _read_upload(f)) for i, f in enumerate(do_files)]
    inv_data, notices, seen = [], [], {}
    for f in inv_uploads:
        data = await _read_upload(f)
        digest = hashlib.sha1(data).hexdigest()
        if digest in seen:
            notices.append({"check": "Duplicate file", "status": "warn",
                            "detail": f"{f.filename} is the same file as {seen[digest]} - read once"})
            continue
        seen[digest] = f.filename
        inv_data.append((f.filename, data))

    try:
        if po_check_id:
            po_task = asyncio.sleep(0, result=_saved_po(po_check_id))
            po_name = f"PO from history #{po_check_id}"
        elif po_file is not None and po_file.filename:
            po_text = spreadsheet_to_text(po_file.filename, await _read_upload(po_file))
            po_task = ai.extract_po(po_text)
            po_name = po_file.filename
        else:
            raise HTTPException(400, "Upload the PO Excel file or choose a PO from history.")

        results = await asyncio.gather(po_task, *[ai.extract_delivery_order(n, b) for n, b in do_data],
                                       *[ai.extract_invoice(n, b) for n, b in inv_data])
        po = results[0]
        dos = list(results[1:1 + len(do_data)])
        if not po.lines:
            raise HTTPException(422, "No product lines were found in the PO.")
        invoices, grouped = group_invoices([(n, inv) for (n, _), inv in zip(inv_data, results[1 + len(do_data):])])
        master = master_data.load_context(po, [d.supplier_name for d in dos] + [i.supplier_name for i in invoices])
        hints = master.hints() if master else ""
        combined = Invoice(lines=[l for inv in invoices for l in inv.lines])
        found = await asyncio.gather(*[ai.match_lines(po, d, allow_repeat=True, hints=hints) for d in dos],
                                     ai.match_lines(po, combined, allow_repeat=True, hints=hints))
        matches, inv_matches = list(found[:-1]), found[-1]
        if master:
            matches = [master.refine(m, d) for m, d in zip(matches, dos)]
            inv_matches = master.refine(inv_matches, combined)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except ai.AIError as e:
        raise HTTPException(502, str(e))

    previous = db.previous_deliveries(db.po_key(po.po_no, po.sap_po_no)) if include_history else []
    packs = [master_data.pack_of(master.row(j)) for j in range(len(po.lines))] if master else None
    # master data "UOM in Deli Note/Invoice": the unit a document uses when it prints none
    doc_units = [(master.row(j) or {}).get("invoice_uom") for j in range(len(po.lines))] if master else None
    report = delivery.build_report(po, dos, matches, previous, packs, invoices=invoices, inv_matches=inv_matches,
                                   notices=notices + grouped, doc_units=doc_units)
    save_rows = report.pop("_save_rows")
    summary = {"progress": report["progress"], "items": len(report["items"]), **report["states"],
               "dos": [d["do_no"] for d in report["dos"] if not d["skipped"]],
               "invoices": [i["invoice_no"] for i in report["invoices"]],
               "differ": report["reconcile_summary"]["differ"],
               "previous_dos": len(report["previous_dos"])}
    doc_no = ", ".join(summary["dos"])
    check_id = db.save_check("delivery", po.model_dump(), [d.model_dump() for d in dos], report,
                             [po_name] + [n for n, _ in inv_data] + [n for n, _ in do_data], doc_no, summary)
    db.add_deliveries(check_id, save_rows)
    return {"check_id": check_id, "created_at": dt.datetime.now().isoformat(timespec="seconds"),
            "po": po.model_dump(), "dos": [d.model_dump() for d in dos],
            "invoices": [i.model_dump() for i in invoices], "report": report}


@app.get("/api/po-status/{check_id}", dependencies=[need(CHECKS_RUN)])
def po_status(check_id: int):
    """How much of a saved PO has been delivered so far (shown before the next delivery is checked)."""
    po = _saved_po(check_id)
    master = master_data.load_context(po)
    packs = [master_data.pack_of(master.row(j)) for j in range(len(po.lines))] if master else None
    rep = delivery.build_report(po, [], [], db.previous_deliveries(db.po_key(po.po_no, po.sap_po_no)), packs)
    return {"po_no": po.po_no or po.sap_po_no, "supplier": po.supplier_name, "progress": rep["progress"],
            "states": rep["states"], "deliveries": len(rep["previous_dos"]), "totals": rep["totals"],
            "items": [{k: it[k] for k in ("description", "unit", "ordered", "delivered", "remaining", "progress", "state")}
                      for it in rep["items"]]}


# ---------------------------------------------------------------- history

@app.get("/api/history", dependencies=[need(HISTORY_VIEW)])
def history(q: str = "", kind: str = ""):
    return db.list_checks(q, kind)


@app.get("/api/history/{check_id}", dependencies=[need(HISTORY_VIEW)])
def history_item(check_id: int):
    item = db.get_check(check_id)
    if not item:
        raise HTTPException(404, "History record not found.")
    return item


@app.delete("/api/history/{check_id}", dependencies=[need(HISTORY_DELETE)])
def history_delete(check_id: int):
    if not db.delete_check(check_id):
        raise HTTPException(404, "History record not found.")
    return {"ok": True}


@app.get("/api/pos", dependencies=[need(CHECKS_RUN)])
def pos():
    """POs already read in earlier checks - pick one for the delivery check without re-uploading."""
    return db.known_pos()


# ---------------------------------------------------------------- product master data (shared)

@app.get("/api/master", dependencies=[need(MASTER_VIEW)])
def master_get():
    return {"meta": db.master_meta(), "items": db.master_rows()}


@app.post("/api/master", dependencies=[need(MASTER_UPLOAD)])
async def master_upload(file: UploadFile = File(...)):
    """Replace the shared master data with an uploaded Excel/CSV. Every user of this server then uses it."""
    data = await _read_upload(file)
    try:
        rows, columns = master_data.parse_master(file.filename or "", data)
    except ValueError as e:
        raise HTTPException(400, str(e))
    meta = db.replace_master(rows, file.filename or "master data", columns)
    return {"meta": meta, "notes": master_data.upload_notes(rows)}
