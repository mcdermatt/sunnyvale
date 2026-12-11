"""Unit and live integration tests for Phase 4 (Knowledge store, skills, MCP resources, backup/restore)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from sunnyvale.services.knowledge import SQLiteKnowledgeStore

BASE = "http://127.0.0.1:9000"


async def test_knowledge_unit_crud_and_backup(tmp_path: Path) -> None:
    db = tmp_path / "k.sqlite"
    store = SQLiteKnowledgeStore(db_path=db)

    saved = await store.save(
        "KISS-ICP LiDAR Odometry",
        "KISS-ICP uses adaptive thresholding and point-to-point ICP for robust LiDAR odometry.",
        tags=["lidar", "slam", "wheatley"],
        source_url="https://arxiv.org/abs/2209.15397",
        source_type="paper",
    )
    rid = saved["id"]

    found = await store.search("adaptive thresholding LiDAR", tags=["slam"])
    assert found["total_returned"] == 1
    assert found["records"][0]["id"] == rid

    # Backup and restore into a brand new database
    backup_file = tmp_path / "backup.json"
    assert store.backup_to_json(backup_file) == 1

    store2 = SQLiteKnowledgeStore(db_path=tmp_path / "k2.sqlite")
    assert store2.restore_from_json(backup_file) == 1
    rec2 = await store2.get(rid)
    assert rec2["title"] == "KISS-ICP LiDAR Odometry"

    # Delete requires confirm=True
    denied = await store.delete(rid, confirm=False)
    assert "error" in denied
    deleted = await store.delete(rid, confirm=True)
    assert deleted["status"] == "deleted"


@pytest.mark.integration
async def test_phase4_mcp_resources_and_prompts() -> None:
    async with streamable_http_client(f"{BASE}/mcp") as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            resources = await session.list_resources()
            uris = {str(r.uri) for r in resources.resources}
            assert "sunnyvale://instructions" in uris
            assert "sunnyvale://skills/index" in uris

            prompts = await session.list_prompts()
            pnames = {p.name for p in prompts.prompts}
            assert "sunnyvale_research_workflow" in pnames


@pytest.mark.integration
async def test_phase4_knowledge_persists_across_server_restart() -> None:
    async def call_k(name: str, args: dict) -> dict:
        async with streamable_http_client(f"{BASE}/mcp/knowledge") as (r, w):
            async with ClientSession(r, w) as s:
                await s.initialize()
                res = await s.call_tool(name, args)
                return json.loads(res.content[0].text)

    saved = await call_k(
        "knowledge_save",
        {
            "title": "Wheatley Restart Persistence Probe",
            "content": "Verified SQLite FTS5 persistence across Sunnyvale server restart.",
            "tags": ["test", "persistence"],
            "source_type": "integration_test",
        },
    )
    rid = saved["id"]

    # Restart Sunnyvale server process to prove true persistence
    subprocess.run(
        ["bash", "scripts/sunnyvale.sh", "restart"],
        check=True,
        cwd=str(Path(__file__).resolve().parents[1]),
    )

    retrieved = await call_k("knowledge_get", {"record_id": rid})
    assert retrieved["title"] == "Wheatley Restart Persistence Probe"

    searched = await call_k("knowledge_search", {"query": "Persistence Probe"})
    assert any(r["id"] == rid for r in searched["records"])

    # Clean up test record
    deleted = await call_k("knowledge_delete", {"record_id": rid, "confirm": True})
    assert deleted["status"] == "deleted"
