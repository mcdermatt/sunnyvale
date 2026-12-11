"""Persistent knowledge storage backed by SQLite + FTS5 (pluggable for future vector search)."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import sqlite3
import sys
import uuid
from pathlib import Path
from typing import Any, Protocol

from sunnyvale.config import Settings, get_settings


class KnowledgeStore(Protocol):
    """Protocol allowing future semantic/vector retrieval backends alongside FTS5."""

    async def save(
        self,
        title: str,
        content: str,
        *,
        tags: list[str] | None = None,
        source_url: str | None = None,
        source_type: str | None = None,
        notes: str | None = None,
    ) -> dict[str, Any]: ...
    async def search(
        self, query: str, *, tags: list[str] | None = None, limit: int = 10
    ) -> dict[str, Any]: ...
    async def get(self, record_id: str) -> dict[str, Any]: ...
    async def list_records(
        self, *, tag: str | None = None, page: int = 1, page_size: int = 20
    ) -> dict[str, Any]: ...
    async def delete(self, record_id: str, *, confirm: bool = False) -> dict[str, Any]: ...


def _utc_now() -> str:
    return dt.datetime.now(tz=dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean_tags(tags: list[str] | None) -> list[str]:
    if not tags:
        return []
    seen: set[str] = set()
    out: list[str] = []
    for t in tags:
        cleaned = t.strip().lower()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)
    return out


class SQLiteKnowledgeStore:
    """Durable SQLite + FTS5 persistent knowledge store (strictly separate from HTTP cache)."""

    def __init__(self, db_path: Path | None = None, settings: Settings | None = None) -> None:
        cfg = settings or get_settings()
        self._db_path = db_path or cfg.knowledge_db_path
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS knowledge_records (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    content TEXT NOT NULL,
                    tags_json TEXT NOT NULL DEFAULT '[]',
                    tags_text TEXT NOT NULL DEFAULT '',
                    source_url TEXT,
                    source_type TEXT,
                    notes TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_fts USING fts5(
                    record_id UNINDEXED,
                    title,
                    content,
                    tags_text,
                    notes,
                    tokenize='porter unicode61'
                );
                """
            )

    @staticmethod
    def _row_to_dict(row: sqlite3.Row, *, include_content: bool = True) -> dict[str, Any]:
        d: dict[str, Any] = {
            "id": row["id"],
            "title": row["title"],
            "tags": json.loads(row["tags_json"] or "[]"),
            "source_url": row["source_url"],
            "source_type": row["source_type"],
            "notes": row["notes"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
        if include_content:
            d["content"] = row["content"]
        else:
            d["preview"] = (row["content"] or "")[:240]
        return {k: v for k, v in d.items() if v is not None}

    async def save(
        self,
        title: str,
        content: str,
        *,
        tags: list[str] | None = None,
        source_url: str | None = None,
        source_type: str | None = None,
        notes: str | None = None,
    ) -> dict[str, Any]:
        record_id = uuid.uuid4().hex[:12]
        now = _utc_now()
        clean = _clean_tags(tags)
        tags_json = json.dumps(clean)
        tags_text = " ".join(clean)

        def _insert() -> dict[str, Any]:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO knowledge_records
                    (id, title, content, tags_json, tags_text, source_url, source_type, notes, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        record_id,
                        title.strip(),
                        content.strip(),
                        tags_json,
                        tags_text,
                        source_url,
                        source_type,
                        notes,
                        now,
                        now,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO knowledge_fts (record_id, title, content, tags_text, notes)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (record_id, title.strip(), content.strip(), tags_text, notes or ""),
                )
            return {
                "status": "saved",
                "id": record_id,
                "title": title.strip(),
                "tags": clean,
                "source_url": source_url,
                "created_at": now,
            }

        return await asyncio.to_thread(_insert)

    async def search(
        self, query: str, *, tags: list[str] | None = None, limit: int = 10
    ) -> dict[str, Any]:
        limit = max(1, min(limit, 50))
        req_tags = set(_clean_tags(tags))
        # Sanitize FTS5 query tokens safely
        tokens = [t.strip('"') for t in query.split() if t.strip()]
        fts_query = " OR ".join(f'"{t}"' for t in tokens) if tokens else ""

        def _query() -> dict[str, Any]:
            if not fts_query:
                return {"query": query, "total_returned": 0, "records": []}
            with self._connect() as conn:
                rows = conn.execute(
                    """
                    SELECT r.*, bm25(knowledge_fts) AS rank
                    FROM knowledge_fts f
                    JOIN knowledge_records r ON r.id = f.record_id
                    WHERE knowledge_fts MATCH ?
                    ORDER BY rank
                    LIMIT ?
                    """,
                    (fts_query, limit * 3),
                ).fetchall()
            records = []
            for row in rows:
                rec = self._row_to_dict(row, include_content=False)
                if req_tags and not req_tags.issubset(set(rec.get("tags", []))):
                    continue
                rec["relevance_rank"] = round(float(row["rank"]), 4)
                records.append(rec)
                if len(records) >= limit:
                    break
            return {
                "query": query,
                "tags_filter": list(req_tags) if req_tags else None,
                "total_returned": len(records),
                "records": records,
            }

        return await asyncio.to_thread(_query)

    async def get(self, record_id: str) -> dict[str, Any]:
        def _get() -> dict[str, Any]:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT * FROM knowledge_records WHERE id = ?", (record_id.strip(),)
                ).fetchone()
            if not row:
                return {"error": f"Knowledge record '{record_id}' not found."}
            return self._row_to_dict(row, include_content=True)

        return await asyncio.to_thread(_get)

    async def list_records(
        self, *, tag: str | None = None, page: int = 1, page_size: int = 20
    ) -> dict[str, Any]:
        page = max(1, page)
        page_size = max(1, min(page_size, 50))
        offset = (page - 1) * page_size
        clean_tag = tag.strip().lower() if tag else None

        def _list() -> dict[str, Any]:
            with self._connect() as conn:
                if clean_tag:
                    rows = conn.execute(
                        """
                        SELECT * FROM knowledge_records
                        WHERE (' ' || tags_text || ' ') LIKE ?
                        ORDER BY created_at DESC
                        LIMIT ? OFFSET ?
                        """,
                        (f"% {clean_tag} %", page_size, offset),
                    ).fetchall()
                    total = conn.execute(
                        "SELECT COUNT(*) FROM knowledge_records WHERE (' ' || tags_text || ' ') LIKE ?",
                        (f"% {clean_tag} %",),
                    ).fetchone()[0]
                else:
                    rows = conn.execute(
                        "SELECT * FROM knowledge_records ORDER BY created_at DESC LIMIT ? OFFSET ?",
                        (page_size, offset),
                    ).fetchall()
                    total = conn.execute("SELECT COUNT(*) FROM knowledge_records").fetchone()[0]
            return {
                "page": page,
                "page_size": page_size,
                "total": total,
                "has_more": offset + len(rows) < total,
                "records": [self._row_to_dict(r, include_content=False) for r in rows],
            }

        return await asyncio.to_thread(_list)

    async def delete(self, record_id: str, *, confirm: bool = False) -> dict[str, Any]:
        if not confirm:
            return {
                "error": (
                    "Deletion requires explicit confirmation (confirm=true). "
                    f"Call knowledge_get('{record_id}') first to verify the record before deleting."
                )
            }

        def _delete() -> dict[str, Any]:
            with self._connect() as conn:
                cur = conn.execute("DELETE FROM knowledge_records WHERE id = ?", (record_id.strip(),))
                conn.execute("DELETE FROM knowledge_fts WHERE record_id = ?", (record_id.strip(),))
            if cur.rowcount == 0:
                return {"error": f"Knowledge record '{record_id}' not found."}
            return {"status": "deleted", "id": record_id}

        return await asyncio.to_thread(_delete)

    def backup_to_json(self, dest_path: Path) -> int:
        """Export all persistent knowledge records to a portable JSON backup file."""
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM knowledge_records ORDER BY created_at ASC").fetchall()
        records = [self._row_to_dict(r, include_content=True) for r in rows]
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        dest_path.write_text(
            json.dumps(
                {"version": 1, "exported_at": _utc_now(), "count": len(records), "records": records},
                indent=2,
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        return len(records)

    def restore_from_json(self, src_path: Path) -> int:
        """Restore knowledge records from a JSON backup file (idempotent upsert)."""
        payload = json.loads(src_path.read_text(encoding="utf-8"))
        records = payload.get("records", [])
        restored = 0
        with self._connect() as conn:
            for rec in records:
                rid = rec["id"]
                tags = _clean_tags(rec.get("tags"))
                tags_json = json.dumps(tags)
                tags_text = " ".join(tags)
                conn.execute(
                    """
                    INSERT OR REPLACE INTO knowledge_records
                    (id, title, content, tags_json, tags_text, source_url, source_type, notes, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        rid,
                        rec["title"],
                        rec["content"],
                        tags_json,
                        tags_text,
                        rec.get("source_url"),
                        rec.get("source_type"),
                        rec.get("notes"),
                        rec.get("created_at", _utc_now()),
                        rec.get("updated_at", _utc_now()),
                    ),
                )
                conn.execute("DELETE FROM knowledge_fts WHERE record_id = ?", (rid,))
                conn.execute(
                    """
                    INSERT INTO knowledge_fts (record_id, title, content, tags_text, notes)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (rid, rec["title"], rec["content"], tags_text, rec.get("notes") or ""),
                )
                restored += 1
        return restored


def _cli() -> None:
    if len(sys.argv) < 3 or sys.argv[1] not in ("backup", "restore"):
        print("Usage: python -m sunnyvale.services.knowledge {backup|restore} <path.json>")
        sys.exit(1)
    store = SQLiteKnowledgeStore()
    action, target = sys.argv[1], Path(sys.argv[2])
    if action == "backup":
        count = store.backup_to_json(target)
        print(f"Backed up {count} knowledge records to {target}")
    else:
        count = store.restore_from_json(target)
        print(f"Restored {count} knowledge records from {target}")


if __name__ == "__main__":
    _cli()
