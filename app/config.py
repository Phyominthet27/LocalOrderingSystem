"""Settings loaded from environment variables and an optional .env file."""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():  # -sig: tolerate a BOM from Notepad
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


ENV_PATH = BASE_DIR / ".env"
_load_dotenv(ENV_PATH)


def save_env_value(key: str, value: str) -> None:
    """Set KEY=value in .env, replacing an existing line or appending one."""
    lines = ENV_PATH.read_text(encoding="utf-8-sig").splitlines() if ENV_PATH.exists() else []
    out, done = [], False
    for line in lines:
        if line.split("=", 1)[0].strip() == key:
            if not done:
                out.append(f"{key}={value}")
                done = True
            continue
        out.append(line)
    if not done:
        out.append(f"{key}={value}")
    ENV_PATH.write_text("\n".join(out) + "\n", encoding="utf-8")

CLAUDE_MODEL = os.environ.get("CLAUDE_MODEL", "claude-opus-5-5")
PRICE_TOLERANCE_PCT = float(os.environ.get("PRICE_TOLERANCE_PCT", "0"))
# A price change vs the last checked price at or above this percent is flagged as unusual (red)
UNUSUAL_PRICE_PCT = float(os.environ.get("UNUSUAL_PRICE_PCT", "10"))
DB_PATH = Path(os.environ.get("LOCAL_ORDER_DB", str(BASE_DIR / "data" / "history.db")))

# ---- Sign-in through the company Access Portal (UAM), like PAF. PORTAL_URL empty = no sign-in (this PC only).
PORTAL_URL = os.environ.get("PORTAL_URL", "").strip().rstrip("/")            # what browsers open
PORTAL_ISSUER = os.environ.get("PORTAL_ISSUER", "").strip().rstrip("/") or PORTAL_URL   # "iss" in its tokens
PORTAL_INTERNAL_URL = os.environ.get("PORTAL_INTERNAL_URL", "").strip().rstrip("/") or PORTAL_URL  # server -> portal
PORTAL_CLIENT_ID = os.environ.get("PORTAL_CLIENT_ID", "local-order").strip()
PORTAL_CLIENT_SECRET = os.environ.get("PORTAL_CLIENT_SECRET", "").strip()
PORTAL_PUBLIC_KEY_FILE = os.environ.get("PORTAL_PUBLIC_KEY_FILE", "").strip()  # empty = download from the portal
APP_URL = os.environ.get("APP_URL", "").strip().rstrip("/")                  # this app as browsers open it
SESSION_HOURS = float(os.environ.get("SESSION_HOURS", "12"))                 # idle time before signing in again

# ---- Email: "Send email" for the packing list (same setting names as PAF and the Access Portal).
# SMTP_HOST empty = email is not set up; the Send email form says so.
SMTP_HOST = os.environ.get("SMTP_HOST", "").strip()
SMTP_PORT = int(os.environ.get("SMTP_PORT", "587") or 587)
SMTP_USER = os.environ.get("SMTP_USER", "").strip()
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")
SMTP_FROM = os.environ.get("SMTP_FROM", "").strip()            # e.g. Local Order Verification <mailbox@pahtama.com>
SMTP_USE_TLS = os.environ.get("SMTP_USE_TLS", "true").strip().lower() not in ("0", "false", "no", "off")
MAIL_MAX_RECIPIENTS = 20                                         # To + CC together

MAX_DELIVERY_FILES = 20
MAX_INVOICE_FILES = 10
MAX_UPLOAD_MB = 30
