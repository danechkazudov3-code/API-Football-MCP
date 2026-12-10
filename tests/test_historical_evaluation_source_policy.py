import asyncio
import json

from scripts.run_historical_evaluation import main as historical_main
from scripts.run_xg_historical_evaluation import main as xg_main


def test_results_backtest_script_writes_disabled_report_without_provider_data(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    asyncio.run(historical_main())
    report = json.loads((tmp_path / "historical_backtest_report.json").read_text())
    assert report["status"] == "SOURCE_NOT_APPROVED"
    assert report["validation_status"] == "UNAVAILABLE"
    assert report["required_results_source"] == "Sportradar"
    assert report["required_xg_source"] == "StatZ"


def test_xg_backtest_script_writes_disabled_report_without_openplay(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    asyncio.run(xg_main())
    report = json.loads((tmp_path / "xg_historical_backtest_report.json").read_text())
    assert report["status"] == "SOURCE_NOT_APPROVED"
    assert report["validation_status"] == "UNAVAILABLE"
    assert report["required_xg_source"] == "StatZ"
