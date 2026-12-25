from __future__ import annotations

import os
from pathlib import Path


ROOT_DIR = Path(__file__).resolve().parent.parent
UI_DIR = ROOT_DIR / "ui"
ASSETS_DIR = ROOT_DIR / "assets"


_PROVIDER_SECRET_ENV_KEYS = frozenset(
    {
        "GRADEFORGE_API_KEY",
        "OPENAI_API_KEY",
        "GEMINI_API_KEY",
        "KIMI_API_KEY",
        "MOONSHOT_API_KEY",
        "DEEPSEEK_API_KEY",
        "ANTHROPIC_API_KEY",
    }
)


def load_local_env() -> None:
    """Load .env or .env.local without adding a runtime dependency."""
    if os.environ.get("GRADEFORGE_SHAREABLE_BUILD", "").strip().lower() in {"1", "true", "yes", "on"}:
        return
    ignore_secrets = os.environ.get("GRADEFORGE_IGNORE_BUNDLED_KEYS", "").strip().lower() in {"1", "true", "yes", "on"}
    for env_name in (".env", ".env.local"):
        env_path = ROOT_DIR / env_name
        if not env_path.exists():
            continue
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key:
                if ignore_secrets and key in _PROVIDER_SECRET_ENV_KEYS:
                    continue
                os.environ.setdefault(key, value)


load_local_env()


def _ensure_bundled_ssl_ca_env() -> None:
    """Ensure urllib/requests always find a valid CA bundle on clean macOS standalone Python runtimes."""
    try:
        import certifi

        ca_path = certifi.where()
    except Exception:
        return
    if not ca_path or not Path(ca_path).is_file():
        return
    for key in ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE"):
        cur = os.environ.get(key, "").strip()
        if not cur or not Path(cur).is_file():
            os.environ[key] = ca_path


_ensure_bundled_ssl_ca_env()

DATA_DIR = Path(os.environ.get("GRADEFORGE_DATA_DIR", ROOT_DIR / "data"))
DB_FILE = Path(os.environ.get("GRADEFORGE_DB_FILE", DATA_DIR / "gradeforge.db"))
LOG_FILE = DATA_DIR / "gradeforge.log"
LOG_MAX_BYTES = int(os.environ.get("GRADEFORGE_LOG_MAX_BYTES", str(512 * 1024)))
LOG_BACKUP_COUNT = int(os.environ.get("GRADEFORGE_LOG_BACKUP_COUNT", "3"))

HEURISTICS_FILE = DATA_DIR / "heuristics.json"
HISTORY_FILE = DATA_DIR / "history.json"
FEEDBACK_FILE = DATA_DIR / "feedback.json"
API_CONFIG_FILE = DATA_DIR / "api_config.json"
PAGE_ASSETS_DIR = DATA_DIR / "page_assets"

_env_models_dir = os.environ.get("GRADEFORGE_MODELS_DIR", "").strip()
if _env_models_dir:
    MODELS_DIR = Path(_env_models_dir).expanduser().resolve()
elif DATA_DIR.name == "data" and "GradeForge" in str(DATA_DIR.parent):
    MODELS_DIR = (DATA_DIR.parent / "models").resolve()
else:
    MODELS_DIR = (Path.home() / "Library" / "Application Support" / "GradeForge" / "models").resolve()

MAX_UPLOAD_MB = int(os.environ.get("GRADEFORGE_MAX_UPLOAD_MB", "50"))
MAX_PDF_PAGES = int(os.environ.get("GRADEFORGE_MAX_PDF_PAGES", "64"))
TESSERACT_TIMEOUT_SECONDS = int(os.environ.get("GRADEFORGE_TESSERACT_TIMEOUT", "45"))

_env_tessdata = os.environ.get("GRADEFORGE_TESSDATA_DIR")
if _env_tessdata and Path(_env_tessdata).exists():
    LOCAL_TESSDATA_DIR = Path(_env_tessdata)
elif (ASSETS_DIR / "eng.traineddata").exists():
    LOCAL_TESSDATA_DIR = ASSETS_DIR
else:
    LOCAL_TESSDATA_DIR = None


def ensure_data_files() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    PAGE_ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    for path in (HEURISTICS_FILE, HISTORY_FILE, FEEDBACK_FILE):
        if not path.exists():
            path.write_text("[]\n", encoding="utf-8")
    if not LOG_FILE.exists():
        LOG_FILE.write_text("", encoding="utf-8")
