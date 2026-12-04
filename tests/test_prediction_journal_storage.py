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
