"""Quarter-hour solar production poller and `solar_readings` table (#179)."""

import io
import json
import sqlite3
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta

import pytest

from awair import db, solar_production

NOW = datetime(2026, 12, 23, 17, 0, tzinfo=UTC)


def test_poll_seconds_reads_env_and_defaults_to_source_interval(monkeypatch):
    monkeypatch.delenv("AWAIR_SOLAR_POLL_SECONDS", raising=False)
    assert solar_production.poll_seconds() == solar_production.SOURCE_INTERVAL_SECONDS
    monkeypatch.setenv("AWAIR_SOLAR_POLL_SECONDS", "300")
    assert solar_production.poll_seconds() == 300


def test_series_url_appends_utc_since_and_preserves_existing_query():
    base = "http://127.0.0.1:8098/api/solar/series?site=3064126"
    built = solar_production.series_url(base, NOW)
    assert "site=3064126" in built
    assert "since=2026-12-23T17%3A00%3A00%2B00%3A00" in built


def test_make_fetch_calls_urlopen_with_since_and_decodes_body(monkeypatch):
    captured = {}

    class FakeResp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_urlopen(url, timeout=None):
        captured["url"] = url
        captured["timeout"] = timeout
        return FakeResp(b'{"readings": []}')

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    fetch = solar_production.make_fetch("http://127.0.0.1:8098/api/solar/series")
    assert fetch(NOW) == '{"readings": []}'
    assert "since=" in captured["url"]
    assert captured["timeout"] == solar_production.FETCH_TIMEOUT_SECONDS


@pytest.mark.parametrize(
    "body",
    [
        json.dumps(
            [{"ts": "2026-12-23T16:45:00+00:00", "watts": 2450.5, "status": "ok"}]
        ),
        json.dumps(
            {
                "readings": [
                    {"ts": "2026-12-23T16:45:00Z", "watts": 2450.5, "status": "ok"}
                ]
            }
        ),
        json.dumps(
            {
                "series": [
                    {"measurementTime": "2026-12-23T11:45:00-05:00", "watts": 2450.5}
                ]
            }
        ),
    ],
)
def test_parse_series_accepts_list_readings_series_and_normalizes_utc(body):
    rows = solar_production.parse_series(body, NOW)
    assert len(rows) == 1
    assert rows[0]["ts"] == "2026-12-23T16:45:00+00:00"
    assert rows[0]["received_at"] == NOW.isoformat()
    assert rows[0]["watts"] == pytest.approx(2450.5)


def test_parse_series_nulls_negative_nonfinite_and_bool_watts_and_skips_bad_ts(caplog):
    payload = {
        "readings": [
            {"ts": "2026-12-23T16:00:00Z", "watts": 0},
            {"ts": "2026-12-23T16:15:00Z", "watts": -12.0},
            {"ts": "2026-12-23T16:30:00Z", "watts": True},
            {"ts": "2026-12-23T16:45:00Z", "watts": None},
            {"ts": "2026-12-23T17:00:00", "watts": 1000.0},  # naive -> skipped
            {"ts": "not-a-timestamp", "watts": 1000.0},  # invalid -> skipped
            {"ts": 12345, "watts": 1000.0},  # non-string -> skipped
        ]
    }
    rows = solar_production.parse_series(json.dumps(payload), NOW)
    assert [r["watts"] for r in rows] == [0.0, None, None, None]

    # Raw JSON NaN/Infinity also normalize to None rather than reaching SQLite.
    nonfinite = '{"readings": [{"ts": "2026-12-23T16:00:00Z", "watts": NaN}, {"ts": "2026-12-23T16:15:00Z", "watts": Infinity}]}'
    assert [r["watts"] for r in solar_production.parse_series(nonfinite, NOW)] == [
        None,
        None,
    ]


@pytest.mark.parametrize(
    "bad_body",
    [
        '"not-a-list-or-object"',
        '{"other": []}',
        '{"readings": "not-a-list"}',
        '{"readings": ["not-an-object"]}',
        "{bad json",
    ],
)
def test_parse_series_rejects_malformed_shapes(bad_body):
    with pytest.raises((TypeError, KeyError, ValueError)):
        solar_production.parse_series(bad_body, NOW)


def test_poll_once_inserts_deduplicates_handles_empty_and_recovers_from_errors(
    tmp_path,
):
    conn = db.connect(tmp_path / "solar.db")
    try:
        sample = json.dumps(
            {
                "readings": [
                    {"ts": "2026-12-23T16:30:00Z", "watts": 1800.0, "status": "ok"},
                    {"ts": "2026-12-23T16:45:00Z", "watts": 1650.0, "status": "ok"},
                ]
            }
        )
        assert (
            solar_production.poll_once(conn, lambda _s: sample, now=NOW) == "inserted"
        )
        # Second identical backfill poll inserts nothing and reports duplicate.
        assert (
            solar_production.poll_once(conn, lambda _s: sample, now=NOW) == "duplicate"
        )
        assert (
            solar_production.poll_once(conn, lambda _s: '{"readings": []}', now=NOW)
            == "empty"
        )

        def fail(_since):
            raise urllib.error.URLError("bridge down")

        assert solar_production.poll_once(conn, fail, now=NOW) == "error"

        rows = db.solar_readings_since(conn, NOW - timedelta(hours=1))
        assert [w for _, w in rows] == [1800.0, 1650.0]
    finally:
        conn.close()


def test_db_solar_insert_idempotency_and_constraint_rollback(tmp_path):
    conn = db.connect(tmp_path / "solar.db")
    try:
        row = {
            "ts": "2026-12-23T16:30:00+00:00",
            "received_at": NOW.isoformat(),
            "watts": 1200.0,
            "status": "ok",
        }
        assert db.insert_solar_reading(conn, row) is True
        assert db.insert_solar_reading(conn, row) is False
        assert db.insert_solar_readings(conn, []) == 0

        # NOT NULL violation raises (not silently ignored) and rolls back cleanly.
        bad = {**row, "ts": None}
        with pytest.raises(sqlite3.IntegrityError):
            db.insert_solar_reading(conn, bad)
        with pytest.raises(sqlite3.IntegrityError):
            db.insert_solar_readings(conn, [bad])
        with pytest.raises(ValueError, match="unknown solar columns"):
            db.solar_readings_since(conn, NOW, columns=("bogus",))
    finally:
        conn.close()
