"""Sign-in through the company Access Portal (UAM) - the same portal and accounts as PAF and the other apps.

The portal is an OpenID Connect provider. PAF signs in inside the browser (React); this app has no build step,
so its server does the same standard flow ("authorization code + PKCE") itself:

  1. /auth/login     the browser goes to <portal>/oauth/authorize. Someone already signed in to the portal
                     (e.g. from PAF) comes straight back without typing a password.
  2. /auth/callback  the portal sends the browser back with a one-time code. The server swaps it at
                     <portal>/oauth/token for tokens, checks them with the portal's public key (signed by the
                     portal, issued for this app, not expired) and starts a session (cookie, HttpOnly).
  3. each request    the session is looked up. When the portal's access token runs out (15 minutes), the
                     refresh token is swapped for new ones: a user whose role was removed or whose account was
                     disabled loses access then. Idle for SESSION_HOURS = sign in again.
  4. /auth/logout    ends the session here and the portal sign-in (all company systems), like PAF.

Who may use the app is managed in the portal (Applications & Roles -> Local Order Verification): the portal lets
in only users who hold at least one role in this system, and the app checks the PERMISSIONS those roles grant
before each action (main.py: need(...)). Users are identified by the token's "sub", never by email (some staff
have none). This is "pattern B: server-side sign-in" of the UAM integration guide, as a confidential client.

Not set up (PORTAL_URL empty, e.g. on your own PC): no sign-in, and the app answers only on the PC it runs on.
"""
import asyncio
import base64
import hashlib
import html
import secrets
import time
from ipaddress import ip_address
from pathlib import Path
from typing import Optional
from urllib.parse import urlencode

import httpx
import jwt
from fastapi.responses import HTMLResponse

from . import config, db

COOKIE = "localorder_session"      # several apps share the server's address, so the name is this app's own
STATE_COOKIE = "localorder_signin"
SCOPE = "openid profile email roles"   # as the UAM integration guide asks for a server-side app (pattern B)
LEEWAY_SECONDS = 60                    # clock difference allowed between the portal and this server
OPEN_PATHS = {"/auth/login", "/auth/callback", "/auth/logout", "/healthz", "/favicon.ico"}
OPEN_PREFIXES = ("/static/",)
PENDING_SECONDS = 600              # a sign-in started at the portal must come back within 10 minutes

_pending: dict = {}                # state -> what the callback needs (nonce, PKCE verifier, page to return to)
_locks: dict = {}                  # session -> lock: a refresh token works only once
_key: dict = {}                    # the portal's public key, once read


class SignInError(Exception):
    """The portal refused (bad code, no access, wrong token): the user must sign in again."""


class PortalDown(Exception):
    """The portal couldn't be reached or answered with a server error."""


def enabled() -> bool:
    return bool(config.PORTAL_URL)


def is_open(path: str) -> bool:
    return path in OPEN_PATHS or path.startswith(OPEN_PREFIXES)


def is_local(request) -> bool:
    """The request comes from the PC the app runs on."""
    try:
        return ip_address(request.client.host if request.client else "").is_loopback
    except ValueError:
        return False


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def app_url(request) -> str:
    return config.APP_URL or str(request.base_url).rstrip("/")


def redirect_uri(request) -> str:
    """Must be registered for this app in the portal exactly like this."""
    return f"{app_url(request)}/auth/callback"


def safe_next(path: Optional[str]) -> str:
    """Only a page of this app (never another site) after signing in."""
    if path and path.startswith("/") and not path.startswith("//") and "\\" not in path and not path.startswith("/auth/"):
        return path
    return "/"


def cookie_secure(request) -> bool:
    return request.url.scheme == "https" or config.APP_URL.startswith("https://")


# ---------------------------------------------------------------- talking to the portal

async def _post(url: str, data: dict) -> tuple:
    """POST a form to the portal. Returns (status, json). Tests replace this function."""
    async with httpx.AsyncClient(timeout=20) as client:
        r = await client.post(url, data=data)
    try:
        body = r.json()
    except ValueError:
        body = {}
    return r.status_code, body


async def _get_text(url: str) -> str:
    async with httpx.AsyncClient(timeout=20) as client:
        r = await client.get(url)
    r.raise_for_status()
    return r.text


async def _token(form: dict) -> dict:
    form = {**form, "client_id": config.PORTAL_CLIENT_ID}
    if config.PORTAL_CLIENT_SECRET:
        form["client_secret"] = config.PORTAL_CLIENT_SECRET
    try:
        status, body = await _post(f"{config.PORTAL_INTERNAL_URL}/oauth/token", form)
    except httpx.HTTPError as e:
        raise PortalDown(f"Can't reach the Access Portal ({type(e).__name__}).") from e
    if status >= 500:
        raise PortalDown(f"The Access Portal answered with an error ({status}).")
    if status != 200:
        raise SignInError(body.get("error_description") or body.get("error") or f"The portal refused ({status}).")
    return body


async def _public_key(reload: bool = False) -> str:
    """The portal's public key: it can only check signatures, never make them, so it isn't secret."""
    if "pem" in _key and not reload:
        return _key["pem"]
    if config.PORTAL_PUBLIC_KEY_FILE:
        path = Path(config.PORTAL_PUBLIC_KEY_FILE)
        _key["pem"] = (path if path.is_absolute() else config.BASE_DIR / path).read_text(encoding="utf-8")
    else:
        try:
            _key["pem"] = await _get_text(f"{config.PORTAL_INTERNAL_URL}/oauth/public-key.pem")
        except httpx.HTTPError as e:
            raise PortalDown("Can't download the Access Portal's public key.") from e
    return _key["pem"]


async def _verify(token: str, nonce: Optional[str] = None) -> dict:
    """Signed by the portal (RS256 only), issued by our portal for this app, not expired."""
    def decode(key: str) -> dict:
        return jwt.decode(token, key, algorithms=["RS256"], issuer=config.PORTAL_ISSUER,
                          audience=config.PORTAL_CLIENT_ID, leeway=LEEWAY_SECONDS,
                          options={"require": ["exp", "iss", "aud", "sub"]})
    try:
        claims = decode(await _public_key())
    except jwt.InvalidSignatureError:
        if config.PORTAL_PUBLIC_KEY_FILE:
            raise
        claims = decode(await _public_key(reload=True))   # the portal may have a new key
    if nonce is not None and claims.get("nonce") != nonce:
        raise jwt.InvalidTokenError("nonce does not match")
    return claims


async def _user_from(tokens: dict, nonce: Optional[str] = None) -> tuple:
    """The user and their roles from the portal's tokens. Returns (user, when the access token runs out)."""
    try:
        if nonce is not None:
            if not tokens.get("id_token"):
                raise SignInError("The portal sent no ID token.")
            identity = await _verify(tokens["id_token"], nonce)
        access = await _verify(tokens.get("access_token") or "")
    except jwt.PyJWTError as e:
        raise SignInError(f"The sign-in token was not accepted ({e}).") from e
    if nonce is not None and identity["sub"] != access["sub"]:
        raise SignInError("The portal's tokens are for different users.")
    roles = [str(r) for r in access.get("roles") or []]
    if not roles:
        raise SignInError("You have no role in Local Order Verification.")
    username = access.get("preferred_username") or access["sub"]
    user = {"sub": str(access["sub"]), "username": username, "name": access.get("name") or username,
            "email": access.get("email") or "", "employee_no": access.get("employee_no") or "", "roles": roles,
            "permissions": [str(p) for p in access.get("permissions") or []]}
    expires_in = float(tokens.get("expires_in") or 900)
    return user, min(float(access["exp"]), time.time() + expires_in) - 30   # refresh a little early


# ---------------------------------------------------------------- the sign-in flow

def start(request, next_path: str) -> tuple:
    """Step 1: the portal address to send the browser to, and the state to keep in a cookie."""
    now = time.time()
    for s in [s for s, p in _pending.items() if now - p["at"] > PENDING_SECONDS]:
        _pending.pop(s, None)
    state, nonce, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(32), secrets.token_urlsafe(48)
    _pending[state] = {"nonce": nonce, "verifier": verifier, "next": safe_next(next_path), "at": now}
    params = {"client_id": config.PORTAL_CLIENT_ID, "redirect_uri": redirect_uri(request), "response_type": "code",
              "scope": SCOPE, "state": state, "nonce": nonce,
              "code_challenge": _b64(hashlib.sha256(verifier.encode()).digest()), "code_challenge_method": "S256"}
    return f"{config.PORTAL_URL}/oauth/authorize?{urlencode(params)}", state


async def finish(request, code: str, state: str) -> tuple:
    """Step 2: swap the one-time code for tokens and start a session. Returns (cookie value, page to open)."""
    pending = _pending.pop(state, None) if state else None
    if (not pending or not code or request.cookies.get(STATE_COOKIE) != state
            or time.time() - pending["at"] > PENDING_SECONDS):
        raise SignInError("This sign-in has expired or was started in another browser. Please sign in again.")
    tokens = await _token({"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri(request),
                           "code_verifier": pending["verifier"]})
    user, access_expires = await _user_from(tokens, pending["nonce"])
    sid = secrets.token_urlsafe(32)
    db.session_create(_hash(sid), user, tokens.get("refresh_token"), access_expires,
                      time.time() + config.SESSION_HOURS * 3600)
    return sid, pending["next"]


async def current_user(request) -> Optional[dict]:
    """Step 3: the signed-in user, or None. Re-checks the user's access with the portal when it is due."""
    sid = request.cookies.get(COOKIE)
    if not sid:
        return None
    key = _hash(sid)
    session = db.session_get(key)
    if not session:
        return None
    if session["access_expires"] > time.time():
        return session["user"]
    lock = _locks.setdefault(key, asyncio.Lock())
    async with lock:                                   # one refresh at a time: refresh tokens work once
        session = db.session_get(key)
        if not session:
            return None
        if session["access_expires"] > time.time():    # another request refreshed it meanwhile
            return session["user"]
        try:
            if not session["refresh_token"]:
                raise SignInError("no refresh token")
            tokens = await _token({"grant_type": "refresh_token", "refresh_token": session["refresh_token"]})
            user, access_expires = await _user_from(tokens)
        except PortalDown:
            # Portal briefly unreachable: keep the user signed in and try again in a minute
            db.session_update(key, session["user"], session["refresh_token"], time.time() + 60, session["expires"])
            return session["user"]
        except SignInError:
            db.session_delete(key)
            _locks.pop(key, None)
            return None
        db.session_update(key, user, tokens.get("refresh_token") or session["refresh_token"], access_expires,
                          time.time() + config.SESSION_HOURS * 3600)
        return user


async def logout(request) -> str:
    """Step 4: end the session here (and its refresh token). Returns the portal's sign-out address."""
    sid = request.cookies.get(COOKIE)
    if sid:
        key = _hash(sid)
        session = db.session_get(key)
        db.session_delete(key)
        _locks.pop(key, None)
        if session and session["refresh_token"]:
            form = {"token": session["refresh_token"], "client_id": config.PORTAL_CLIENT_ID}
            if config.PORTAL_CLIENT_SECRET:
                form["client_secret"] = config.PORTAL_CLIENT_SECRET
            try:
                await _post(f"{config.PORTAL_INTERNAL_URL}/oauth/revoke", form)
            except httpx.HTTPError:
                pass                                   # signed out here anyway
    params = {"client_id": config.PORTAL_CLIENT_ID, "post_logout_redirect_uri": f"{app_url(request)}/"}
    return f"{config.PORTAL_URL}/oauth/logout?{urlencode(params)}"


# ---------------------------------------------------------------- a page for sign-in problems

def message_page(title: str, message: str, status: int = 400, retry: bool = True) -> HTMLResponse:
    action = ('<a class="btn-primary" href="/auth/login">Sign in again</a>' if retry else "")
    body = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{html.escape(title)} · Local Order Verification</title>
<script>(function(){{var m="system";try{{m=localStorage.getItem("lo-theme")||"system"}}catch(e){{}}
var l=m==="light"||(m==="system"&&matchMedia("(prefers-color-scheme: light)").matches);
document.documentElement.setAttribute("data-theme",l?"light":"dark")}})();</script>
<link href="https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@400;500;600;700;800&display=swap" rel="stylesheet">
<link rel="stylesheet" href="/static/app.css?v=17"></head><body>
<div class="aurora" aria-hidden="true"><i></i><i></i><i></i><i></i></div><div class="gridlines" aria-hidden="true"></div>
<main class="signin-msg"><section class="glass card">
<div class="brand"><div class="logo"><span></span></div><div><h1>Local Order <em>Verification</em></h1>
<p>PO · Invoice · Delivery · Packing list</p></div></div>
<h2>{html.escape(title)}</h2><p class="muted">{html.escape(message)}</p>{action}</section></main></body></html>"""
    return HTMLResponse(body, status_code=status, headers={"Cache-Control": "no-store"})
