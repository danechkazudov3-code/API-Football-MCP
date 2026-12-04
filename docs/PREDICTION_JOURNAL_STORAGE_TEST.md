# Prediction journal storage self-test

The MCP tool `run_prediction_journal_storage_test()` verifies a real database write/read round trip without creating a football prediction.

## Safety and opt-in

The tool is disabled unless the environment variable below is explicitly enabled:

```text
PREDICTION_JOURNAL_STORAGE_TESTS_ENABLED=true
```

It creates one row in the separate `journal_test_records` table. The test connection deliberately bypasses the prediction journal's normal schema initialization: it does not create or update prediction tables, indexes, or `journal_metadata`. The test table has no foreign keys to prediction snapshots or candidates, and the tool does not write to either forecast table. Consequently, these rows are not candidates for ROI, CLV, Brier score, Log Loss, or other forecast metrics.

Each successful run leaves its TEST row in the isolated table. The tool does not delete records. Do not enable the flag in production unless you explicitly intend to perform a real write against the configured database.

## Result

A successful result includes the generated record UUID, marker, payload and timestamp. The tool reads the inserted row back and compares all fields. A failed connection, write, read or comparison is returned with the failing stage.

## Automated tests

The test suite runs against a temporary SQLite database. It verifies that the tool is disabled by default, that an opted-in round trip succeeds without invoking prediction-schema initialization, and that prediction journal counters remain unchanged. These tests do not write to Neon.
