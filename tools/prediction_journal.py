"""Persistent, auditable journal for pre-match forecast snapshots.

Set PREDICTION_JOURNAL_DATABASE_URL to a managed PostgreSQL database for
production. PREDICTION_JOURNAL_DB_PATH is intended only for local development;
Render's default filesystem is ephemeral.
"""
from __future__ import annotations

import json
import math
import os
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from server import mcp


SCHEMA_VERSION = 1
MODEL_VALIDATION_DEFAULT = False


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _db_path() -> str | None:
    value = os.environ.get("PREDICTION_JOURNAL_DB_PATH", "").strip()
    return value or None


def _database_url() -> str | None:
    return (
        os.environ.get("PREDICTION_JOURNAL_DATABASE_URL", "").strip()
        or os.environ.get("DATABASE_URL", "").strip()
        or None
    )


class _JournalConnection:
    """Small adapter that keeps journal SQL compatible across SQLite/Postgres."""

    def __init__(self, connection: Any, backend: str):
        self.connection = connection
        self.backend = backend

    def execute(self, sql: str, params: tuple | list = ()):
        if self.backend == "postgres":
            sql = sql.replace("?", "%s")
        return self.connection.execute(sql, params)

    def __enter__(self):
        self.connection.__enter__()
        return self

    def __exit__(self, exc_type, exc, tb):
        return self.connection.__exit__(exc_type, exc, tb)

    def close(self):
        self.connection.close()


def _connect() -> _JournalConnection | None:
    database_url = _database_url()
    if database_url:
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as exc:
            raise RuntimeError("PostgreSQL journal configured but psycopg is not installed.") from exc
        connection = psycopg.connect(database_url, connect_timeout=10, row_factory=dict_row)
        wrapped = _JournalConnection(connection, "postgres")
        _initialize(wrapped)
        return wrapped

    path = _db_path()
    if not path:
        return None
    expanded = Path(path).expanduser()
    expanded.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(str(expanded), timeout=15)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA busy_timeout = 15000")
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA journal_mode = WAL")
    wrapped = _JournalConnection(connection, "sqlite")
    _initialize(wrapped)
    return wrapped


def _initialize(connection: _JournalConnection) -> None:
    schema = [
        """CREATE TABLE IF NOT EXISTS prediction_snapshots (
            id TEXT PRIMARY KEY, captured_at TEXT NOT NULL, mode TEXT NOT NULL,
            data_source TEXT, fixture_id TEXT, league_id TEXT, league_name TEXT,
            season INTEGER, kickoff_at TEXT, home_team TEXT, away_team TEXT,
            model_version TEXT, model_validated INTEGER NOT NULL DEFAULT 0,
            payload_json TEXT NOT NULL)""",
        """CREATE INDEX IF NOT EXISTS idx_prediction_snapshots_fixture
            ON prediction_snapshots(fixture_id, captured_at)""",
        """CREATE TABLE IF NOT EXISTS prediction_candidates (
            id TEXT PRIMARY KEY, snapshot_id TEXT NOT NULL REFERENCES prediction_snapshots(id),
            market TEXT, selection TEXT, model_probability REAL, fair_odds REAL,
            status TEXT, bookmaker TEXT, initial_odds REAL, odds_source TEXT,
            odds_observed_at TEXT, provider_updated_at TEXT, outcome TEXT,
            actual_score TEXT, settled_at TEXT)""",
        """CREATE INDEX IF NOT EXISTS idx_prediction_candidates_status
            ON prediction_candidates(status)""",
        """CREATE INDEX IF NOT EXISTS idx_prediction_candidates_snapshot
            ON prediction_candidates(snapshot_id)""",
        """CREATE TABLE IF NOT EXISTS prediction_odds_history (
            id TEXT PRIMARY KEY, candidate_id TEXT NOT NULL REFERENCES prediction_candidates(id),
            bookmaker TEXT NOT NULL, decimal_odds REAL NOT NULL, source TEXT NOT NULL,
            captured_at TEXT NOT NULL, provider_updated_at TEXT)""",
        """CREATE INDEX IF NOT EXISTS idx_prediction_odds_candidate
            ON prediction_odds_history(candidate_id, captured_at)""",
        """CREATE TABLE IF NOT EXISTS journal_metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)""",
    ]
    for statement in schema:
        connection.execute(statement)
    if connection.backend == "postgres":
        connection.execute(
            """INSERT INTO journal_metadata(key, value) VALUES ('schema_version', '1')
               ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value"""
        )
    else:
        connection.execute(
            "INSERT OR REPLACE INTO journal_metadata(key, value) VALUES ('schema_version', '1')"
        )
    connection.connection.commit()


def _storage_errors() -> tuple[type[BaseException], ...]:
    errors: tuple[type[BaseException], ...] = (OSError, sqlite3.Error, RuntimeError)
    try:
        import psycopg
        errors += (psycopg.Error,)
    except ImportError:
        pass
    return errors


def _configured() -> bool:
    return bool(_database_url() or _db_path())


def _scalar(row: Any) -> Any:
    if isinstance(row, dict):
        return next(iter(row.values()))
    return row[0]


def _float_or_none(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and abs(number) != float("inf") else None


def _team_name(team: Any) -> str | None:
    if isinstance(team, dict):
        return team.get("name") or team.get("home_name") or team.get("away_name")
    return team if isinstance(team, str) else None


def record_scan_reports(
    reports: list[dict[str, Any]],
    *,
    data_source: str | None = None,
    mode: str = "PREMATCH",
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """Append every match/candidate from a scan as an immutable forecast snapshot."""
    if not _configured():
        return {
            "enabled": False, "recorded": 0,
            "reason": "PREDICTION_JOURNAL_DATABASE_URL, DATABASE_URL or PREDICTION_JOURNAL_DB_PATH is not configured; no persistent journal writes occurred.",
        }
    try:
        connection = _connect()
    except _storage_errors() as exc:
        return {"enabled": False, "recorded": 0, "reason": f"Journal storage unavailable: {exc}"}
    if connection is None:
        return {"enabled": False, "recorded": 0, "reason": "Journal database is not configured."}
    captured_at = _utc_now()
    recorded = 0
    try:
        with connection:
            if idempotency_key is not None:
                normalized_key = str(idempotency_key).strip()
                if not normalized_key:
                    return {"enabled": True, "recorded": 0, "reason": "idempotency_key cannot be blank."}
                if len(normalized_key) > 160:
                    return {"enabled": True, "recorded": 0, "reason": "idempotency_key cannot exceed 160 characters."}
                cursor = connection.execute(
                    "INSERT INTO journal_metadata(key, value) VALUES (?, ?) ON CONFLICT(key) DO NOTHING",
                    (f"auto_scan:{normalized_key}", captured_at),
                )
                if cursor.rowcount == 0:
                    return {
                        "enabled": True, "recorded": 0, "duplicate": True,
                        "idempotency_key": normalized_key,
                        "reason": "This automatic collection run was already recorded.",
                    }
            for report in reports:
                fixture = report.get("fixture") or {}
                teams = fixture.get("teams") or {}
                league = fixture.get("league") or {}
                home = teams.get("home") or teams.get("home_name")
                away = teams.get("away") or teams.get("away_name")
                forecast = report.get("forecast") or {}
                model_version = (
                    report.get("model") or forecast.get("model")
                    or report.get("model_version") or "unknown"
                )
                snapshot_id = str(uuid.uuid4())
                connection.execute(
                    """INSERT INTO prediction_snapshots
                    (id,captured_at,mode,data_source,fixture_id,league_id,league_name,
                     season,kickoff_at,home_team,away_team,model_version,model_validated,payload_json)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        snapshot_id, captured_at, mode,
                        data_source or report.get("data_source") or "unknown",
                        str(fixture.get("id")) if fixture.get("id") is not None else None,
                        str(league.get("id")) if league.get("id") is not None else None,
                        league.get("name"),
                        league.get("season") if isinstance(league.get("season"), int) else None,
                        fixture.get("date"),
                        _team_name(home), _team_name(away), str(model_version),
                        int(bool(report.get("model_validated", forecast.get("validated", False)))),
                        json.dumps(report, ensure_ascii=False, separators=(",", ":"), default=str),
                    ),
                )
                candidates = (
                    report.get("candidates")
                    or report.get("forecast_candidates")
                    or forecast.get("candidates")
                    or []
                )
                for candidate in candidates:
                    candidate_id = str(uuid.uuid4())
                    odds = _float_or_none(candidate.get("odds"))
                    bookmaker = candidate.get("bookmaker")
                    odds_source = candidate.get("odds_source") or report.get("odds_source")
                    observed_at = (candidate.get("odds_observed_at") or captured_at) if odds is not None else None
                    connection.execute(
                        """INSERT INTO prediction_candidates
                        (id,snapshot_id,market,selection,model_probability,fair_odds,status,
                         bookmaker,initial_odds,odds_source,odds_observed_at,provider_updated_at)
                        VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (
                            candidate_id, snapshot_id, candidate.get("market"),
                            candidate.get("selection"),
                            _float_or_none(candidate.get("model_probability")),
                            _float_or_none(candidate.get("fair_odds")),
                            candidate.get("status"), bookmaker, odds, odds_source,
                            observed_at, candidate.get("provider_updated_at"),
                        ),
                    )
                    if odds is not None and odds > 1.0 and bookmaker:
                        connection.execute(
                            """INSERT INTO prediction_odds_history
                            (id,candidate_id,bookmaker,decimal_odds,source,captured_at,provider_updated_at)
                            VALUES (?,?,?,?,?,?,?)""",
                            (
                                str(uuid.uuid4()), candidate_id, str(bookmaker), odds,
                                str(odds_source or "scan_observation"), observed_at or captured_at,
                                candidate.get("provider_updated_at"),
                            ),
                        )
                recorded += 1
        return {"enabled": True, "recorded": recorded, "captured_at": captured_at}
    except _storage_errors() as exc:
        return {"enabled": False, "recorded": 0, "reason": f"Journal write failed: {exc}"}
    finally:
        connection.close()


@mcp.tool()
async def get_prediction_journal_status() -> dict[str, Any]:
    """Report whether the prediction journal is configured and how many records it contains."""
    if not _configured():
        return {
            "success": True, "enabled": False, "durability": "NOT_CONFIGURED",
            "reason": "Configure PREDICTION_JOURNAL_DATABASE_URL (managed PostgreSQL) or PREDICTION_JOURNAL_DB_PATH (SQLite).",
        }
    try:
        connection = _connect()
    except _storage_errors() as exc:
        return {
            "success": False,
            "enabled": True,
            "backend": "postgres" if _database_url() else "sqlite",
            "reason": f"Journal storage unavailable: {exc}",
        }
    if connection is None:
        return {"success": False, "enabled": False, "reason": "Journal database is unavailable."}
    try:
        snapshots = _scalar(connection.execute("SELECT COUNT(*) FROM prediction_snapshots").fetchone())
        candidates = _scalar(connection.execute("SELECT COUNT(*) FROM prediction_candidates").fetchone())
        odds = _scalar(connection.execute("SELECT COUNT(*) FROM prediction_odds_history").fetchone())
        backend = "postgres" if _database_url() else "sqlite"
        durability = "MANAGED_DATABASE_CONFIGURED_NOT_VERIFIED" if backend == "postgres" else "PATH_CONFIGURED_NOT_VERIFIED"
        return {
            "success": True, "enabled": True, "backend": backend, "durability": durability,
            "database_path": _db_path() if backend == "sqlite" else None, "snapshots": snapshots,
            "candidates": candidates, "odds_observations": odds,
            "note": "Configuration is not proof of backup/retention; verify the provider's persistence and backup policy.",
        }
    finally:
        connection.close()


@mcp.tool()
async def list_prediction_journal(
    limit: int = 50,
    fixture_id: str | None = None,
    status: str | None = None,
) -> dict[str, Any]:
    """List recent immutable forecast candidates, optionally filtered by fixture or status."""
    if not 1 <= limit <= 200:
        return {"success": False, "error": "limit must be between 1 and 200."}
    connection = _connect()
    if connection is None:
        return {"success": False, "enabled": False, "error": "Prediction journal is not configured."}
    try:
        clauses, params = [], []
        if fixture_id:
            clauses.append("s.fixture_id = ?")
            params.append(str(fixture_id))
        if status:
            clauses.append("c.status = ?")
            params.append(status.upper())
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        rows = connection.execute(
            f"""SELECT c.id AS candidate_id,c.market,c.selection,c.model_probability,
                       c.fair_odds,c.status,c.bookmaker,c.initial_odds,c.outcome,
                       c.actual_score,c.settled_at,s.id AS snapshot_id,s.captured_at,
                       s.mode,s.data_source,s.fixture_id,s.league_name,s.kickoff_at,
                       s.home_team,s.away_team,s.model_version,s.model_validated
                FROM prediction_candidates c
                JOIN prediction_snapshots s ON s.id = c.snapshot_id
                {where}
                ORDER BY s.captured_at DESC LIMIT ?""",
            (*params, limit),
        ).fetchall()
        return {"success": True, "count": len(rows), "items": [dict(row) for row in rows]}
    finally:
        connection.close()


@mcp.tool()
async def add_prediction_odds(
    candidate_id: str,
    bookmaker: str,
    odds: float,
    source: str = "manual",
    captured_at: str | None = None,
    provider_updated_at: str | None = None,
) -> dict[str, Any]:
    """Append a timestamped bookmaker price to an existing forecast candidate."""
    if not candidate_id.strip() or not bookmaker.strip() or not source.strip():
        return {"success": False, "error": "candidate_id, bookmaker and source are required."}
    if not math.isfinite(odds) or odds <= 1.0:
        return {"success": False, "error": "Decimal odds must be a finite number greater than 1.0."}
    timestamp = captured_at or _utc_now()
    try:
        datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        if provider_updated_at:
            datetime.fromisoformat(provider_updated_at.replace("Z", "+00:00"))
    except ValueError:
        return {"success": False, "error": "Timestamps must be ISO-8601."}
    connection = _connect()
    if connection is None:
        return {"success": False, "enabled": False, "error": "Prediction journal is not configured."}
    try:
        exists = connection.execute(
            "SELECT 1 FROM prediction_candidates WHERE id = ?", (candidate_id,)
        ).fetchone()
        if not exists:
            return {"success": False, "error": "candidate_id was not found."}
        observation_id = str(uuid.uuid4())
        with connection:
            connection.execute(
                """INSERT INTO prediction_odds_history
                (id,candidate_id,bookmaker,decimal_odds,source,captured_at,provider_updated_at)
                VALUES (?,?,?,?,?,?,?)""",
                (observation_id, candidate_id, bookmaker, float(odds), source,
                 timestamp, provider_updated_at),
            )
        return {"success": True, "observation_id": observation_id, "captured_at": timestamp}
    finally:
        connection.close()


@mcp.tool()
async def settle_prediction_candidate(
    candidate_id: str,
    outcome: str,
    actual_score: str | None = None,
    settled_at: str | None = None,
) -> dict[str, Any]:
    """Settle a logged selection as won, lost, push or void for later performance analysis."""
    normalized = outcome.strip().lower()
    if normalized not in {"won", "lost", "push", "void"}:
        return {"success": False, "error": "outcome must be won, lost, push or void."}
    timestamp = settled_at or _utc_now()
    try:
        datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    except ValueError:
        return {"success": False, "error": "settled_at must be ISO-8601."}
    connection = _connect()
    if connection is None:
        return {"success": False, "enabled": False, "error": "Prediction journal is not configured."}
    try:
        with connection:
            cursor = connection.execute(
                """UPDATE prediction_candidates
                   SET outcome=?,actual_score=?,settled_at=?
                   WHERE id=?""",
                (normalized, actual_score, timestamp, candidate_id),
            )
        if cursor.rowcount == 0:
            return {"success": False, "error": "candidate_id was not found."}
        return {"success": True, "candidate_id": candidate_id, "outcome": normalized, "settled_at": timestamp}
    finally:
        connection.close()
