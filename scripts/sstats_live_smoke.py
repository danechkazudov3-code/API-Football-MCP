"""One-shot, read-only SStats Pari API smoke check for GitHub Actions.

This intentionally prints only response shape and redacted samples. It does not
write to the prediction journal or submit any data to the provider.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

BASE = "https://api.sstats.net"
API_KEY = os.getenv("SSTATS_API_KEY", "").strip()
SENSITIVE = {"apikey", "api_key", "token", "access_token", "authorization", "secret"}


def redact(value):
    if isinstance(value, dict):
        return {
            key: "[REDACTED]" if str(key).casefold().replace("-", "").replace("_", "") in {
                "apikey", "token", "accesstoken", "authorization", "secret"
            } else redact(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact(item) for item in value[:3]]
    if isinstance(value, str) and API_KEY:
        return value.replace(API_KEY, "[REDACTED]")
    return value


def shape(value):
    if isinstance(value, dict):
        return {"type": "object", "keys": sorted(map(str, value.keys()))[:80]}
    if isinstance(value, list):
        return {"type": "array", "length": len(value), "first_items": [shape(x) for x in value[:2]]}
    return {"type": type(value).__name__}


def get_json(path):
    params = {}
    if API_KEY:
        params["apikey"] = API_KEY
    url = BASE + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    request = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "MyAnalytics-SStats-Smoke/1.0"})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            status = response.status
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"{path}: HTTP {exc.code}") from None
    except (urllib.error.URLError, TimeoutError):
        raise RuntimeError(f"{path}: connection failed or timed out") from None
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise RuntimeError(f"{path}: response was not valid UTF-8 JSON") from None
    if status != 200:
        raise RuntimeError(f"{path}: unexpected HTTP {status}")
    if isinstance(payload, dict) and str(payload.get("status", "")).casefold() in {"error", "failed", "fail"}:
        raise RuntimeError(f"{path}: provider returned an API error")
    print(json.dumps({
        "endpoint": path,
        "http_status": status,
        "payload_shape": shape(payload),
        "redacted_sample": redact(payload),
    }, ensure_ascii=False))
    return payload


def main():
    countries = get_json("/pari/countries")
    market_types = get_json("/pari/odds/market-types")
    if countries is None or market_types is None:
        return 1
    print("SStats Pari read-only live smoke check: PASS (HTTP + JSON only; market semantics not yet certified)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
