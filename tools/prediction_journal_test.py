"""Isolated storage self-test for the prediction journal.

Test records live in their own table and are never forecast candidates.
The MCP tool is opt-in via PREDICTION_JOURNAL_STORAGE_TESTS_ENABLED=true.
"""
from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timezone
from typing import Any

from server import mcp
from tools.prediction_journal import _connect, _configured, _storage_errors


@mcp.tool()
async def run_prediction_journal_storage_test() -> dict[str, Any]:
    """Write and read back one TEST record in an isolated journal table.

    Requires PREDICTION_JOURNAL_STORAGE_TESTS_ENABLED=true. Does not create
    snapshots or candidates and does not delete the test record.
    """
    enabled = os.environ.get("PREDICTION_JOURNAL_STORAGE_TESTS_ENABLED", "").strip().lower()
    if enabled not in {"1", "true", "yes"}:
        return {
            "success": False,
            "skipped": True,
            "reason": "Set PREDICTION_JOURNAL_STORAGE_TESTS_ENABLED=true to explicitly enable this test.",
        }
    if not _configured():
        return {"success": False, "reason": "Prediction journal database is not configured."}

    try:
        connection = _connect()
    except _storage_errors() as exc:
        return {"success": False, "stage": "connect", "error": str(exc)}
    if connection is None:
        return {"success": False, "stage": "connect", "error": "Prediction journal database is unavailable."}

    record_id = str(uuid.uuid4())
    created_at = datetime.now(timezone.utc).isoformat()
    payload = {"marker": "TEST", "purpose": "journal_storage_roundtrip"}
    payload_json = json.dumps(payload, sort_keys=True, separators=(",", ":"))

    try:
        with connection:
            connection.execute(
                """CREATE TABLE IF NOT EXISTS journal_test_records (
                    id TEXT PRIMARY KEY,
                    marker TEXT NOT NULL CHECK (marker = 'TEST'),
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )"""
            )
            connection.execute(
                """INSERT INTO journal_test_records (id, marker, payload_json, created_at)
                   VALUES (?, ?, ?, ?)""",
                (record_id, "TEST", payload_json, created_at),
            )
            row = connection.execute(
                "SELECT id, marker, payload_json, created_at FROM journal_test_records WHERE id = ?",
                (record_id,),
            ).fetchone()

        if row is None:
            return {"success": False, "stage": "readback", "record_id": record_id, "error": "Inserted row was not found."}
        actual = dict(row)
        verified = (
            actual.get("id") == record_id
            and actual.get("marker") == "TEST"
            and actual.get("payload_json") == payload_json
            and actual.get("created_at") == created_at
            and json.loads(actual["payload_json"]) == payload
        )
        return {
            "success": verified,
            "stage": "verified" if verified else "comparison",
            "record_id": record_id,
            "marker": actual.get("marker"),
            "payload": json.loads(actual["payload_json"]),
            "created_at": actual.get("created_at"),
            "note": "Stored in journal_test_records only; no prediction snapshots or candidates were created.",
        }
    except _storage_errors() as exc:
        return {"success": False, "stage": "write_or_readback", "record_id": record_id, "error": str(exc)}
    finally:
        connection.close()
