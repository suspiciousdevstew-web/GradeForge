# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from typing import Any, Optional

from . import config


_DB_LOCKS: dict[Path, RLock] = {}
_INITIALIZED_DBS: set[Path] = set()
_GLOBAL_LOCK = RLock()


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def resolve_db_path(db_path: Optional[Path] = None) -> Path:
    target = Path(db_path or config.DB_FILE).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    return target


def get_db_lock(db_path: Optional[Path] = None) -> RLock:
    resolved = resolve_db_path(db_path)
    with _GLOBAL_LOCK:
        return _DB_LOCKS.setdefault(resolved, RLock())


def _create_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS collection_items (
            collection TEXT NOT NULL,
            id TEXT NOT NULL,
            sort_order INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT,
            payload_json TEXT NOT NULL,
            summary_json TEXT,
            PRIMARY KEY (collection, id)
        );
        CREATE INDEX IF NOT EXISTS idx_collection_order
            ON collection_items (collection, sort_order ASC);

        CREATE TABLE IF NOT EXISTS jobs (
            id TEXT PRIMARY KEY,
            job_type TEXT NOT NULL DEFAULT 'mark_paper',
            status TEXT NOT NULL,
            progress INTEGER NOT NULL DEFAULT 0,
            stage TEXT NOT NULL DEFAULT '',
            error TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            payload_json TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_jobs_updated
            ON jobs (updated_at DESC);

        CREATE TABLE IF NOT EXISTS provider_metrics (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT NOT NULL,
            provider TEXT NOT NULL,
            model TEXT NOT NULL,
            wire_api TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL,
            latency_ms REAL NOT NULL,
            prompt_tokens INTEGER NOT NULL DEFAULT 0,
            completion_tokens INTEGER NOT NULL DEFAULT 0,
            reasoning_tokens INTEGER NOT NULL DEFAULT 0,
            total_tokens INTEGER NOT NULL DEFAULT 0,
            estimated_cost_usd REAL NOT NULL DEFAULT 0.0,
            failover_from TEXT NOT NULL DEFAULT '',
            error_message TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS idx_metrics_provider_created
            ON provider_metrics (provider, model, created_at DESC);
        """
    )
    cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(collection_items)").fetchall()}
    if "summary_json" not in cols:
        conn.execute("ALTER TABLE collection_items ADD COLUMN summary_json TEXT")


def _quarantine_corrupt_db(resolved: Path) -> Optional[Path]:
    """Move an unreadable/corrupt SQLite database (and WAL/SHM sidecars) aside safely for recovery."""
    if not resolved.exists():
        return None
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup = resolved.with_name(f"{resolved.name}.corrupt.{stamp}")
    try:
        resolved.replace(backup)
    except OSError:
        return None
    for suffix in ("-wal", "-shm"):
        side = Path(str(resolved) + suffix)
        if side.exists():
            try:
                side.replace(Path(str(backup) + suffix))
            except OSError:
                pass
    with _GLOBAL_LOCK:
        _INITIALIZED_DBS.discard(resolved)
    return backup


def connect_db(db_path: Optional[Path] = None) -> sqlite3.Connection:
    resolved = resolve_db_path(db_path)
    # Check before connecting: sqlite3.connect() creates the file, so checking afterwards could never detect a DB
    # that was deleted while the server was running (the schema would then never be recreated).
    existed_before_connect = resolved.exists()
    for attempt in range(2):
        conn = sqlite3.connect(str(resolved), timeout=15.0, check_same_thread=False)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("PRAGMA busy_timeout=5000;")
            conn.execute("PRAGMA foreign_keys=ON;")
            with _GLOBAL_LOCK:
                needs_init = resolved not in _INITIALIZED_DBS or not existed_before_connect or attempt > 0
            if needs_init:
                with get_db_lock(resolved):
                    conn.execute("PRAGMA journal_mode=WAL;")
                    _create_schema(conn)
                    conn.commit()
                    with _GLOBAL_LOCK:
                        _INITIALIZED_DBS.add(resolved)
            return conn
        except sqlite3.DatabaseError as exc:
            conn.close()
            err_low = str(exc).lower()
            is_corrupt = any(
                tok in err_low
                for tok in ("not a database", "malformed", "file is encrypted", "corrupt")
            )
            if attempt == 0 and is_corrupt:
                with get_db_lock(resolved):
                    _quarantine_corrupt_db(resolved)
                existed_before_connect = False
                continue
            raise
        except Exception:
            conn.close()
            raise
    raise RuntimeError(f"Could not open SQLite database at {resolved}")


def ensure_database(db_path: Optional[Path] = None) -> Path:
    resolved = resolve_db_path(db_path)
    with get_db_lock(resolved):
        conn = connect_db(resolved)
        try:
            _create_schema(conn)
            conn.commit()
        finally:
            conn.close()
    return resolved


def save_job_state(
    job_id: str,
    updates: dict[str, Any],
    *,
    max_stored_jobs: int = 200,
    db_path: Optional[Path] = None,
) -> dict[str, Any]:
    """Persist or update a running/completed job in SQLite so it survives restarts."""
    resolved = resolve_db_path(db_path)
    now = utc_now_iso()
    with get_db_lock(resolved):
        conn = connect_db(resolved)
        try:
            cur = conn.execute("SELECT payload_json, created_at FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if cur is not None:
                try:
                    row = json.loads(cur["payload_json"])
                except json.JSONDecodeError:
                    row = {"id": job_id, "progress": 0}
                created_at = str(cur["created_at"] or row.get("createdAt") or now)
            else:
                row = {"id": job_id, "progress": 0, "createdAt": now}
                created_at = now

            for key, value in updates.items():
                if value is not None:
                    row[key] = value
            row["id"] = job_id
            row.setdefault("createdAt", created_at)
            row["updatedAt"] = now

            job_type = str(row.get("jobType") or ("batch_mark" if "batch" in row or "totalFiles" in row else "mark_paper"))
            row["jobType"] = job_type
            status = str(row.get("status") or "processing")
            progress = int(row.get("progress") or 0)
            stage = str(row.get("stage") or "")
            error = str(row["error"]) if row.get("error") is not None else None
            payload_json = json.dumps(row, ensure_ascii=False)

            conn.execute(
                """
                INSERT INTO jobs (id, job_type, status, progress, stage, error, created_at, updated_at, payload_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    job_type = excluded.job_type,
                    status = excluded.status,
                    progress = excluded.progress,
                    stage = excluded.stage,
                    error = excluded.error,
                    updated_at = excluded.updated_at,
                    payload_json = excluded.payload_json
                """,
                (job_id, job_type, status, progress, stage, error, created_at, now, payload_json),
            )

            if max_stored_jobs > 0:
                total_row = conn.execute("SELECT COUNT(*) AS cnt FROM jobs").fetchone()
                total_jobs = int(total_row["cnt"]) if total_row else 0
                if total_jobs > max_stored_jobs:
                    excess = total_jobs - max_stored_jobs
                    conn.execute(
                        """
                        DELETE FROM jobs
                        WHERE id IN (
                            SELECT id FROM jobs
                            WHERE status IN ('completed', 'error', 'interrupted')
                            ORDER BY updated_at ASC
                            LIMIT ?
                        )
                        """,
                        (excess,),
                    )
            conn.commit()
            return row
        finally:
            conn.close()


def get_job_state(job_id: str, *, db_path: Optional[Path] = None) -> Optional[dict[str, Any]]:
    resolved = resolve_db_path(db_path)
    with get_db_lock(resolved):
        conn = connect_db(resolved)
        try:
            cur = conn.execute("SELECT payload_json FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if cur is None:
                return None
            try:
                data = json.loads(cur["payload_json"])
                return data if isinstance(data, dict) else None
            except json.JSONDecodeError:
                return None
        finally:
            conn.close()


def list_job_states(
    *,
    limit: int = 50,
    include_result: bool = False,
    db_path: Optional[Path] = None,
) -> list[dict[str, Any]]:
    resolved = resolve_db_path(db_path)
    with get_db_lock(resolved):
        conn = connect_db(resolved)
        try:
            rows = conn.execute(
                "SELECT payload_json FROM jobs ORDER BY updated_at DESC LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                try:
                    item = json.loads(r["payload_json"])
                except json.JSONDecodeError:
                    continue
                if not isinstance(item, dict):
                    continue
                if not include_result:
                    item = {k: v for k, v in item.items() if k not in ("result", "batch")}
                out.append(item)
            return out
        finally:
            conn.close()


def delete_job_state(job_id: str, *, db_path: Optional[Path] = None) -> bool:
    resolved = resolve_db_path(db_path)
    with get_db_lock(resolved):
        conn = connect_db(resolved)
        try:
            cur = conn.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()


def recover_interrupted_jobs_on_startup(*, db_path: Optional[Path] = None) -> int:
    """Transition any stale in-flight jobs from a previous server run to 'interrupted'."""
    resolved = resolve_db_path(db_path)
    now = utc_now_iso()
    with get_db_lock(resolved):
        conn = connect_db(resolved)
        try:
            in_flight = conn.execute(
                "SELECT id, payload_json FROM jobs WHERE status IN ('processing', 'queued', 'running')"
            ).fetchall()
            if not in_flight:
                return 0
            msg = "Server restarted while this marking job was running. Please resubmit to re-run."
            for r in in_flight:
                jid = str(r["id"])
                try:
                    payload = json.loads(r["payload_json"])
                except json.JSONDecodeError:
                    payload = {"id": jid}
                payload["status"] = "interrupted"
                payload["stage"] = "Interrupted by server restart."
                payload["error"] = msg
                payload["updatedAt"] = now
                conn.execute(
                    """
                    UPDATE jobs
                    SET status = 'interrupted',
                        stage = ?,
                        error = ?,
                        updated_at = ?,
                        payload_json = ?
                    WHERE id = ?
                    """,
                    ("Interrupted by server restart.", msg, now, json.dumps(payload, ensure_ascii=False), jid),
                )
            conn.commit()
            return len(in_flight)
        finally:
            conn.close()
