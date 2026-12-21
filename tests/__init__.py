"""Unit tests for GradeForge.

Importing this package (``python -m unittest discover -s tests -t .``) points GradeForge at a throwaway data
directory *before* ``gradeforge.config`` is imported, so tests never read or overwrite the developer's real
``data/`` folder (API keys, marking history, rules, page renders, logs).
"""

from __future__ import annotations

import atexit
import os
import shutil
import tempfile
from pathlib import Path

# Optional local test PDFs are never read from an arbitrary user's Desktop.
PAPER_FIXTURES = Path(os.environ.get("GRADEFORGE_TEST_PAPERS", Path(__file__).parent / "private-fixtures")).expanduser()

if not os.environ.get("GRADEFORGE_TEST_KEEP_REAL_DATA"):
    _TEST_DATA_DIR = tempfile.mkdtemp(prefix="gradeforge-test-data-")
    os.environ["GRADEFORGE_DATA_DIR"] = _TEST_DATA_DIR
    # Local-VLM tests create their own temp model dirs; default to an empty one so nothing touches real weights.
    os.environ.setdefault("GRADEFORGE_MODELS_DIR", os.path.join(_TEST_DATA_DIR, "models"))
    # Never fall back to the repo's real data/api_config.json keys, and never read the real ~/.codex credentials
    # (tests that exercise Codex sync point these variables at their own temp files).
    os.environ["GRADEFORGE_IGNORE_BUNDLED_KEYS"] = "1"
    os.environ["CODEX_AUTH_FILE"] = os.path.join(_TEST_DATA_DIR, "codex", "auth.json")
    os.environ["CODEX_CONFIG_TOML"] = os.path.join(_TEST_DATA_DIR, "codex", "config.toml")
    for _key in ("GRADEFORGE_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "KIMI_API_KEY", "MOONSHOT_API_KEY", "DEEPSEEK_API_KEY", "ANTHROPIC_API_KEY"):
        os.environ.pop(_key, None)
    atexit.register(shutil.rmtree, _TEST_DATA_DIR, ignore_errors=True)
