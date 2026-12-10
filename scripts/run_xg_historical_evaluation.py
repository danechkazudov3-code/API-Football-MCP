"""Historical xG evaluation is disabled by the approved-source policy.

StatZ is the only approved xG/xGA source for MyAnalytics Football. The former
OpenPlay research workflow is not used for production modelling or validation.
"""


def main() -> None:
    import json
    from pathlib import Path

    output = {
        "status": "SOURCE_NOT_APPROVED",
        "validation_status": "UNAVAILABLE",
        "data_provider": "DISABLED",
        "required_xg_source": "StatZ",
        "reason": (
            "The former xG evaluation used OpenPlay data, which is not the approved "
            "xG/xGA provider. No OpenPlay data was downloaded and no xG validation was performed."
        ),
    }
    Path("xg_historical_backtest_report.json").write_text(
        json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(output, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
