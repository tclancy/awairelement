"""Poll `parsons-pulse` for quarter-hour SolarEdge production readings (#179).

Run as: python -m awair.solar_production
Config via environment:
  AWAIR_SOLAR_URL           — default DEFAULT_SERIES_URL, the parsons-pulse
                              loopback `/api/solar/series` endpoint on homelab
  AWAIR_SOLAR_POLL_SECONDS  — default 900 (SolarEdge's quarter-hour cadence)
  AWAIR_DB                  — shared with the other pollers

Architecture boundary (see `docs/research/177-electrical-usage-and-solar-offset.md`):
`parsons-pulse` owns the SolarEdge Cognito SRP credentials and polling, just as
its climate sidecar owns the single SmartThings grant. This poller reads the
local read-only series endpoint with a 72-hour `since` backfill window so a
missed poll never punches a permanent hole in daily solar kWh totals, and
stores each sample idempotently in `solar_readings` keyed on its source
timestamp `ts`.

Runs in its own systemd unit (`awairelement-solar.service`) so a `parsons-pulse`
or SolarEdge outage never slows or stops any other feed.
"""

import http.client
import json
import logging
import math
import os
import sqlite3
import urllib.parse
import urllib.request
from datetime import UTC, datetime, timedelta

from awair import db
from awair.shutdown import install_handler

log = logging.getLogger("awair.solar_production")

FETCH_TIMEOUT_SECONDS = 10

#: SolarEdge reports average production every 15 minutes (`quarter-hours`).
#: Both the poll cadence default and the energy integration / carry-forward
#: interval derive from this constant so nothing restates 900 s.
SOURCE_INTERVAL_SECONDS = 900
DEFAULT_POLL_SECONDS = SOURCE_INTERVAL_SECONDS

#: Loopback default for `parsons-pulse` on homelab (port 8098).
DEFAULT_SERIES_URL = "http://127.0.0.1:8098/api/solar/series"

#: Ask for 72 hours of history on each poll, matching SolarEdge's 3-day
#: quarter-hour lookback; `ON CONFLICT(ts) DO NOTHING` makes repeated samples
#: free no-ops while backfilling any missed ticks automatically.
BACKFILL_HOURS = 72

FETCH_FAILURES = (
    OSError,
    http.client.HTTPException,
    KeyError,
    TypeError,
    ValueError,
)
POLL_FAILURES = (*FETCH_FAILURES, sqlite3.Error)


def poll_seconds() -> int:
    """Seconds between solar production polls, per `AWAIR_SOLAR_POLL_SECONDS`.

    The one reader of that name in this repo, so `/health` judges this feed's
    staleness against the same cadence `main()` polls at (#158, #179).
    """
    return int(os.environ.get("AWAIR_SOLAR_POLL_SECONDS", DEFAULT_POLL_SECONDS))


def series_url(base_url: str, since: datetime) -> str:
    """Append `since` (UTC ISO-8601) to `base_url`, preserving existing params."""
    parsed = urllib.parse.urlsplit(base_url)
    params = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    params.append(("since", since.astimezone(UTC).isoformat()))
    query = urllib.parse.urlencode(params)
    return urllib.parse.urlunsplit(parsed._replace(query=query))


def make_fetch(base_url: str):
    def fetch(since: datetime) -> str:
        url = series_url(base_url, since)
        with urllib.request.urlopen(url, timeout=FETCH_TIMEOUT_SECONDS) as resp:
            return resp.read().decode()

    return fetch


def _moment(raw) -> datetime | None:
    """Parse an offset-bearing ISO-8601 timestamp into UTC, or None."""
    if not isinstance(raw, str):
        return None
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return None if parsed.tzinfo is None else parsed.astimezone(UTC)


def _watts(raw) -> float | None:
    """Finite non-negative watts as float, or None.

    A negative reading is upstream garbage (solar panels do not report negative
    production on this endpoint; standby is 0 or null), and NaN/Infinity must
    never reach SQLite or autoscale a chart.
    """
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    value = float(raw)
    if not math.isfinite(value) or value < 0:
        return None
    return value


def _extract_items(payload) -> list:
    """Accept either a bare list or an object carrying `readings` / `series`."""
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("readings", "series"):
            if key in payload:
                items = payload[key]
                if not isinstance(items, list):
                    raise TypeError(
                        f"solar `{key}` must be a list, got {type(items).__name__}"
                    )
                return items
        raise KeyError("solar payload must contain `readings` or `series`")
    raise TypeError(
        f"solar payload must be a list or object, got {type(payload).__name__}"
    )


def _parse_item(item, received_iso: str) -> dict | None:
    if not isinstance(item, dict):
        raise TypeError(f"solar sample must be an object, got {type(item).__name__}")
    raw_ts = item.get("ts") if "ts" in item else item.get("measurementTime")
    moment = _moment(raw_ts)
    if moment is None:
        log.warning("skipping solar sample with invalid timestamp: %r", raw_ts)
        return None
    status = item.get("status")
    return {
        "ts": moment.isoformat(),
        "received_at": received_iso,
        "watts": _watts(item.get("watts")),
        "status": status if isinstance(status, str) else None,
    }


def parse_series(raw_body: str, received_at: datetime) -> list[dict]:
    """Parse one `/api/solar/series` JSON response into `solar_readings` rows."""
    payload = json.loads(raw_body)
    received_iso = received_at.astimezone(UTC).isoformat()
    rows = []
    for item in _extract_items(payload):
        parsed = _parse_item(item, received_iso)
        if parsed is not None:
            rows.append(parsed)
    return rows


def poll_once(conn, fetch, now: datetime | None = None) -> str:
    """Fetch, parse, and store solar samples. Never raises on transient faults."""
    now = datetime.now(UTC) if now is None else now
    since = now - timedelta(hours=BACKFILL_HOURS)
    try:
        rows = parse_series(fetch(since), now)
        inserted = db.insert_solar_readings(conn, rows)
    except POLL_FAILURES as exc:
        log.warning("solar poll failed: %s", exc)
        return "error"
    if not rows:
        return "empty"
    return "inserted" if inserted > 0 else "duplicate"


def main():  # pragma: no cover
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    url = os.environ.get("AWAIR_SOLAR_URL", DEFAULT_SERIES_URL)
    db_path = os.environ.get(
        "AWAIR_DB", os.path.expanduser("~/data/awairelement/awair.db")
    )
    interval = poll_seconds()
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    conn = db.connect(db_path)
    fetch = make_fetch(url)
    stop = install_handler()
    log.info(
        "starting solar production poller url=%s db=%s interval=%ds",
        url,
        db_path,
        interval,
    )
    try:
        while not stop.is_set():
            status = poll_once(conn, fetch)
            log.info("solar poll: %s", status)
            stop.wait(interval)
    finally:
        conn.close()


if __name__ == "__main__":  # pragma: no cover
    main()
