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
MAX_DELIVERY_FILES = 20
MAX_INVOICE_FILES = 10
MAX_UPLOAD_MB = 30
