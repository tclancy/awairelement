"""Option A Power & Solar aggregation, `/api/power`, and dashboard card (#179)."""

import re
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

from awair import db, energy, power, solar_production, web
from tests._helpers import strip_js_comments, strip_markup_comments

REPO = Path(__file__).resolve().parent.parent
DASHBOARD_JS = strip_js_comments((REPO / "static" / "dashboard.js").read_text())
DASHBOARD_HTML = strip_markup_comments(
    (REPO / "templates" / "dashboard.html").read_text()
)


def _ms_row(at, *, head, delta_wh, window_seconds=600):
    opened = (at - timedelta(seconds=window_seconds)).isoformat()
    return {
        "head": head,
        "ts": at.isoformat(),
        "received_at": at.isoformat(),
        "window_start": opened,
        "window_close": at.isoformat(),
        "delta_wh": delta_wh,
        "watts_spot": 30.0,
        "temp": 20.0,
        "mode": "heat",
        "switch": "on",
        "setpoint": 20.0,
        "target": 20.0,
        "target_source": "schedule",
        "decision_reason": "step",
        "temperature_at": None,
        "raw": None,
        "humid": 42.0,
    }


def _solar_row(at, watts):
    return {
        "ts": at.isoformat(),
        "received_at": at.isoformat(),
        "watts": watts,
        "status": "ok",
    }


def test_daily_bars_stacks_deduped_heads_and_flags_partial_solar_days():
    tz = UTC
    since = datetime(2026, 12, 20, 0, 0, tzinfo=UTC)
    until = datetime(2026, 12, 23, 0, 0, tzinfo=UTC)

    # Day 1 (Dec 20): full 96 quarter-hour samples @ 1000 W = 24.0 kWh, dining 10 kWh, bedroom 4 kWh
    # Day 2 (Dec 21): partial coverage (20 samples @ 2000 W = 10.0 kWh -> <75% of 96), dining 6 kWh, no bedroom
    # Day 3 (Dec 22): missing solar (0 samples -> None, not 0!), dining 5 kWh
    solar_samples = [
        ((since + timedelta(minutes=15 * i)).timestamp(), 1000.0) for i in range(96)
    ] + [
        ((since + timedelta(days=1, minutes=15 * i)).timestamp(), 2000.0)
        for i in range(20)
    ]
    # Include a duplicate dining window on Dec 20 to verify deduplication.
    w1 = ("2026-12-20T10:00:00+00:00", "2026-12-20T10:10:00+00:00")
    dining_windows = [
        (w1, 10_000.0),
        (w1, 10_000.0),
        (("2026-12-21T10:00:00+00:00", "2026-12-21T10:10:00+00:00"), 6_000.0),
        (("2026-12-22T10:00:00+00:00", "2026-12-22T10:10:00+00:00"), 5_000.0),
    ]
    bedroom_windows = [
        (("2026-12-20T10:00:00+00:00", "2026-12-20T10:10:00+00:00"), 4_000.0),
    ]

    bars = power.daily_bars(
        dining_windows,
        bedroom_windows,
        solar_samples,
        since,
        until,
        tz,
        solar_production.SOURCE_INTERVAL_SECONDS,
    )

    assert bars["dates"][:3] == ["2026-12-20", "2026-12-21", "2026-12-22"]
    assert bars["solar_kwh"][:3] == [24.0, 10.0, None]
    assert bars["solar_partial"][:3] == [False, True, False]
    assert bars["dining_kwh"][:3] == [10.0, 6.0, 5.0]
    assert bars["bedroom_kwh"][:3] == [4.0, None, None]
    # Net = solar - (dining + bedroom); None on missing-solar day.
    assert bars["net_kwh"][:3] == [10.0, 4.0, None]


def test_daily_bars_net_is_none_when_minisplit_data_is_absent():
    since = datetime(2026, 12, 20, 0, 0, tzinfo=UTC)
    until = datetime(2026, 12, 20, 23, 0, tzinfo=UTC)
    solar_samples = [
        ((since + timedelta(minutes=15 * i)).timestamp(), 500.0) for i in range(40)
    ]
    bars = power.daily_bars([], [], solar_samples, since, until, UTC, 900)
    assert bars["solar_kwh"] == [5.0]
    assert bars["dining_kwh"] == [None]
    assert bars["bedroom_kwh"] == [None]
    assert bars["net_kwh"] == [None]


def test_daily_bars_ignores_null_negative_and_out_of_range_solar_samples():
    since = datetime(2026, 12, 20, 0, 0, tzinfo=UTC)
    until = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
    samples = [
        ((since - timedelta(minutes=15)).timestamp(), 4000.0),
        ((since + timedelta(minutes=15)).timestamp(), None),
        ((since + timedelta(minutes=30)).timestamp(), -100.0),
        ((since + timedelta(minutes=45)).timestamp(), 0.0),
    ]
    bars = power.daily_bars([], [], samples, since, until, UTC, 900)
    # One valid 0 W sample is a real 0.0 kWh, not None.
    assert bars["solar_kwh"] == [0.0]


def test_daily_bars_flags_truncated_evening_oldest_day_as_partial():
    est = timezone(timedelta(hours=-5))
    since = datetime(2026, 12, 20, 20, 0, tzinfo=est)
    until = datetime(2026, 12, 27, 20, 0, tzinfo=est)
    # Only evening (after-sunset) samples exist on Dec 20: 16 x 0 W.
    evening_samples = [
        ((since + timedelta(minutes=15 * i)).timestamp(), 0.0) for i in range(16)
    ]
    bars = power.daily_bars(
        [],
        [],
        evening_samples,
        since,
        until,
        est,
        solar_production.SOURCE_INTERVAL_SECONDS,
    )
    assert bars["dates"][0] == "2026-12-20"
    assert bars["solar_kwh"][0] == 0.0
    assert bars["solar_partial"][0] is True


def test_missing_solar_days_applies_min_expected_samples_floor():
    est = timezone(timedelta(hours=-5))
    since = datetime(2026, 12, 20, 0, 0, tzinfo=est)
    interval = solar_production.SOURCE_INTERVAL_SECONDS

    # 5 minutes after midnight on Dec 22 (< 4 expected samples): today's None
    # is a boundary sliver, not a missing day.
    sliver = datetime(2026, 12, 22, 0, 5, tzinfo=est)
    assert (
        power.missing_solar_days([12.0, 10.0, None], since, sliver, est, interval) == 0
    )
    assert (
        power.missing_solar_days([12.0, None, None], since, sliver, est, interval) == 1
    )

    # Once a full hour (4 expected quarter-hours) has elapsed with no samples,
    # today's None IS counted as a missing day.
    one_hour = datetime(2026, 12, 22, 1, 0, tzinfo=est)
    assert (
        power.missing_solar_days([12.0, 10.0, None], since, one_hour, est, interval)
        == 1
    )


def test_summary_computes_physical_ratio_and_rate_r_dollars():
    dining = [(("a", "b"), 48_100.0)]
    bedroom = [(("c", "d"), 16_100.0)]
    # 166 samples @ 1000 W * 0.25h = 41.5 kWh
    solar = [(float(i * 900), 1000.0) for i in range(166)]
    s = power.summary(dining, bedroom, solar, 900)

    assert s["dining_kwh"] == pytest.approx(48.1)
    assert s["bedroom_kwh"] == pytest.approx(16.1)
    assert s["minisplit_kwh"] == pytest.approx(64.2)
    assert s["solar_kwh"] == pytest.approx(41.5)
    assert s["offset_pct"] == 65
    assert s["gross_cost_usd"] == pytest.approx(16.56)
    assert s["rate_usd_per_kwh"] == energy.RATE_USD_PER_KWH
    assert s["solar_credit_low_usd"] == pytest.approx(10.38)
    assert s["solar_credit_high_usd"] == pytest.approx(10.71)


def test_summary_keeps_missing_sides_as_none_never_zero():
    s = power.summary([], [], [], 900)
    assert s["minisplit_kwh"] is None
    assert s["solar_kwh"] is None
    assert s["offset_pct"] is None
    assert s["gross_cost_usd"] is None
    assert s["solar_credit_low_usd"] is None
    assert s["solar_credit_high_usd"] is None


def test_api_power_today_returns_diverging_watts_and_summary(tmp_path):
    db_path = tmp_path / "power.db"
    conn = db.connect(db_path)
    now = datetime.now(UTC)
    recent = now - timedelta(minutes=10)
    # 100 Wh over 600 s = 600 W; 50 Wh over 600 s = 300 W
    db.insert_minisplit_reading(conn, _ms_row(recent, head="dining", delta_wh=100.0))
    db.insert_minisplit_reading(conn, _ms_row(recent, head="bedroom", delta_wh=50.0))
    db.insert_solar_reading(conn, _solar_row(recent, 2400.0))
    conn.close()

    client = web.create_app(str(db_path)).test_client()
    resp = client.get("/api/power?range=today")
    assert resp.status_code == 200
    body = resp.get_json()

    assert body["mode"] == "watts"
    assert body["unit"] == "W"
    assert (
        len(body["t"])
        == len(body["solar_w"])
        == len(body["dining_w"])
        == len(body["bedroom_w"])
    )
    assert 2400.0 in body["solar_w"]
    assert 600.0 in body["dining_w"]
    assert 300.0 in body["bedroom_w"]
    assert body["summary"]["minisplit_kwh"] == pytest.approx(0.15)
    assert body["summary"]["solar_kwh"] == pytest.approx(0.6)


def test_api_power_7d_and_30d_return_daily_kwh_bars_and_400_on_bad_range(tmp_path):
    db_path = tmp_path / "power.db"
    conn = db.connect(db_path)
    now = datetime.now(UTC)
    for days_ago in (1, 2):
        at = now - timedelta(days=days_ago)
        db.insert_minisplit_reading(conn, _ms_row(at, head="dining", delta_wh=1000.0))
        db.insert_minisplit_reading(conn, _ms_row(at, head="bedroom", delta_wh=500.0))
        db.insert_solar_reading(conn, _solar_row(at, 2000.0))
    conn.close()

    client = web.create_app(str(db_path)).test_client()
    for rng in ("7d", "30d"):
        resp = client.get(f"/api/power?range={rng}")
        assert resp.status_code == 200
        body = resp.get_json()
        assert body["mode"] == "daily_kwh"
        assert body["unit"] == "kWh"
        assert len(body["dates"]) == len(body["t"]) == len(body["solar_kwh"])
        assert len(body["solar_partial"]) == len(body["dates"])
        assert body["summary"]["minisplit_kwh"] == pytest.approx(3.0)
        assert body["summary"]["solar_kwh"] == pytest.approx(1.0)

    assert client.get("/api/power?range=nonsense").status_code == 400


def test_api_power_works_cleanly_without_solar_rows(tmp_path):
    db_path = tmp_path / "power.db"
    conn = db.connect(db_path)
    at = datetime.now(UTC) - timedelta(hours=2)
    db.insert_minisplit_reading(conn, _ms_row(at, head="dining", delta_wh=2000.0))
    conn.close()

    client = web.create_app(str(db_path)).test_client()
    body = client.get("/api/power?range=7d").get_json()
    assert all(v is None for v in body["solar_kwh"])
    assert body["summary"]["solar_kwh"] is None
    assert body["summary"]["minisplit_kwh"] == pytest.approx(2.0)
    assert body["summary"]["gross_cost_usd"] == pytest.approx(0.52)


def test_api_power_daily_aligns_to_local_midnight_on_evening_views(
    tmp_path, monkeypatch
):
    est = timezone(timedelta(hours=-5))
    now_local = datetime(2026, 12, 27, 20, 0, tzinfo=est)
    monkeypatch.setattr(
        web, "_power_now_and_tz", lambda: (now_local.astimezone(UTC), est)
    )

    db_path = tmp_path / "power.db"
    conn = db.connect(db_path)
    # Seed 7 full calendar days (Dec 21..Dec 27 EST): sunny midday solar
    # (10:00–13:45 @ 2000 W = 8.0 kWh/day) plus morning (2 kWh) and evening
    # (1 kWh) dining runs.
    for day in range(21, 28):
        day_start = datetime(2026, 12, day, 0, 0, tzinfo=est)
        slots = 80 if day == 27 else 96
        for i in range(slots):
            at_local = day_start + timedelta(minutes=15 * i)
            watts = 2000.0 if 10 <= at_local.hour < 14 else 0.0
            db.insert_solar_reading(conn, _solar_row(at_local.astimezone(UTC), watts))
        morning = datetime(2026, 12, day, 9, 0, tzinfo=est).astimezone(UTC)
        evening_hour = 19 if day == 27 else 21
        evening = datetime(2026, 12, day, evening_hour, 0, tzinfo=est).astimezone(UTC)
        db.insert_minisplit_reading(
            conn, _ms_row(morning, head="dining", delta_wh=2000.0)
        )
        db.insert_minisplit_reading(
            conn, _ms_row(evening, head="dining", delta_wh=1000.0)
        )
    conn.close()

    client = web.create_app(str(db_path)).test_client()
    body = client.get("/api/power?range=7d").get_json()
    assert body["dates"] == [f"2026-12-{day}" for day in range(21, 28)]
    # Oldest calendar day keeps all daylight solar and full-day HVAC draw.
    assert body["solar_kwh"][0] == pytest.approx(8.0)
    assert body["dining_kwh"][0] == pytest.approx(3.0)
    assert body["solar_partial"] == [False] * 7
    assert body["summary"]["solar_partial_days"] == 0
    assert body["summary"]["solar_missing_days"] == 0

    body_30d = client.get("/api/power?range=30d").get_json()
    assert len(body_30d["dates"]) == 30
    assert body_30d["dates"][0] == "2026-11-28"
    assert body_30d["dates"][-1] == "2026-12-27"


@pytest.mark.parametrize(
    ("day", "hour", "minute"),
    [
        (27, 23, 50),
        (27, 23, 59),
        (28, 0, 0),
        (28, 0, 5),
        (28, 0, 14),
        (28, 0, 45),
    ],
)
def test_api_power_daily_has_no_false_partial_solar_around_midnight(
    tmp_path, monkeypatch, day, hour, minute
):
    est = timezone(timedelta(hours=-5))
    now_local = datetime(2026, 12, day, hour, minute, tzinfo=est)
    monkeypatch.setattr(
        web, "_power_now_and_tz", lambda: (now_local.astimezone(UTC), est)
    )

    db_path = tmp_path / "power.db"
    conn = db.connect(db_path)
    # Gap-free quarter-hour solar through 2026-12-27 23:45 EST; nothing yet
    # published for Dec 28 (e.g. normal 15-minute upstream cadence lag).
    for d in range(20, 28):
        day_start = datetime(2026, 12, d, 0, 0, tzinfo=est)
        for i in range(96):
            at_local = day_start + timedelta(minutes=15 * i)
            db.insert_solar_reading(conn, _solar_row(at_local.astimezone(UTC), 0.0))
    conn.close()

    client = web.create_app(str(db_path)).test_client()
    body = client.get("/api/power?range=7d").get_json()
    assert body["summary"]["solar_partial_days"] == 0
    assert body["summary"]["solar_missing_days"] == 0


def test_api_power_daily_flags_missing_solar_once_today_reaches_threshold(
    tmp_path, monkeypatch
):
    est = timezone(timedelta(hours=-5))
    now_local = datetime(2026, 12, 28, 1, 15, tzinfo=est)
    monkeypatch.setattr(
        web, "_power_now_and_tz", lambda: (now_local.astimezone(UTC), est)
    )

    db_path = tmp_path / "power.db"
    conn = db.connect(db_path)
    for d in range(22, 28):
        day_start = datetime(2026, 12, d, 0, 0, tzinfo=est)
        for i in range(96):
            at_local = day_start + timedelta(minutes=15 * i)
            db.insert_solar_reading(conn, _solar_row(at_local.astimezone(UTC), 0.0))
    conn.close()

    client = web.create_app(str(db_path)).test_client()
    body = client.get("/api/power?range=7d").get_json()
    assert body["solar_kwh"][-1] is None
    assert body["summary"]["solar_missing_days"] == 1


def test_api_power_daily_excludes_pre_midnight_held_window_from_summary(
    tmp_path, monkeypatch
):
    """A pre-midnight window re-reported after midnight must not inflate summary."""
    est = timezone(timedelta(hours=-5))
    now_local = datetime(2026, 12, 27, 12, 0, tzinfo=est)
    monkeypatch.setattr(
        web, "_power_now_and_tz", lambda: (now_local.astimezone(UTC), est)
    )

    db_path = tmp_path / "power.db"
    conn = db.connect(db_path)
    # 7d starts at 2026-12-21 00:00 EST. This window closed on 2026-12-20 23:55 EST
    # but was re-reported by the bridge at 2026-12-21 00:05 EST (after since).
    held_start = datetime(2026, 12, 20, 23, 40, tzinfo=est).astimezone(UTC)
    held_close = datetime(2026, 12, 20, 23, 55, tzinfo=est).astimezone(UTC)
    reported_after_midnight = datetime(2026, 12, 21, 0, 5, tzinfo=est).astimezone(UTC)
    db.insert_minisplit_reading(
        conn,
        {
            **_ms_row(reported_after_midnight, head="dining", delta_wh=5000.0),
            "window_start": held_start.isoformat(),
            "window_close": held_close.isoformat(),
        },
    )
    # One legitimate in-range window on Dec 21.
    in_range = datetime(2026, 12, 21, 10, 0, tzinfo=est).astimezone(UTC)
    db.insert_minisplit_reading(conn, _ms_row(in_range, head="dining", delta_wh=2000.0))
    conn.close()

    client = web.create_app(str(db_path)).test_client()
    body = client.get("/api/power?range=7d").get_json()
    bar_sum = sum(v for v in body["dining_kwh"] if v is not None)
    assert bar_sum == pytest.approx(2.0)
    assert body["summary"]["dining_kwh"] == pytest.approx(2.0)
    assert body["summary"]["minisplit_kwh"] == pytest.approx(2.0)


def test_solar_carry_window_derives_from_source_interval(monkeypatch):
    monkeypatch.setattr(solar_production, "SOURCE_INTERVAL_SECONDS", 600)
    assert web._solar_carry_max_age_seconds() == 1200


# --- Frontend structural guards for the Power & Solar card ---


def test_power_card_markup_and_palette_exist_in_both_themes():
    grid = DASHBOARD_HTML[
        DASHBOARD_HTML.index("<main") : DASHBOARD_HTML.index("</main>")
    ]
    assert 'data-power="solar"' in grid
    assert 'class="cost power-physical"' in grid
    assert 'class="cost power-dollars"' in grid
    assert ".card[data-power] .u-legend" in DASHBOARD_HTML

    dark = re.search(
        r"prefers-color-scheme:\s*dark\s*\)\s*\{(.*?)\n\}", DASHBOARD_HTML, re.DOTALL
    )
    light = DASHBOARD_HTML.replace(dark.group(0), "")
    assert re.search(r"--series-solar:\s*#[0-9a-fA-F]{6}\s*;", light)
    assert re.search(r"--series-solar:\s*#[0-9a-fA-F]{6}\s*;", dark.group(1))


def test_every_power_summary_key_js_reads_is_shipped_by_api_power(tmp_path):
    db_path = tmp_path / "power.db"
    db.connect(db_path).close()
    shipped = set(
        web.create_app(str(db_path))
        .test_client()
        .get("/api/power?range=7d")
        .get_json()["summary"]
    )
    body = DASHBOARD_JS[
        DASHBOARD_JS.index("function powerPhysicalNote") : DASHBOARD_JS.index(
            "function buildPowerWattsSpec"
        )
    ]
    read = set(re.findall(r"summary\.(\w+)", body))
    assert read, "expected powerPhysicalNote/powerDollarNote to read summary keys"
    assert read <= shipped, (
        f"JS reads {sorted(read - shipped)} not shipped by /api/power"
    )


def test_power_footer_hardcodes_no_rate_literals():
    for literal in (
        str(energy.RATE_USD_PER_KWH),
        f"{energy.RATE_USD_PER_KWH:.4f}",
        str(energy.SUPPLY_USD_PER_KWH),
        str(energy.DELIVERY_USD_PER_KWH),
    ):
        assert literal not in DASHBOARD_JS
