"""Tests for the read-only API-Football PARI availability probe."""

import json

from scripts import api_football_pari_probe as probe


def test_probe_skips_without_key(monkeypatch, capsys):
    monkeypatch.setattr(probe, "API_KEY", "")
    assert probe.main() == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "SKIPPED_KEY_NOT_CONFIGURED"


def test_probe_detects_pari_and_extracts_only_pari_quotes(monkeypatch, capsys):
    monkeypatch.setattr(probe, "API_KEY", "not-a-real-secret")
    responses = {
        "/odds/bookmakers": {
            "response": [
                {"id": 77, "name": "PARI"},
                {"id": 8, "name": "bet365"},
            ],
            "errors": [],
        },
        "/fixtures": {
            "response": [{
                "fixture": {"id": 12345},
                "teams": {
                    "home": {"name": "Espanyol"},
                    "away": {"name": "Celta"},
                },
            }],
            "errors": [],
        },
        "/odds": {
            "response": [{
                "update": "2026-12-04T10:00:00+00:00",
                "bookmakers": [
                    {
                        "id": 77,
                        "name": "PARI",
                        "bets": [{
                            "id": 1,
                            "name": "Match Winner",
                            "values": [{"value": "Home", "odd": "2.65"}],
                        }],
                    },
                    {
                        "id": 8,
                        "name": "bet365",
                        "bets": [{
                            "id": 1,
                            "name": "Match Winner",
                            "values": [{"value": "Home", "odd": "2.70"}],
                        }],
                    },
                ],
            }],
            "errors": [],
        },
    }
    calls = []

    def fake_get_json(path, params=None):
        calls.append((path, params))
        return responses[path]

    monkeypatch.setattr(probe, "get_json", fake_get_json)
    assert probe.main() == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "PARI_ODDS_FOUND"
    assert result["pari_bookmakers"] == [{"id": 77, "name": "PARI"}]
    assert len(result["pari_odds"]) == 1
    assert result["pari_odds"][0]["odds"] == "2.65"
    assert [call[0] for call in calls] == ["/odds/bookmakers", "/fixtures", "/odds"]


def test_probe_does_not_infer_pari_from_other_bookmakers(monkeypatch, capsys):
    monkeypatch.setattr(probe, "API_KEY", "not-a-real-secret")
    monkeypatch.setattr(probe, "get_json", lambda path, params=None: {
        "response": [{"id": 8, "name": "bet365"}] if path == "/odds/bookmakers" else [],
        "errors": [],
    })
    assert probe.main() == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "PARI_NOT_LISTED_BY_API_FOOTBALL"
    assert result["pari_odds"] == []


def test_probe_redacts_api_key_from_provider_error(monkeypatch):
    import pytest

    monkeypatch.setattr(probe, "API_KEY", "never-print-this-key")

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def read(self):
            return json.dumps({
                "errors": {"token": "Invalid key never-print-this-key"},
                "response": [],
            }).encode("utf-8")

    monkeypatch.setattr(probe.urllib.request, "urlopen", lambda *_args, **_kwargs: Response())
    with pytest.raises(RuntimeError) as error:
        probe.get_json("/odds/bookmakers")
    assert "never-print-this-key" not in str(error.value)
    assert "[REDACTED]" in str(error.value)
