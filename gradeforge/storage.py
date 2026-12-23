# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from typing import Any, Optional

from . import config
from .config import DB_FILE, FEEDBACK_FILE, HEURISTICS_FILE, HISTORY_FILE, ensure_data_files
from .db import connect_db, get_db_lock, resolve_db_path


_LOCKS: dict[Path, RLock] = {}
_LOCKS_GUARD = RLock()

# Retention limits shared by every writer (single-paper workflow, batch marking, HTTP API) so they never drift.
HISTORY_LIMIT = 300
HEURISTICS_LIMIT = 500
FEEDBACK_LIMIT = 500


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


SUMMARY_SCHEMA_VERSION = 2


def summarize_history_record(row: dict[str, Any]) -> dict[str, Any]:
    """Build lightweight history summary without multi-MB base64 scriptPages or full breakdown."""
    from .paper_metadata import backfill_history_metadata
    from .utils import grade_band_for_percentage

    awarded = row.get("awardedMarks", row.get("totalAwarded", 0))
    max_m = row.get("maxMarks", 100)
    try:
        pct = (float(awarded or 0.0) / max(0.5, float(max_m or 100.0))) * 100.0
    except (TypeError, ValueError):
        pct = 0.0
    audit = row.get("audit") if isinstance(row.get("audit"), dict) else {}
    script_pages = row.get("scriptPages") or []
    breakdown = row.get("breakdown") or []
    if not (row.get("paperCode") and row.get("examBoard") and row.get("uploadedAt")):
        meta_bf = backfill_history_metadata(row)
    else:
        meta_bf = {
            "paperCode": str(row.get("paperCode") or audit.get("paperCode") or ""),
            "examBoard": str(row.get("examBoard") or audit.get("examBoard") or ""),
            "examSession": str(row.get("examSession") or audit.get("examSession") or ""),
            "uploadedAt": str(row.get("uploadedAt") or audit.get("uploadedAt") or row.get("createdAt") or ""),
            "uploadedDate": str(row.get("uploadedDate") or audit.get("uploadedDate") or str(row.get("createdAt") or "")[:10])[:10],
            "sourceFileNames": list(row.get("sourceFileNames") or audit.get("sourceFileNames") or []),
            "metadataSource": str(row.get("metadataSource") or audit.get("metadataSource") or "default"),
        }
    q_nums = [
        str(item.get("questionNumber") or "").strip()
        for item in breakdown[:40]
        if isinstance(item, dict) and str(item.get("questionNumber") or "").strip()
    ]
    return {
        "id": row.get("id"),
        "createdAt": row.get("createdAt"),
        "updatedAt": row.get("updatedAt"),
        "uploadedAt": meta_bf["uploadedAt"],
        "uploadedDate": meta_bf["uploadedDate"],
        "studentName": row.get("studentName") or "Student",
        "paperTitle": row.get("paperTitle") or row.get("subject") or "Assessment",
        "paperCode": meta_bf["paperCode"],
        "examBoard": meta_bf["examBoard"],
        "examSession": meta_bf["examSession"],
        "sourceFileNames": meta_bf["sourceFileNames"],
        "metadataSource": meta_bf["metadataSource"],
        "subject": row.get("subject") or "General",
        "awardedMarks": awarded,
        "totalAwarded": awarded,
        "maxMarks": max_m,
        "gradeBand": str(row.get("gradeBand") or grade_band_for_percentage(pct)),
        "engine": row.get("engine") or "GradeForge",
        "reportLanguage": row.get("reportLanguage") or "auto",
        "overallFeedback": row.get("overallFeedback") or "",
        "studentSummary": row.get("studentSummary") or "",
        "overallConfidence": row.get("overallConfidence"),
        "confidenceLevel": row.get("confidenceLevel"),
        "definitelyNeedsHumanRevision": bool(
            row.get("definitelyNeedsHumanRevision") or row.get("needsReview")
        ),
        "needsReview": bool(
            row.get("needsReview") or row.get("definitelyNeedsHumanRevision")
        ),
        "status": row.get("status") or "completed",
        "audit": {
            "markingAuthority": audit.get("markingAuthority"),
            "reportLanguage": audit.get("reportLanguage") or row.get("reportLanguage") or "auto",
            "historyId": row.get("id"),
            "paperCode": meta_bf["paperCode"],
            "examBoard": meta_bf["examBoard"],
            "examSession": meta_bf["examSession"],
            "uploadedAt": meta_bf["uploadedAt"],
            "uploadedDate": meta_bf["uploadedDate"],
        },
        "questionNumbers": q_nums,
        "pageCount": len(script_pages),
        "questionCount": len(breakdown),
        "hasSpatialPages": bool(script_pages),
        "isSummaryStub": True,
        "summarySchemaVersion": SUMMARY_SCHEMA_VERSION,
    }


class JsonListStore:
    """File-backed JSON list store retained for lightweight fixtures & legacy imports."""

    def __init__(self, path: Path):
        self.path = Path(path).expanduser().resolve()
        with _LOCKS_GUARD:
            _LOCKS.setdefault(self.path, RLock())

    @property
    def lock(self) -> RLock:
        return _LOCKS[self.path]

    def _read_unlocked(self) -> list[dict[str, Any]]:
        ensure_data_files()
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, FileNotFoundError):
            return []
        return data if isinstance(data, list) else []

    def _write_unlocked(self, rows: list[dict[str, Any]]) -> None:
        ensure_data_files()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.path.with_suffix(f"{self.path.suffix}.{uuid.uuid4().hex[:6]}.tmp")
        tmp_path.write_text(json.dumps(rows, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        tmp_path.replace(self.path)

    def read(self) -> list[dict[str, Any]]:
        with self.lock:
            return self._read_unlocked()

    def count(self) -> int:
        return len(self.read())

    def write(self, rows: list[dict[str, Any]]) -> None:
        with self.lock:
            self._write_unlocked(rows)

    def clear(self) -> None:
        self.write([])

    def prepend(self, item: dict[str, Any], *, prefix: str, limit: Optional[int] = None) -> dict[str, Any]:
        row = dict(item)
        row.setdefault("id", new_id(prefix))
        row.setdefault("createdAt", utc_now())
        with self.lock:
            rows = [row, *self._read_unlocked()]
            if limit is not None:
                rows = rows[:limit]
            self._write_unlocked(rows)
        return row

    def prepend_many(self, items: list[dict[str, Any]], *, prefix: str, limit: Optional[int] = None) -> list[dict[str, Any]]:
        stamped = []
        now = utc_now()
        for item in items:
            row = dict(item)
            row.setdefault("id", new_id(prefix))
            row.setdefault("createdAt", now)
            stamped.append(row)
        with self.lock:
            rows = [*stamped, *self._read_unlocked()]
            if limit is not None:
                rows = rows[:limit]
            self._write_unlocked(rows)
        return stamped

    def delete(self, item_id: str) -> bool:
        with self.lock:
            rows = self._read_unlocked()
            next_rows = [row for row in rows if row.get("id") != item_id]
            changed = len(next_rows) != len(rows)
            if changed:
                self._write_unlocked(next_rows)
            return changed

    def get(self, item_id: str) -> Optional[dict[str, Any]]:
        with self.lock:
            for row in self._read_unlocked():
                if row.get("id") == item_id:
                    return dict(row)
        return None

    def update(self, item_id: str, updates: dict[str, Any]) -> Optional[dict[str, Any]]:
        with self.lock:
            rows = self._read_unlocked()
            updated_row: Optional[dict[str, Any]] = None
            next_rows: list[dict[str, Any]] = []
            for row in rows:
                if row.get("id") == item_id and updated_row is None:
                    merged = dict(row)
                    for k, v in updates.items():
                        if k != "id":
                            merged[k] = v
                    merged["updatedAt"] = utc_now()
                    updated_row = merged
                    next_rows.append(merged)
                else:
                    next_rows.append(row)
            if updated_row is not None:
                self._write_unlocked(next_rows)
            return updated_row


class SqliteListStore:
    """SQLite-backed ordered document collection with O(1) prepend/lookup and lightweight summary index."""

    def __init__(
        self,
        collection: str,
        *,
        legacy_json_path: Optional[Path] = None,
        db_path: Optional[Path] = None,
    ):
        self.collection = str(collection).strip().lower()
        self.path = Path(legacy_json_path) if legacy_json_path is not None else (DB_FILE.parent / f"{self.collection}.json")
        self._explicit_db_path = Path(db_path) if db_path is not None else None

    @property
    def db_path(self) -> Path:
        if self._explicit_db_path is not None:
            return resolve_db_path(self._explicit_db_path)
        # Collections living in the data dir share the configured DB (honours GRADEFORGE_DB_FILE, same file as
        # jobs + provider metrics); ad-hoc stores elsewhere keep a sibling gradeforge.db.
        if self.path.parent.resolve() == config.DATA_DIR.resolve():
            return resolve_db_path(config.DB_FILE)
        return resolve_db_path(self.path.parent / "gradeforge.db")

    @property
    def lock(self) -> RLock:
        return get_db_lock(self.db_path)

    def _encode_summary(self, row: dict[str, Any]) -> Optional[str]:
        if self.collection == "history":
            return json.dumps(summarize_history_record(row), ensure_ascii=False)
        return None

    def _migrate_legacy_json_unlocked(self, conn) -> None:
        meta_key = f"migrated_json:{self.collection}"
        marker = conn.execute("SELECT value FROM meta WHERE key = ?", (meta_key,)).fetchone()
        if marker is not None:
            return
        legacy_rows: list[dict[str, Any]] = []
        if self.path.exists():
            try:
                parsed = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(parsed, list):
                    legacy_rows = [r for r in parsed if isinstance(r, dict)]
            except (json.JSONDecodeError, OSError):
                legacy_rows = []
        existing_cnt_row = conn.execute(
            "SELECT COUNT(*) AS cnt FROM collection_items WHERE collection = ?",
            (self.collection,),
        ).fetchone()
        existing_cnt = int(existing_cnt_row["cnt"]) if existing_cnt_row else 0
        if legacy_rows and existing_cnt == 0:
            now = utc_now()
            for idx, item in enumerate(legacy_rows):
                row = dict(item)
                row_id = str(row.get("id") or new_id(self.collection))
                row["id"] = row_id
                created_at = str(row.get("createdAt") or now)
                row["createdAt"] = created_at
                updated_at = str(row.get("updatedAt") or "") or None
                conn.execute(
                    """
                    INSERT OR REPLACE INTO collection_items
                        (collection, id, sort_order, created_at, updated_at, payload_json, summary_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        self.collection,
                        row_id,
                        idx,
                        created_at,
                        updated_at,
                        json.dumps(row, ensure_ascii=False),
                        self._encode_summary(row),
                    ),
                )
            try:
                self.path.write_text("[]\n", encoding="utf-8")
            except OSError:
                pass
        conn.execute(
            "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
            (meta_key, utc_now()),
        )
        conn.commit()

    def _read_unlocked(self, conn) -> list[dict[str, Any]]:
        self._migrate_legacy_json_unlocked(conn)
        rows = conn.execute(
            "SELECT payload_json FROM collection_items WHERE collection = ? ORDER BY sort_order ASC",
            (self.collection,),
        ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            try:
                item = json.loads(r["payload_json"])
                if isinstance(item, dict):
                    out.append(item)
            except json.JSONDecodeError:
                continue
        return out

    def _write_unlocked(self, conn, rows: list[dict[str, Any]]) -> None:
        self._migrate_legacy_json_unlocked(conn)
        now = utc_now()
        conn.execute("DELETE FROM collection_items WHERE collection = ?", (self.collection,))
        seen_ids: set[str] = set()
        for idx, raw in enumerate(rows):
            if not isinstance(raw, dict):
                continue
            row = dict(raw)
            row_id = str(row.get("id") or new_id(self.collection))
            while row_id in seen_ids:
                row_id = new_id(self.collection)
            seen_ids.add(row_id)
            row["id"] = row_id
            created_at = str(row.get("createdAt") or now)
            row["createdAt"] = created_at
            updated_at = str(row.get("updatedAt") or "") or None
            conn.execute(
                """
                INSERT INTO collection_items
                    (collection, id, sort_order, created_at, updated_at, payload_json, summary_json)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    self.collection,
                    row_id,
                    idx,
                    created_at,
                    updated_at,
                    json.dumps(row, ensure_ascii=False),
                    self._encode_summary(row),
                ),
            )
        conn.commit()

    def _trim_limit_unlocked(self, conn, limit: Optional[int]) -> None:
        if limit is None or limit <= 0:
            return
        conn.execute(
            """
            DELETE FROM collection_items
            WHERE collection = ?
              AND id NOT IN (
                  SELECT id FROM collection_items
                  WHERE collection = ?
                  ORDER BY sort_order ASC
                  LIMIT ?
              )
            """,
            (self.collection, self.collection, int(limit)),
        )

    def read(self) -> list[dict[str, Any]]:
        ensure_data_files()
        with self.lock:
            conn = connect_db(self.db_path)
            try:
                return self._read_unlocked(conn)
            finally:
                conn.close()

    def read_summaries(self) -> list[dict[str, Any]]:
        """Read lightweight summaries without decoding multi-MB payload_json blobs."""
        if self.collection != "history":
            # Only history rows carry a summary index; other collections are small, return them whole.
            return self.read()
        ensure_data_files()
        with self.lock:
            conn = connect_db(self.db_path)
            try:
                self._migrate_legacy_json_unlocked(conn)
                missing = conn.execute(
                    """
                    SELECT id, payload_json, summary_json FROM collection_items
                    WHERE collection = ?
                      AND (summary_json IS NULL OR summary_json NOT LIKE ?)
                    """,
                    (self.collection, f'%"summarySchemaVersion": {SUMMARY_SCHEMA_VERSION}%'),
                ).fetchall()
                if missing:
                    for m in missing:
                        try:
                            parsed = json.loads(m["payload_json"])
                        except json.JSONDecodeError:
                            continue
                        if isinstance(parsed, dict):
                            summary_str = json.dumps(summarize_history_record(parsed), ensure_ascii=False)
                            conn.execute(
                                "UPDATE collection_items SET summary_json = ? WHERE collection = ? AND id = ?",
                                (summary_str, self.collection, m["id"]),
                            )
                    conn.commit()
                rows = conn.execute(
                    "SELECT summary_json FROM collection_items WHERE collection = ? ORDER BY sort_order ASC",
                    (self.collection,),
                ).fetchall()
                out: list[dict[str, Any]] = []
                for r in rows:
                    raw_sum = r["summary_json"]
                    if not raw_sum:
                        continue
                    try:
                        parsed_sum = json.loads(raw_sum)
                        if isinstance(parsed_sum, dict):
                            out.append(parsed_sum)
                    except json.JSONDecodeError:
                        continue
                return out
            finally:
                conn.close()

    def count(self) -> int:
        ensure_data_files()
        with self.lock:
            conn = connect_db(self.db_path)
            try:
                self._migrate_legacy_json_unlocked(conn)
                row = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM collection_items WHERE collection = ?",
                    (self.collection,),
                ).fetchone()
                return int(row["cnt"]) if row else 0
            finally:
                conn.close()

    def write(self, rows: list[dict[str, Any]]) -> None:
        ensure_data_files()
        with self.lock:
            conn = connect_db(self.db_path)
            try:
                self._write_unlocked(conn, rows)
            finally:
                conn.close()

    def clear(self) -> None:
        ensure_data_files()
        with self.lock:
            conn = connect_db(self.db_path)
            try:
                self._migrate_legacy_json_unlocked(conn)
                conn.execute("DELETE FROM collection_items WHERE collection = ?", (self.collection,))
                conn.commit()
            finally:
                conn.close()

    def prepend(self, item: dict[str, Any], *, prefix: str, limit: Optional[int] = None) -> dict[str, Any]:
        ensure_data_files()
        row = dict(item)
        row.setdefault("id", new_id(prefix))
        row.setdefault("createdAt", utc_now())
        row_id = str(row["id"])
        created_at = str(row["createdAt"])
        updated_at = str(row.get("updatedAt") or "") or None
        payload_str = json.dumps(row, ensure_ascii=False)
        summary_str = self._encode_summary(row)
        with self.lock:
            conn = connect_db(self.db_path)
            try:
                self._migrate_legacy_json_unlocked(conn)
                conn.execute(
                    "DELETE FROM collection_items WHERE collection = ? AND id = ?",
                    (self.collection, row_id),
                )
                min_row = conn.execute(
                    "SELECT MIN(sort_order) AS min_ord FROM collection_items WHERE collection = ?",
                    (self.collection,),
                ).fetchone()
                next_order = (int(min_row["min_ord"]) - 1) if (min_row and min_row["min_ord"] is not None) else 0
                conn.execute(
                    """
                    INSERT INTO collection_items
                        (collection, id, sort_order, created_at, updated_at, payload_json, summary_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (self.collection, row_id, next_order, created_at, updated_at, payload_str, summary_str),
                )
                self._trim_limit_unlocked(conn, limit)
                conn.commit()
            finally:
                conn.close()
        return row

    def prepend_many(self, items: list[dict[str, Any]], *, prefix: str, limit: Optional[int] = None) -> list[dict[str, Any]]:
        ensure_data_files()
        stamped: list[dict[str, Any]] = []
        now = utc_now()
        for item in items:
            row = dict(item)
            row.setdefault("id", new_id(prefix))
            row.setdefault("createdAt", now)
            stamped.append(row)
        if not stamped:
            return stamped
        with self.lock:
            conn = connect_db(self.db_path)
            try:
                self._migrate_legacy_json_unlocked(conn)
                for row in stamped:
                    conn.execute(
                        "DELETE FROM collection_items WHERE collection = ? AND id = ?",
                        (self.collection, str(row["id"])),
                    )
                min_row = conn.execute(
                    "SELECT MIN(sort_order) AS min_ord FROM collection_items WHERE collection = ?",
                    (self.collection,),
                ).fetchone()
                base_order = (int(min_row["min_ord"]) - len(stamped)) if (min_row and min_row["min_ord"] is not None) else 0
                for offset, row in enumerate(stamped):
                    row_id = str(row["id"])
                    created_at = str(row["createdAt"])
                    updated_at = str(row.get("updatedAt") or "") or None
                    conn.execute(
                        """
                        INSERT INTO collection_items
                            (collection, id, sort_order, created_at, updated_at, payload_json, summary_json)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            self.collection,
                            row_id,
                            base_order + offset,
                            created_at,
                            updated_at,
                            json.dumps(row, ensure_ascii=False),
                            self._encode_summary(row),
                        ),
                    )
                self._trim_limit_unlocked(conn, limit)
                conn.commit()
            finally:
                conn.close()
        return stamped

    def delete(self, item_id: str) -> bool:
        ensure_data_files()
        with self.lock:
            conn = connect_db(self.db_path)
            try:
                self._migrate_legacy_json_unlocked(conn)
                cur = conn.execute(
                    "DELETE FROM collection_items WHERE collection = ? AND id = ?",
                    (self.collection, item_id),
                )
                conn.commit()
                return cur.rowcount > 0
            finally:
                conn.close()

    def get(self, item_id: str) -> Optional[dict[str, Any]]:
        ensure_data_files()
        with self.lock:
            conn = connect_db(self.db_path)
            try:
                self._migrate_legacy_json_unlocked(conn)
                row = conn.execute(
                    "SELECT payload_json FROM collection_items WHERE collection = ? AND id = ?",
                    (self.collection, item_id),
                ).fetchone()
                if row is None:
                    return None
                try:
                    parsed = json.loads(row["payload_json"])
                    return dict(parsed) if isinstance(parsed, dict) else None
                except json.JSONDecodeError:
                    return None
            finally:
                conn.close()

    def update(self, item_id: str, updates: dict[str, Any]) -> Optional[dict[str, Any]]:
        ensure_data_files()
        with self.lock:
            conn = connect_db(self.db_path)
            try:
                self._migrate_legacy_json_unlocked(conn)
                row = conn.execute(
                    "SELECT payload_json FROM collection_items WHERE collection = ? AND id = ?",
                    (self.collection, item_id),
                ).fetchone()
                if row is None:
                    return None
                try:
                    merged = json.loads(row["payload_json"])
                except json.JSONDecodeError:
                    return None
                if not isinstance(merged, dict):
                    return None
                for k, v in updates.items():
                    if k != "id":
                        merged[k] = v
                now = utc_now()
                merged["updatedAt"] = now
                conn.execute(
                    """
                    UPDATE collection_items
                    SET updated_at = ?, payload_json = ?, summary_json = ?
                    WHERE collection = ? AND id = ?
                    """,
                    (
                        now,
                        json.dumps(merged, ensure_ascii=False),
                        self._encode_summary(merged),
                        self.collection,
                        item_id,
                    ),
                )
                conn.commit()
                return merged
            finally:
                conn.close()


heuristics_store = SqliteListStore("heuristics", legacy_json_path=HEURISTICS_FILE)
history_store = SqliteListStore("history", legacy_json_path=HISTORY_FILE)
feedback_store = SqliteListStore("feedback", legacy_json_path=FEEDBACK_FILE)
review_store = SqliteListStore("review_items")
