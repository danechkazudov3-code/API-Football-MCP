import asyncio

from tools.prediction_journal import (
    add_prediction_odds,
    get_prediction_journal_status,
    list_prediction_journal,
    record_scan_reports,
    settle_prediction_candidate,
)


def _sample_report():
    return {
        "fixture": {
            "id": 12345,
            "date": "2026-11-20T19:00:00+00:00",
            "league": {"id": 140, "name": "La Liga", "season": 2026},
            "teams": {
                "home": {"name": "Athletic Club"},
                "away": {"name": "Espanyol"},
            },
        },
        "model": "experimental_poisson_baseline_v2",
        "model_validated": False,
        "candidates": [
            {
                "market": "1X2",
                "selection": "Home win",
                "model_probability": 0.52,
                "fair_odds": 1.923,
                "odds": 2.05,
                "bookmaker": "ExampleBook",
                "status": "LEAN",
            },
            {
                "market": "Total goals 2.5",
                "selection": "Under 2.5",
                "model_probability": 0.55,
                "fair_odds": 1.818,
                "odds": None,
                "status": "INSUFFICIENT_DATA",
            },
        ],
    }


def test_journal_is_explicitly_disabled_without_persistent_path(monkeypatch):
    monkeypatch.delenv("PREDICTION_JOURNAL_DB_PATH", raising=False)
    result = record_scan_reports([_sample_report()])
    assert result["enabled"] is False
    assert result["recorded"] == 0


def test_journal_records_immutable_snapshot_candidates_and_odds(tmp_path, monkeypatch):
    db_path = tmp_path / "journal.sqlite3"
    monkeypatch.setenv("PREDICTION_JOURNAL_DB_PATH", str(db_path))

    result = record_scan_reports([_sample_report()], data_source="test-provider")
    assert result["enabled"] is True
    assert result["recorded"] == 1

    status = asyncio.run(get_prediction_journal_status())
    assert status["snapshots"] == 1
    assert status["candidates"] == 2
    assert status["odds_observations"] == 1
    rows = asyncio.run(list_prediction_journal(limit=10))
    assert rows["success"] is True
    assert rows["count"] == 2

    priced = next(item for item in rows["items"] if item["selection"] == "Home win")
    assert priced["fixture_id"] == "12345"
    assert priced["home_team"] == "Athletic Club"
    assert priced["model_validated"] == 0
    assert priced["initial_odds"] == 2.05
    assert priced["bookmaker"] == "ExampleBook"

    unpriced = next(item for item in rows["items"] if item["selection"] == "Under 2.5")
    assert unpriced["initial_odds"] is None
    assert unpriced["fair_odds"] == 1.818

    observation = asyncio.run(add_prediction_odds(
        candidate_id=unpriced["candidate_id"],
        bookmaker="TestBookmaker",
        odds=1.91,
        source="manual",
        captured_at="2026-11-09T20:00:00+00:00",
    ))
    assert observation["success"] is True

    settled = asyncio.run(settle_prediction_candidate(
        candidate_id=unpriced["candidate_id"],
        outcome="won",
        actual_score="0-0",
        settled_at="2026-11-20T21:00:00+00:00",
    ))
    assert settled["success"] is True

    refreshed = asyncio.run(list_prediction_journal(
        limit=10, status="INSUFFICIENT_DATA"
    ))
    item = next(x for x in refreshed["items"] if x["candidate_id"] == unpriced["candidate_id"])
    assert item["outcome"] == "won"
    assert item["actual_score"] == "0-0"


def test_journal_rejects_invalid_odds_and_outcomes(tmp_path, monkeypatch):
    monkeypatch.setenv("PREDICTION_JOURNAL_DB_PATH", str(tmp_path / "journal.sqlite3"))
    record_scan_reports([_sample_report()])
    rows = asyncio.run(list_prediction_journal(limit=10))
    candidate_id = rows["items"][0]["candidate_id"]

    bad_odds = asyncio.run(add_prediction_odds(candidate_id, "TestBookmaker", 1.0))
    assert bad_odds["success"] is False
    bad_outcome = asyncio.run(settle_prediction_candidate(candidate_id, "maybe"))
    assert bad_outcome["success"] is False


def test_postgres_backend_is_selected_and_status_is_readable(monkeypatch):
    import sys
    import types

    monkeypatch.delenv("PREDICTION_JOURNAL_DB_PATH", raising=False)
    monkeypatch.setenv("PREDICTION_JOURNAL_DATABASE_URL", "postgresql://test/test")

    class Cursor:
        def __init__(self, row=None):
            self.row = row
            self.rowcount = 1

        def fetchone(self):
            return self.row

        def fetchall(self):
            return []

    class FakeConnection:
        def __init__(self):
            self.closed = False
            self.statements = []

        def execute(self, sql, params=()):
            self.statements.append(sql)
            if "COUNT(*)" in sql:
                return Cursor({"count": 0})
            return Cursor()

        def commit(self):
            pass

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def close(self):
            self.closed = True

    fake_connection = FakeConnection()
    fake_psycopg = types.ModuleType("psycopg")
    fake_psycopg.Error = Exception
    fake_psycopg.connect = lambda *args, **kwargs: fake_connection
    fake_rows = types.ModuleType("psycopg.rows")
    fake_rows.dict_row = object()
    monkeypatch.setitem(sys.modules, "psycopg", fake_psycopg)
    monkeypatch.setitem(sys.modules, "psycopg.rows", fake_rows)

    status = asyncio.run(get_prediction_journal_status())
    assert status["success"] is True
    assert status["backend"] == "postgres"
    assert status["snapshots"] == 0
    assert status["candidates"] == 0
    assert status["odds_observations"] == 0
    assert any("CREATE TABLE IF NOT EXISTS prediction_snapshots" in sql for sql in fake_connection.statements)



def test_journal_status_reports_connection_failure_without_exposing_credentials(monkeypatch):
    import asyncio
    import tools.prediction_journal as journal

    monkeypatch.setenv(
        "PREDICTION_JOURNAL_DATABASE_URL",
        "postgresql://user:secret@example.invalid/database",
    )

    def fail_connection():
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(journal, "_connect", fail_connection)
    result = asyncio.run(journal.get_prediction_journal_status())

    assert result["success"] is False
    assert result["enabled"] is True
    assert result["backend"] == "postgres"
    assert result["reason"] == "Journal storage unavailable: database unavailable"
    assert "secret" not in str(result)


def test_journal_preserves_provider_odds_observation_timestamps(tmp_path, monkeypatch):
    import sqlite3

    db_path = tmp_path / "journal-timestamps.sqlite3"
    monkeypatch.setenv("PREDICTION_JOURNAL_DB_PATH", str(db_path))
    report = _sample_report()
    report["candidates"][0].update({
        "odds_source": "The Odds API",
        "odds_observed_at": "2026-11-20T18:59:30+00:00",
        "provider_updated_at": "2026-11-20T18:58:00+00:00",
    })

    result = record_scan_reports([report])
    assert result["enabled"] is True
    assert result["recorded"] == 1
    with sqlite3.connect(db_path) as connection:
        candidate_times = connection.execute(
            "SELECT odds_observed_at, provider_updated_at FROM prediction_candidates"
        ).fetchone()
        history_times = connection.execute(
            "SELECT captured_at, provider_updated_at FROM prediction_odds_history"
        ).fetchone()
    assert candidate_times == (
        "2026-11-20T18:59:30+00:00",
        "2026-11-20T18:58:00+00:00",
    )
    assert history_times == (
        "2026-11-20T18:59:30+00:00",
        "2026-11-20T18:58:00+00:00",
    )



def test_automatic_scan_idempotency_prevents_duplicate_snapshots(tmp_path, monkeypatch):
    monkeypatch.setenv("PREDICTION_JOURNAL_DB_PATH", str(tmp_path / "idempotent.sqlite3"))
    report = _sample_report()

    first = record_scan_reports(
        [report], data_source="daily-test", idempotency_key="daily:2026-12-08:2026-12-09"
    )
    second = record_scan_reports(
        [report], data_source="daily-test", idempotency_key="daily:2026-12-08:2026-12-09"
    )

    assert first["enabled"] is True
    assert first["recorded"] == 1
    assert second["enabled"] is True
    assert second["recorded"] == 0
    assert second["duplicate"] is True

    status = asyncio.run(get_prediction_journal_status())
    assert status["snapshots"] == 1
    assert status["candidates"] == 2
    assert status["odds_observations"] == 1
