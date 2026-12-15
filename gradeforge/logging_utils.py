from __future__ import annotations

import logging
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from threading import Lock
from typing import Optional

from .config import LOG_BACKUP_COUNT, LOG_FILE, LOG_MAX_BYTES, ensure_data_files
from .errors import redact_secrets


_LOCK = Lock()
_HANDLER: Optional[RotatingFileHandler] = None
_HANDLER_PATH: Optional[Path] = None
_LOG_LEVEL_MAP = {
    "DEBUG": logging.DEBUG,
    "INFO": logging.INFO,
    "WARN": logging.WARNING,
    "WARNING": logging.WARNING,
    "ERROR": logging.ERROR,
    "CRITICAL": logging.CRITICAL,
}


def _get_rotating_handler(log_path: Path, *, max_bytes: int = LOG_MAX_BYTES, backup_count: int = LOG_BACKUP_COUNT) -> RotatingFileHandler:
    global _HANDLER, _HANDLER_PATH
    resolved = Path(log_path).resolve()
    if _HANDLER is not None and _HANDLER_PATH == resolved and _HANDLER.maxBytes == max_bytes and _HANDLER.backupCount == backup_count:
        return _HANDLER
    if _HANDLER is not None:
        try:
            _HANDLER.close()
        except Exception:
            pass
    resolved.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        resolved,
        maxBytes=max(4096, int(max_bytes)),
        backupCount=max(1, int(backup_count)),
        encoding="utf-8",
    )
    handler.setFormatter(logging.Formatter("%(message)s"))
    if resolved.exists() and resolved.stat().st_size > handler.maxBytes:
        handler.doRollover()
    _HANDLER = handler
    _HANDLER_PATH = resolved
    return handler


def rotate_logs_if_needed(
    log_path: Optional[Path] = None,
    *,
    max_bytes: int = LOG_MAX_BYTES,
    backup_count: int = LOG_BACKUP_COUNT,
) -> bool:
    """Force an immediate rollover check and return True if rotation occurred."""
    ensure_data_files()
    target = Path(log_path or LOG_FILE).resolve()
    with _LOCK:
        existed_size = target.stat().st_size if target.exists() else 0
        handler = _get_rotating_handler(target, max_bytes=max_bytes, backup_count=backup_count)
        if target.exists() and target.stat().st_size > handler.maxBytes:
            handler.doRollover()
            return True
        return existed_size > handler.maxBytes and target.exists() and target.stat().st_size < existed_size


def log(message: str, level: str = "INFO") -> None:
    timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    level_name = str(level or "INFO").upper()
    safe_message = redact_secrets(str(message))
    clean_msg = f"[{timestamp}] [{level_name}] {safe_message}"
    try:
        print(clean_msg)
    except Exception:
        pass
    try:
        ensure_data_files()
        with _LOCK:
            handler = _get_rotating_handler(Path(LOG_FILE))
            record = logging.LogRecord(
                name="gradeforge",
                level=_LOG_LEVEL_MAP.get(level_name, logging.INFO),
                pathname=__file__,
                lineno=0,
                msg=clean_msg,
                args=(),
                exc_info=None,
            )
            handler.emit(record)
    except Exception:
        pass


def read_log_tail(max_chars: int = 200_000, log_path: Optional[Path] = None) -> str:
    ensure_data_files()
    path = Path(log_path or LOG_FILE)
    chunks: list[str] = []
    backup_one = path.with_name(f"{path.name}.1")
    if backup_one.exists():
        chunks.append(backup_one.read_text(encoding="utf-8", errors="replace"))
    if path.exists():
        chunks.append(path.read_text(encoding="utf-8", errors="replace"))
    combined = "".join(chunks)
    return combined[-max_chars:]
