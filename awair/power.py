"""Power & Solar aggregation for Option A (#179).

Pure functions over already-fetched mini split report windows and solar
production samples — no SQLite, no Flask. Keeps `web.py` focused on request
handling and makes every edge case (gaps, partial days, deduplicated windows,
missing solar) unit-testable directly.

Two views share one linear ruler (`Lie Factor = 1.0`):
- **Today** (`mode == "watts"`): 5-minute diverging power curves (`+W` solar
  above zero, `−W` dining + bedroom stacked below zero), aligned by `web.py`
  via `series.carry_forward`.
- **7 days / 30 days** (`mode == "daily_kwh"`): one column per local calendar
  day (`+kWh` solar above zero, `−kWh` dining + bedroom stacked below zero,
  plus a net-balance marker and a partial-coverage flag when solar telemetry
  is incomplete for that day).
"""

from datetime import datetime, timedelta

from awair import energy

#: 5-minute grid for the `today` diverging-watts view. Matches the mini split
#: bridge's 300 s cadence and subdivides SolarEdge's 900 s cadence cleanly.
TODAY_BUCKET_SECONDS = 300

#: Minimum fraction of expected quarter-hour solar samples in a day's elapsed
#: span before that day's solar bar is treated as complete. Below this, the bar
#: is flagged `partial` so an outage does not masquerade as a cloudy day.
PARTIAL_DAY_THRESHOLD = 0.75

#: Do not flag the very first hour of a partial boundary day as incomplete
#: simply because the clock just ticked past midnight.
MIN_EXPECTED_SAMPLES_FOR_PARTIAL = 4


def _local_days(since, until, tz):
    """Local calendar days overlapping `[since, until]`.

    Returns `[(date_str, start_epoch, end_epoch, noon_epoch), ...]` in
    chronological order. `noon_epoch` is the midpoint of `[start, end]`, used
    to center each calendar day's bar on the time axis.
    """
    start_date = since.astimezone(tz).date()
    end_date = until.astimezone(tz).date()
    days = []
    cur = start_date
    while cur <= end_date:
        day_start = datetime(cur.year, cur.month, cur.day, tzinfo=tz)
        next_day = cur + timedelta(days=1)
        day_end = datetime(next_day.year, next_day.month, next_day.day, tzinfo=tz)
        s_ep = day_start.timestamp()
        e_ep = day_end.timestamp()
        days.append((cur.isoformat(), s_ep, e_ep, (s_ep + e_ep) / 2.0))
        cur = next_day
    return days


def windows_in_range(windows, since_epoch, until_epoch):
    """Filter report windows to those whose `window_close` is in `[since_epoch, until_epoch]`.

    Keeps `/api/power` daily bars and their `summary` / Net kWh totals locked
    to the exact same set of windows: a pre-midnight window re-reported by the
    bridge after midnight (or held by an idle head) is excluded from both the
    bars and the billed summary rather than dropped from the chart while still
    counted in the totals.
    """
    kept = []
    for (start_iso, close_iso), delta_wh in windows:
        close_epoch = datetime.fromisoformat(close_iso).timestamp()
        if since_epoch <= close_epoch <= until_epoch:
            kept.append(((start_iso, close_iso), delta_wh))
    return kept


def _daily_minisplit_kwh(windows, tz):
    """Map local `"YYYY-MM-DD"` -> `kwh` over deduplicated report windows.

    `windows` is an iterable of `((window_start_iso, window_close_iso), delta_wh)`.
    Deduplicates on `(window_start, window_close)` first (same rule as
    `energy.metered`), then attributes each unique window to the local calendar
    date of its `window_close` — matching `db.minisplit_readings_since`, where
    a metered window is attributed once it closes.

    Days with no countable windows are absent from the returned dict (callers
    emit `None`, never `0.0`); days whose windows all metered 0 Wh map to `0.0`.
    """
    unique = dict(windows)
    by_day = {}
    for (_start_iso, close_iso), delta_wh in unique.items():
        day_key = datetime.fromisoformat(close_iso).astimezone(tz).date().isoformat()
        by_day[day_key] = by_day.get(day_key, 0.0) + delta_wh
    return {day: round(wh / energy.WH_PER_KWH, 3) for day, wh in by_day.items()}


def _day_expected_samples(day_start, day_end, until_epoch, interval_seconds):
    """Expected solar samples elapsed in one calendar day up to `until_epoch`.

    Measured from `day_start` (local midnight), never clamped to `since_epoch`:
    every column on the `kWh/day` chart represents a full calendar day, so a
    historical day truncated after midnight is partial rather than a complete
    low-sun day.
    """
    elapsed = max(0.0, min(day_end, until_epoch) - day_start)
    return elapsed / interval_seconds


def _daily_solar_stats(samples, days, since_epoch, until_epoch, tz, interval_seconds):
    """Per-day `(kwh_or_none, is_partial)` for solar quarter-hour samples.

    Null or negative watts are skipped. A day with zero valid samples yields
    `(None, False)` — missing telemetry is `null`, not a zero-sun bar. A day
    with at least one valid sample but fewer than `PARTIAL_DAY_THRESHOLD` of
    the samples expected for its elapsed calendar-day span
    (`[day_start, min(day_end, until_epoch)]`) yields `(kwh, True)` so the
    chart draws a partial indicator instead of pretending the sun did not shine
    during a poller outage or truncated boundary day.
    """
    buckets = {}
    for epoch, watts in samples:
        if watts is None or watts < 0:
            continue
        if epoch < since_epoch or epoch > until_epoch:
            continue
        day_key = datetime.fromtimestamp(epoch, tz).date().isoformat()
        wh_sum, count = buckets.get(day_key, (0.0, 0))
        buckets[day_key] = (wh_sum + watts * (interval_seconds / 3600.0), count + 1)

    result = {}
    for date_str, day_start, day_end, _noon in days:
        if date_str not in buckets:
            result[date_str] = (None, False)
            continue
        wh_sum, count = buckets[date_str]
        expected = _day_expected_samples(
            day_start, day_end, until_epoch, interval_seconds
        )
        partial = (
            expected >= MIN_EXPECTED_SAMPLES_FOR_PARTIAL
            and count < PARTIAL_DAY_THRESHOLD * expected
        )
        result[date_str] = (round(wh_sum / energy.WH_PER_KWH, 3), partial)
    return result


def missing_solar_days(solar_kwh, since, until, tz, interval_seconds):
    """Count calendar days with no solar samples where telemetry was expected.

    Applies the same `MIN_EXPECTED_SAMPLES_FOR_PARTIAL` floor as
    `_daily_solar_stats`, so a sub-hour midnight boundary sliver (for example
    `00:00`–`00:59` local time before the first quarter-hour sample lands) does
    not falsely mark gap-free data as partial solar.
    """
    days = _local_days(since, until, tz)
    until_epoch = until.timestamp()
    return sum(
        1
        for val, (_date, day_start, day_end, _noon) in zip(solar_kwh, days, strict=True)
        if val is None
        and _day_expected_samples(day_start, day_end, until_epoch, interval_seconds)
        >= MIN_EXPECTED_SAMPLES_FOR_PARTIAL
    )


def _net_day_kwh(solar_kwh, dining_kwh, bedroom_kwh):
    """`solar - (dining + bedroom)` when solar and at least one head exist."""
    if solar_kwh is None:
        return None
    if dining_kwh is None and bedroom_kwh is None:
        return None
    used = (dining_kwh or 0.0) + (bedroom_kwh or 0.0)
    return round(solar_kwh - used, 3)


def daily_bars(
    dining_windows,
    bedroom_windows,
    solar_samples,
    since,
    until,
    tz,
    interval_seconds,
):
    """Daily diverging kWh bar arrays for `7d` and `30d` views."""
    days = _local_days(since, until, tz)
    dining_by_day = _daily_minisplit_kwh(dining_windows, tz)
    bedroom_by_day = _daily_minisplit_kwh(bedroom_windows, tz)
    solar_by_day = _daily_solar_stats(
        solar_samples,
        days,
        since.timestamp(),
        until.timestamp(),
        tz,
        interval_seconds,
    )

    dates, t = [], []
    solar_kwh, solar_partial = [], []
    dining_kwh, bedroom_kwh, net_kwh = [], [], []
    for date_str, _start, _end, noon in days:
        s_kwh, s_part = solar_by_day[date_str]
        d_kwh = dining_by_day.get(date_str)
        b_kwh = bedroom_by_day.get(date_str)
        dates.append(date_str)
        t.append(noon)
        solar_kwh.append(s_kwh)
        solar_partial.append(s_part)
        dining_kwh.append(d_kwh)
        bedroom_kwh.append(b_kwh)
        net_kwh.append(_net_day_kwh(s_kwh, d_kwh, b_kwh))

    return {
        "dates": dates,
        "t": t,
        "solar_kwh": solar_kwh,
        "solar_partial": solar_partial,
        "dining_kwh": dining_kwh,
        "bedroom_kwh": bedroom_kwh,
        "net_kwh": net_kwh,
    }


def summary(
    dining_windows,
    bedroom_windows,
    solar_samples,
    interval_seconds,
    *,
    solar_partial_days=0,
    solar_missing_days=0,
):
    """Two-line footer summary for the Power & Solar card.

    Physical truth first (mini split kWh split by head, solar kWh, and the
    honest gross-solar-vs-mini-split upper-bound offset percentage), followed
    by Eversource NH Rate R dollar framing (gross all-in marginal cost and
    winter net-import solar credit range). Missing data stays `None`, never 0.
    """
    d_wh, d_count = energy.metered(dining_windows)
    b_wh, b_count = energy.metered(bedroom_windows)
    ms_count = d_count + b_count
    ms_wh = d_wh + b_wh

    s_wh, s_count = energy.solar_wh(solar_samples, interval_seconds)
    has_solar = s_count > 0
    has_ms = ms_count > 0

    offset_pct = (
        round(s_wh / ms_wh * 100) if (has_solar and has_ms and ms_wh > 0) else None
    )
    credit_low, credit_high = (
        energy.solar_credit_range_usd(s_wh) if has_solar else (None, None)
    )
    return {
        "dining_kwh": round(d_wh / energy.WH_PER_KWH, 3) if d_count else None,
        "dining_windows": d_count,
        "bedroom_kwh": round(b_wh / energy.WH_PER_KWH, 3) if b_count else None,
        "bedroom_windows": b_count,
        "minisplit_kwh": round(ms_wh / energy.WH_PER_KWH, 3) if has_ms else None,
        "minisplit_windows": ms_count,
        "solar_kwh": round(s_wh / energy.WH_PER_KWH, 3) if has_solar else None,
        "solar_samples": s_count,
        "solar_partial_days": solar_partial_days,
        "solar_missing_days": solar_missing_days,
        "offset_pct": offset_pct,
        "gross_cost_usd": round(energy.cost_usd(ms_wh), 2) if has_ms else None,
        "rate_usd_per_kwh": energy.RATE_USD_PER_KWH,
        "supply_usd_per_kwh": energy.SUPPLY_USD_PER_KWH,
        "delivery_usd_per_kwh": energy.DELIVERY_USD_PER_KWH,
        "solar_credit_low_usd": credit_low,
        "solar_credit_high_usd": credit_high,
        "solar_credit_low_rate": energy.SOLAR_WINTER_EXPORT_USD_PER_KWH,
        "solar_credit_high_rate": energy.RATE_USD_PER_KWH,
    }
