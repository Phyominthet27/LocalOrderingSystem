"""LOCAL TEST SIGN-IN - stands in for the company Access Portal (UAM) on http://localhost:5190. Test PCs only.

The app signs in exactly as with the real portal (OpenID Connect, code + PKCE). This page lets you pick a test
user instead of typing a password, and signs the tokens with a key made on this PC (data/test-portal/), which
the app downloads from /oauth/public-key.pem like from the real portal. Nothing here works with the real portal.

    .venv\\Scripts\\python -m uvicorn tools.test_portal:app --port 5190

Then start the app with  PORTAL_URL=http://localhost:5190  and  APP_URL=http://localhost:8000  (e.g. in .env).
TEST_PORTAL_TTL=120 makes access tokens last 2 minutes, to try the refresh.
"""
import base64
import hashlib
import html
import os
import secrets
import time
from pathlib import Path
from urllib.parse import urlencode

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse

ISSUER = os.environ.get("TEST_PORTAL_ISSUER", "http://localhost:5190")
CLIENT_ID = os.environ.get("TEST_PORTAL_CLIENT_ID", "local-order")
TTL = int(os.environ.get("TEST_PORTAL_TTL", "900"))   # 15 minutes, like the real portal
KEYS = Path(__file__).resolve().parent.parent / "data" / "test-portal"

ALL = ["checks.run", "history.view", "history.delete", "masterdata.view", "masterdata.upload"]
USERS = {   # role "user" = everything, as set up in the real portal
    "team": dict(name="Test Order Team", email="orders@test.local", roles=["user"], permissions=ALL),
    "staff": dict(name="Test Staff (no email)", email=None, employee_no="00070001", roles=["user"], permissions=ALL),
    "viewer": dict(name="Test Viewer (history only)", email="viewer@test.local", roles=["viewer"],
                   permissions=["history.view", "masterdata.view"]),
    "none": dict(name="Test No Access", email="nobody@test.local", roles=[], permissions=[]),
}


def _keys():
    KEYS.mkdir(parents=True, exist_ok=True)
    priv = KEYS / "private.pem"
    if not priv.exists():
        k = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        priv.write_bytes(k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                         serialization.NoEncryption()))
        (KEYS / "public.pem").write_bytes(k.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
    return priv.read_text(), (KEYS / "public.pem").read_text()


PRIVATE, PUBLIC = _keys()
codes, refresh = {}, {}   # in memory: a restart of this test portal signs everyone out

app = FastAPI(title="Local Order - local test sign-in")


@app.get("/.well-known/openid-configuration")
def discovery():
    return {"issuer": ISSUER, "authorization_endpoint": f"{ISSUER}/oauth/authorize",
            "token_endpoint": f"{ISSUER}/oauth/token", "end_session_endpoint": f"{ISSUER}/oauth/logout",
            "revocation_endpoint": f"{ISSUER}/oauth/revoke", "response_types_supported": ["code"],
            "code_challenge_methods_supported": ["S256"], "id_token_signing_alg_values_supported": ["RS256"]}


@app.get("/oauth/public-key.pem", response_class=PlainTextResponse)
def public_key():
    return PUBLIC


PAGE = """<!doctype html><meta charset="utf-8"><title>Test sign-in</title>
<style>body{{font:15px system-ui;background:#f4f5fb;margin:0;display:grid;place-items:center;min-height:100vh}}
.box{{background:#fff;border:1px solid #dde;border-radius:14px;padding:26px 30px;width:min(440px,92vw)}}
h1{{font-size:20px;margin:0 0 4px}} p{{color:#667;margin:0 0 18px;font-size:13px}}
button{{display:block;width:100%;text-align:left;padding:12px 14px;margin:8px 0;border:1px solid #ccd;border-radius:10px;
background:#fafbff;cursor:pointer;font:inherit}} button:hover{{border-color:#4f46e5;background:#eef}}
small{{color:#778}} .warn{{background:#fff4e5;border-radius:8px;padding:8px 10px;color:#8a5300;font-size:12px}}</style>
<div class="box"><h1>Access Portal – test sign-in</h1><p>Local test only (stands in for the company Access Portal).
Pick who you are:</p><form method="post" action="/oauth/authorize">{hidden}{buttons}</form>
<div class="warn">Test PC only – not the company portal.</div></div>"""


@app.get("/oauth/authorize", response_class=HTMLResponse)
def authorize_page(request: Request):
    q = request.query_params
    if q.get("client_id") != CLIENT_ID or not q.get("redirect_uri") or q.get("response_type") != "code":
        raise HTTPException(400, "bad sign-in request")
    if not q.get("code_challenge"):
        raise HTTPException(400, "PKCE is required")
    hidden = "".join(f'<input type="hidden" name="{html.escape(k)}" value="{html.escape(v)}">' for k, v in q.items())
    buttons = "".join(
        f'<button name="user" value="{key}"><b>{html.escape(u["name"])}</b><br>'
        f'<small>{html.escape(u["email"] or "no email, Employee No. " + u.get("employee_no", ""))} · '
        f'{", ".join(u["roles"]) or "no role in Local Order"}</small></button>'
        for key, u in USERS.items())
    return PAGE.format(hidden=hidden, buttons=buttons)


@app.post("/oauth/authorize")
def authorize(user: str = Form(...), redirect_uri: str = Form(...), state: str = Form(""),
              code_challenge: str = Form(""), nonce: str = Form(""), client_id: str = Form(...)):
    if user not in USERS or client_id != CLIENT_ID:
        raise HTTPException(400, "unknown user")
    if not USERS[user]["roles"]:   # like the real portal: no role in this system = no sign-in
        return RedirectResponse(f"{redirect_uri}?{urlencode({'error': 'access_denied', 'state': state})}", 302)
    code = secrets.token_urlsafe(24)
    codes[code] = dict(user=user, redirect_uri=redirect_uri, challenge=code_challenge, nonce=nonce, at=time.time())
    return RedirectResponse(f"{redirect_uri}?{urlencode({'code': code, 'state': state})}", status_code=302)


def _tokens(user: str, nonce: str = ""):
    u, now = USERS[user], int(time.time())
    claims = {"iss": ISSUER, "aud": CLIENT_ID, "sub": user, "preferred_username": user, "name": u["name"],
              "roles": u["roles"], "permissions": u["permissions"], "iat": now, "exp": now + TTL}
    if u["email"]:                       # like the real portal: only when the account has one
        claims["email"] = u["email"]
    if u.get("employee_no"):
        claims["employee_no"] = u["employee_no"]
    access = jwt.encode({**claims, "client_id": CLIENT_ID}, PRIVATE, algorithm="RS256")
    idt = jwt.encode({**claims, **({"nonce": nonce} if nonce else {})}, PRIVATE, algorithm="RS256")
    rt = secrets.token_urlsafe(24)
    refresh[rt] = user
    return {"access_token": access, "id_token": idt, "refresh_token": rt, "token_type": "Bearer",
            "expires_in": TTL, "scope": "openid profile email"}


@app.post("/oauth/token")
def token(grant_type: str = Form(...), code: str = Form(""), code_verifier: str = Form(""),
          refresh_token: str = Form(""), redirect_uri: str = Form(""), client_id: str = Form("")):
    if client_id != CLIENT_ID:
        return JSONResponse({"error": "invalid_client"}, status_code=401)
    if grant_type == "authorization_code":
        c = codes.pop(code, None)
        if not c or time.time() - c["at"] > 300 or redirect_uri != c["redirect_uri"]:
            return JSONResponse({"error": "invalid_grant"}, status_code=400)
        digest = base64.urlsafe_b64encode(hashlib.sha256(code_verifier.encode()).digest()).rstrip(b"=").decode()
        if digest != c["challenge"]:
            return JSONResponse({"error": "invalid_grant", "error_description": "PKCE verification failed"}, 400)
        return _tokens(c["user"], c["nonce"])
    if grant_type == "refresh_token" and refresh_token in refresh:
        return _tokens(refresh.pop(refresh_token))     # each refresh token works once, like the real portal
    return JSONResponse({"error": "invalid_grant"}, status_code=400)


@app.post("/oauth/revoke")
def revoke(token: str = Form("")):
    refresh.pop(token, None)
    return {}


@app.get("/oauth/logout")
def logout(post_logout_redirect_uri: str = "http://localhost:8000/"):
    if not post_logout_redirect_uri.startswith(("http://localhost:", "http://127.0.0.1:")):
        post_logout_redirect_uri = "http://localhost:8000/"
    return RedirectResponse(post_logout_redirect_uri, status_code=302)
