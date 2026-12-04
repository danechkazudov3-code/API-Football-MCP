import asyncio

from tools.prediction_journal import get_prediction_journal_status
from tools.prediction_journal_test import run_prediction_journal_storage_test


def test_storage_self_test_requires_explicit_opt_in(monkeypatch, tmp_path):
    monkeypatch.setenv("PREDICTION_JOURNAL_DB_PATH", str(tmp_path / "journal.sqlite3"))
    monkeypatch.delenv("PREDICTION_JOURNAL_STORAGE_TESTS_ENABLED", raising=False)

    result = asyncio.run(run_prediction_journal_storage_test())

    assert result["success"] is False
    assert result["skipped"] is True


def test_storage_self_test_round_trip_is_isolated_from_prediction_metrics(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("PREDICTION_JOURNAL_DB_PATH", str(tmp_path / "journal.sqlite3"))
    monkeypatch.setenv("PREDICTION_JOURNAL_STORAGE_TESTS_ENABLED", "true")

    before = asyncio.run(get_prediction_journal_status())

    # Fail the test if its connection path tries to initialize or mutate the
    # prediction schema/metadata. The normal status calls remain outside this
    # guard because they intentionally initialize the journal.
    with monkeypatch.context() as guarded:
        def unexpected_initialization(*args, **kwargs):
            raise AssertionError(
                "Storage self-test must not initialize prediction journal tables."
            )

        guarded.setattr(
            "tools.prediction_journal._initialize", unexpected_initialization
        )
        result = asyncio.run(run_prediction_journal_storage_test())

    after = asyncio.run(get_prediction_journal_status())

    assert result["success"] is True
    assert result["marker"] == "TEST"
    assert result["payload"]["purpose"] == "journal_storage_roundtrip"
    assert result["record_id"]
    assert before["snapshots"] == after["snapshots"] == 0
    assert before["candidates"] == after["candidates"] == 0
    assert before["odds_observations"] == after["odds_observations"] == 0



def test_postgres_storage_self_test_round_trip_is_isolated(monkeypatch):
    import os
    import pytest

    database_url = os.environ.get("PREDICTION_JOURNAL_TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("Ephemeral PostgreSQL test database is not configured.")

    monkeypatch.setenv("PREDICTION_JOURNAL_DATABASE_URL", database_url)
    monkeypatch.delenv("PREDICTION_JOURNAL_DB_PATH", raising=False)
    monkeypatch.setenv("PREDICTION_JOURNAL_STORAGE_TESTS_ENABLED", "true")

    before = asyncio.run(get_prediction_journal_status())
    assert before["backend"] == "postgres"

    # The self-test must use its isolated connection and must not invoke the
    # normal journal initializer or touch prediction snapshots/candidates.
    with monkeypatch.context() as guarded:
        def unexpected_initialization(*args, **kwargs):
            raise AssertionError(
                "PostgreSQL storage self-test must not initialize journal tables."
            )

        guarded.setattr(
            "tools.prediction_journal._initialize", unexpected_initialization
        )
        result = asyncio.run(run_prediction_journal_storage_test())

    after = asyncio.run(get_prediction_journal_status())

    import psycopg
    with psycopg.connect(database_url) as connection:
        test_rows = connection.execute(
            "SELECT COUNT(*) FROM journal_test_records WHERE id = %s AND marker = 'TEST'",
            (result["record_id"],),
        ).fetchone()[0]

    assert result["success"] is True
    assert result["stage"] == "verified"
    assert result["marker"] == "TEST"
    assert result["payload"]["purpose"] == "journal_storage_roundtrip"
    assert test_rows == 1
    assert before["snapshots"] == after["snapshots"] == 0
    assert before["candidates"] == after["candidates"] == 0
    assert before["odds_observations"] == after["odds_observations"] == 0
