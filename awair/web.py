"""Dashboard Flask app: one page, JSON series/events endpoints.

Run via: uv run --frozen gunicorn -b 0.0.0.0:8097 'awair.web:create_app()'
"""

import os
import sqlite3
from datetime import UTC, datetime, timedelta

from flask import Flask, abort, jsonify, render_template, request

from awair import (
    basement_watch,
    db,
    dewpoint,
    energy,
    feeds,
    main_zone,
    minisplit,
    outdoor,
    power,
    solar,
    solar_production,
    spikes,
    timing,
    units,
    weather_alerts,
)
from awair.series import break_gaps, bucket, carry_forward, peak

METRIC_NAMES = ("co2", "voc", "pm25", "temp", "humid", "score")

# Alert ceilings surfaced to the dashboard as horizontal reference lines so a
# Y-axis autoscaled to a peak doesn't visually collapse "still elevated" into
# "cleared" (#25). Metrics without an entry in spikes.METRICS get no line.
CEILINGS = {name: cfg.ceiling for name, cfg in spikes.METRICS.items()}

# Which card carries the basement watch's badge (parsons-pulse #205). Named
# here and handed to the template, so the one place "temp" is written down for
# this feature is beside the code that derives it -- the same reason
# `DEFAULT_RANGE` is a constant rather than an `aria-pressed` typed into the
# markup. The basement sensor's trace is already an overlay on this card, so
# the badge lands next to the line it is about.
WATCH_METRIC = "temp"


# Indoor metric cards that carry overlaid series (#109), and the names of the
# overlays. Rendered onto the card as a space-separated `data-overlay`, which is
# the one marker the CSS legend reservation and `dashboard.js` both read -- so a
# card cannot end up drawing a legend entry it has not reserved room for.
#
# **The rule for what may ride a metric card is one sentence: an overlay is the
# card's own quantity, in the card's own unit, on the card's own axis.** That is
# what an entry here claims, and it is what makes a shared y axis sound -- the
# distance between an indoor line and an outdoor one IS the answer #109 asked
# for, where two auto-fitted axes would draw a 1 degree indoor drift and a 20
# degree outdoor swing as the same stroke.
#
# That rule was briefly wider. #139 put the dining head's metered draw on the
# temp card, in watts, against a right-hand axis of its own, which made the
# admission test a disjunction ("in the card's unit, or declares its own
# scale"). #156 took the draw off this card -- Tom's reading of the temp card
# is "barely readable", and the draw now has a card where it belongs beside the
# head that makes it -- so the disjunction is gone and the single sentence is
# back. A second unit on a card is still perfectly possible and two cards do
# it: the precipitation card's pressure trace (#42) and the room cards' draw.
# Both declare that second axis in their own chart factory, which is where a
# claim about a second ruler is legible, rather than in a list of overlays
# whose other entries share one.
#
# Two cards carry overlays now, and each entry is the same quantity as the card
# it rides:
#
# - `temp` is one temperature per *place* (#156): the Awair's own room, outdoors,
#   the basement sensor, and the bedroom head. The dining head is not here --
#   it reads the same room as the Awair, so the two belong on the Great room
#   card together rather than as a fifth line here.
# - `humid` is the house's humidity in one place, which is what #156 asked for:
#   the Awair's reading is the card's own series, and the basement sensor and
#   both heads ride it. `outdoor_readings.humid` is recorded and is the obvious
#   next line; nobody asked for it, so the card stays the three sources #156
#   names.
#
# `test_every_overlay_is_its_cards_own_quantity_in_its_cards_unit` is what holds
# the sentence above: a temperature overlay has to move with `TEMPERATURE_UNIT`
# and a humidity overlay has to stay put under it.
METRIC_OVERLAYS = {
    "temp": ("outdoor-temp", "basement-temp", "bedroom-temp"),
    "humid": ("basement-humid", "minisplit-humid", "bedroom-humid"),
}

# Metric fields on an alert_event whose value carries the same unit as the
# metric itself — converted for temp events at the API boundary.
_TEMP_EVENT_FIELDS = ("peak_value", "baseline", "threshold")

# The reading columns `/api/latest` publishes. Deliberately a short, explicit
# list rather than READING_COLUMNS: the derived and raw-sensor columns
# (`abs_humid`, `dew_point`, `co2_est*`, `voc_*_raw`, `pm10_est`) are internal,
# and a consumer that starts depending on them makes them a contract.
LATEST_METRICS = ("score", "temp", "humid", "co2", "voc", "pm25")

# The outdoor columns `/api/outdoor-latest` publishes, in the order #71 lists
# them, excluding the three clocks (`ts`, `received_at`, `aq_ts`) which the
# handler passes separately because each goes through `_iso_utc`. A whitelist
# for the same reason `LATEST_METRICS` is one -- but note that here it happens
# to cover every remaining column in the table, so the list is doing less
# filtering than its indoor sibling and more *ordering-and-contract* work. A
# column added to `outdoor_readings` later is private until someone adds it
# here on purpose.
OUTDOOR_LATEST_FIELDS = (
    "weather_code",
    "temp",
    "humid",
    "wind_speed",
    "pressure",
    "precipitation",
    # #79. Beside `precipitation` because that is where a reader looks for it,
    # even though `db.OUTDOOR_COLUMNS` has to keep it last to match the ALTER
    # order. NULL here means *unknown* -- the row predates the snowfall
    # migration -- and the hub must not read it as "it is not snowing".
    "snowfall",
    "pm25",
    "pm10",
    "us_aqi",
    "co",
    "o3",
)

# `metric` values on an alert_event that are not measurements, and so are not
# part of the `/api/latest` contract. `poller.handle_device_health` opens one
# with `metric="device"` and `tier` in ("unreachable", "stale") whose
# peak_value/baseline/threshold are all None — a transport fact wearing a
# measurement's shape. Excluded deliberately (#70): the hub already learns the
# same thing, earlier and more reliably, from `received_at` going stale, since
# an unreachable device writes no readings at all. See README.
_NON_MEASUREMENT_METRICS = frozenset({"device", "outdoor"})

# The open-event fields `/api/latest` publishes, in the order #70 lists them.
# Also a whitelist rather than a passthrough — `db.get_open_events` carries
# `id`, `fans_engaged`, `notified_value` and `renotified_at`, which are this
# app's own notification bookkeeping and mean nothing to a consumer.
_OPEN_EVENT_FIELDS = (
    "metric",
    "tier",
    "opened_at",
    "peak_value",
    "baseline",
    "threshold",
)


def _iso_utc(value):
    """Normalise a stored timestamp to one ISO-8601 UTC spelling, or None.

    Accepts either spelling this app stores *and* an already-parsed datetime,
    because the three fields `/api/latest` publishes arrive in three shapes:
    `ts` is the device's own string via `db.iso_z` (`...Z`), `received_at` is
    `datetime.now(UTC).isoformat()` (`...+00:00`), and `opened_at` has already
    been through `datetime.fromisoformat` inside `db.get_open_events`.
    Publishing them as stored would hand a consumer three formats for fields
    whose whole purpose is to be compared against each other.

    A value with no offset is read as UTC rather than rejected: every writer in
    this app is UTC, and refusing here would take the endpoint down over a row
    it can still describe correctly. Note the failure this prevents is silent
    rather than loud — a naive value handed straight to `astimezone` is read as
    *local* time, so a poll that landed at noon UTC would publish as 16:00Z and
    a consumer's staleness clock would run four hours fast.
    """
    if value is None:
        return None
    parsed = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _public_event(event):
    """One open event as `/api/latest` publishes it.

    A whitelist rather than a passthrough, and named rather than inlined so the
    contract with the hub has one place to be read and one place to be tested.
    `db.get_open_events` carries `id`, `fans_engaged`, `notified_value` and
    `renotified_at` as well — this app's own notification bookkeeping, which
    means nothing to a consumer and which publishing would make a contract.
    """
    return {field: event[field] for field in _OPEN_EVENT_FIELDS} | {
        "opened_at": _iso_utc(event["opened_at"])
    }


# The `weather_alerts` fields `/api/weather-alerts` publishes, split by whether
# they are clocks. A whitelist for the same reason `_OPEN_EVENT_FIELDS` is one:
# a column added to the table later is private until someone publishes it on
# purpose. Between them these happen to cover every stored column today.
_ALERT_FIELDS = ("id", "event", "severity", "certainty", "urgency", "headline")
_ALERT_CLOCK_FIELDS = ("onset", "ends", "expires", "first_seen_at", "last_seen_at")


def _alert_clock(value):
    """`_iso_utc` for a third-party timestamp, falling back to the raw string.

    Every other clock this app publishes was written by a process in this repo,
    which is why `_iso_utc` is allowed to raise on those -- an unparseable one
    would be our own bug. These came from NWS. A stamp we cannot normalise must
    not 500 the whole feed, because the consumer would then see an error where
    the honest answer is "here is the alert, and here is its `ends` exactly as
    published". Losing a tornado warning over its end time is the wrong trade
    in the one direction this endpoint cares about.

    `OverflowError` is in the tuple because `astimezone` raises it, not
    `ValueError`, when the offset carries the result out of `datetime`'s range
    -- `"9999-12-31T23:59:59-12:00"` is the reproducer, and it 500s the whole
    feed for as long as NWS keeps publishing that alert. Two accessor styles,
    two exception classes; caught in review, not by the first bad-clock test,
    whose fixture was an unparseable string and so only ever exercised
    `ValueError`.
    """
    try:
        return _iso_utc(value)
    except (TypeError, ValueError, OverflowError):
        return value


def _public_alerts(alerts):
    """The stored alerts as `/api/weather-alerts` publishes them, or None.

    **None passes through as None.** It means "no poll has ever succeeded", and
    mapping it to `[]` here would undo the whole point of the endpoint -- see
    its docstring.
    """
    if alerts is None:
        return None
    return [
        {field: alert[field] for field in _ALERT_FIELDS}
        | {field: _alert_clock(alert[field]) for field in _ALERT_CLOCK_FIELDS}
        for alert in alerts
    ]


# "today" == since local midnight, not the last 24h — it's the single-day
# detail view (#46). Bucket is 60 s (indoor poll cadence is 30 s → 2 samples
# per bucket) so the finer granularity actually shows up.
RANGES = {
    "today": {"days": "today", "bucket_seconds": 60},
    "7d": {"days": 7, "bucket_seconds": 300},
    "30d": {"days": 30, "bucket_seconds": 900},
}

# Outdoor readings publish every 15 min at the source, so bucket sizes are
# scaled up — indoor's 5-min bucket over 7d would leave most outdoor buckets
# empty and paint a jittery gap-riddled line. For "today", bucket == source
# cadence (900 s); no point sub-bucketing below what the source produces.
OUTDOOR_RANGES = {
    "today": {"days": "today", "bucket_seconds": 900},
    "7d": {"days": 7, "bucket_seconds": 900},
    "30d": {"days": 30, "bucket_seconds": 3600},
}

# The range control's buttons, in the order they are drawn -- narrowest first,
# so the row reads left-to-right from detail to context (#46). The template
# renders from this dict; nothing in `dashboard.html` names a range.
RANGE_LABELS = {"today": "Today", "7d": "7 days", "30d": "30 days"}

# The one place the page's opening range is written down (#108).
#
# It used to be written down four times across three surfaces -- twice as a
# `request.args.get(..., "7d")` default below, once as `aria-pressed="true"` on
# a button in the template, and once as `state.range = "7d"` in
# `dashboard.js` -- with nothing holding them in step. The template now derives
# `aria-pressed` from this constant and `dashboard.js` reads the pressed button
# back out of the DOM, so changing the default is this line and nothing else.
#
# `today` is local midnight, not the last 24 h (see `_since_for`), so shortly
# after midnight the page opens on a nearly empty chart -- and a dashboard left
# open overnight collapses to it at 00:00 on the five-minute refresh. That is
# the literal meaning of the button and is what Tom asked for on #108; the
# 7-day view is one click away.
#
# Whose local, specifically: the WEB PROCESS's, via `datetime.now().astimezone()`.
# Not `AWAIR_TZ`, which only `awair.solar` reads. The homelab box is
# `America/New_York` and sets no `AWAIR_TZ`, so the window follows Tom's wall
# clock and the solar markers fall back to UTC -- they can pick different days
# for a few hours each evening. That divergence predates this change and is
# unaffected by it (clicking Today always did exactly this); it is named here
# because #108 makes it the default rather than a click.
DEFAULT_RANGE = "today"

# Open-Meteo returns precipitation in mm. The dashboard displays inches — Tom's
# expected scale on #31 was "tenths of an inch". Conversion happens at the API
# boundary so storage stays raw (same shape as temperature: DB in Celsius,
# display convert via TEMPERATURE_UNIT).
_MM_PER_INCH = 25.4
# Open-Meteo returns MSL pressure in hPa. The dashboard displays inHg — US
# weather convention, matches the imperial units used for temperature and
# precipitation. Conversion at the API boundary (same pattern as precip).
_HPA_PER_INHG = 33.8639

# How many source publish intervals an outdoor observation stays on the
# combined temperature chart after the one that should have replaced it never
# arrived (#109).
#
# Two, not one: at exactly one, a single skipped poll punches a hole in the
# trace, and the poller skips for ordinary reasons -- a restart, a WAN blip --
# that are not an outage. At two, one missed publish is bridged.
#
# The bound exists at all because the alternative is worse than a gap. Held
# indefinitely, a dead outdoor poller renders as a perfectly flat outdoor line
# beside a moving indoor one -- on a chart whose question is "does indoor
# follow outdoor", that is not a missing answer but a wrong one.
_OUTDOOR_CARRY_INTERVALS = 2


def _since_for(spec):
    """Resolve a RANGES/OUTDOOR_RANGES spec to a UTC `since` datetime.

    `days: "today"` == local midnight (system TZ), everything else == N days
    back from now. Local midnight is the intuitive "today" — the app is a
    home dashboard on Tom's homelab, and Tom reads it in local time.
    """
    if spec["days"] == "today":
        local_midnight = (
            datetime.now()
            .astimezone()
            .replace(hour=0, minute=0, second=0, microsecond=0)
        )
        return local_midnight.astimezone(UTC)
    return datetime.now(UTC) - timedelta(days=spec["days"])


def _range_name_and_spec():
    name = request.args.get("range", DEFAULT_RANGE)
    if name not in RANGES:
        abort(400, f"range must be one of {sorted(RANGES)}")
    return name, RANGES[name]


def _range_params():
    _, spec = _range_name_and_spec()
    return _since_for(spec), spec["bucket_seconds"]


def _outdoor_range_params():
    name = request.args.get("range", DEFAULT_RANGE)
    if name not in OUTDOOR_RANGES:
        abort(400, f"range must be one of {sorted(OUTDOOR_RANGES)}")
    spec = OUTDOOR_RANGES[name]
    return _since_for(spec), spec["bucket_seconds"]


def _outdoor_carry_max_age_seconds():
    """How long one outdoor observation may be held onto the chart grid (#109).

    A function rather than a module constant so the derivation from
    `outdoor.SOURCE_INTERVAL_SECONDS` is *observable*: bound at import time,
    `2 * 900` and a literal `1800` are indistinguishable to every test that
    can be written, and the whole claim being made here is that this number
    tracks the source cadence rather than restating it. Read per call, a test
    can move the cadence and watch the window follow -- which is the only way
    to tell a derivation from a coincidence while the cadence happens to be
    900 (#109 review).

    `outdoor.SOURCE_INTERVAL_SECONDS` already warns if Open-Meteo stops
    publishing quarter-hourly; this is what makes that warning actionable
    here rather than merely logged.
    """
    return _OUTDOOR_CARRY_INTERVALS * outdoor.SOURCE_INTERVAL_SECONDS


def _outdoor_temp_on_grid(outdoor_rows, grid, unit):
    """The outdoor temperature trace, in display units, on the indoor x-grid (#109).

    `outdoor_rows` is `db.outdoor_readings_since(conn, ("temp",), ...)` --
    `[(epoch_seconds, celsius)]` -- and `grid` is `metrics["temp"]["t"]`, the
    bucket stamps the indoor temperature chart is already drawn against.

    The two series are sampled an order of magnitude apart (a 30 s indoor poll
    bucketed to 60 s on `today`, against a quarter-hourly outdoor publish), and
    uPlot takes exactly one x array per chart, so the coarse side is held onto
    the fine side's stamps by `series.carry_forward`. Not resampled the other
    way: the indoor trace is the subject of this chart and its detail is the
    thing worth keeping.

    Converted *before* the carry rather than after, so each observation is
    converted once rather than once per grid stamp it is held across -- and so
    the conversion plainly applies to the readings rather than to the drawing.

    NULL temps are not filtered here on purpose: `units.from_celsius` passes
    None through and `carry_forward` drops it, and that rule -- an empty
    window is "nothing landed", never a held value and never evidence of
    freshness -- belongs in one place rather than two.
    """
    points = list(outdoor_rows)
    if unit != "C":
        points = [(t, units.from_celsius(value, unit)) for t, value in points]
    return carry_forward(points, grid, _outdoor_carry_max_age_seconds())


# How many of the head's own report windows a mini split observation stays on
# the temperature chart after the one that should have replaced it never
# arrived (#139).
#
# Two, for the same reason `_OUTDOOR_CARRY_INTERVALS` is two: at one, a single
# missed report punches a hole in the trace, and this source misses for
# ordinary reasons -- the bridge restarting, a SmartThings 429 -- that are not
# an outage. The bound itself is what matters, and it is the same argument #109
# makes: held indefinitely, a dead bridge renders as a flat draw and a frozen
# room temperature beside a moving indoor line, which is a wrong answer rather
# than a missing one.
_MINISPLIT_CARRY_INTERVALS = 2

# The mini split columns `_minisplit_on_grid` reads, in the order it unpacks
# them. `ts` is not here: `db.minisplit_readings_since` always returns it first,
# as epoch seconds -- and `ts` is the bridge CYCLE's clock, which is why the
# window's own bounds have to be read as columns. The draw is measured over the
# window; the row is drawn at the cycle that reported it.
_MINISPLIT_SERIES_COLUMNS = (
    "temp",
    "humid",
    "delta_wh",
    "window_start",
    "window_close",
)


def _minisplit_carry_max_age_seconds():
    """How long one mini split observation may be held onto the chart grid (#139).

    A function rather than a module constant for the reason #109's review gave
    for its sibling: bound at import, `2 * 800` and a literal `1600` are
    indistinguishable to every test that can be written, and the claim being
    made is that this window tracks the source's report cadence rather than
    restating a number. Read per call, a test can move
    `minisplit.MAX_REPORT_WINDOW_SECONDS` and watch the bound follow.

    That constant is the longest window *measured* (800 s), not a published
    cadence -- the device reports when it likes. So this bound is empirical on
    both sides, and if the head starts reporting on a slower schedule the trace
    will break where it used to hold. That is the honest failure: a break says
    "no fresh report", which is exactly what would be true.
    """
    return _MINISPLIT_CARRY_INTERVALS * minisplit.MAX_REPORT_WINDOW_SECONDS


def _minisplit_on_grid(rows, grid, unit):
    """The mini split's room temperature and metered draw, on the indoor x-grid.

    `rows` is `db.minisplit_readings_since(conn, DINING, _MINISPLIT_SERIES_COLUMNS, ...)`
    and `grid` is `metrics["temp"]["t"]`, the stamps the indoor temperature
    chart is already drawn against. Returns `(temperature, watts)`, two flat
    lists each exactly as long as `grid` -- the same shape, and for the same
    uPlot reason, as `_outdoor_temp_on_grid`. Since #156 these two are the
    Great room card's head lines rather than overlays on the temp card; the
    grid is the same one either way, because that card draws the Awair's own
    bucketed average as its room line.

    The head's humidity travels in the same rows and is not read here: it
    belongs to the humidity card, whose grid is its own (`_head_humid_on_grid`).

    **The draw published here is the metered mean over each report window, not
    the head's spot reading.** The spot value read 30.0 W across three
    consecutive windows whose metered energy implied 45, 54 and 65 W, so a
    chart of it is a flat line that happens to be drawn from live data. See
    `minisplit.metered_watts`, which owns the refusal to derive one from the
    other.

    Both series are drawn at the row's `ts`, which is the bridge cycle that
    reported the reading. For the temperature that is its observation time. For
    the draw it is up to one cycle later than the window it measures, and
    consecutive cycles re-reporting one window repeat its mean -- a hold, which
    is what `carry_forward` would do with the gap anyway.

    The two carry separately but share one bound and one set of rows: a row
    with a temperature and no datable window holds its temperature and
    contributes no draw, which is **every** row until parsons-pulse #182
    deploys.

    A stored stamp that will not parse costs that row's draw and nothing else.
    Letting it raise was the first shape of this function, and the blast radius
    was wrong: `/api/series` has no handler, so one bad `window_start` would
    blank every card on the page -- including the indoor readings, which have
    nothing to do with this feed. Three processes share this file and the
    column carries no CHECK, so "we wrote it, therefore it parses" is a
    guarantee this function is not the right place to bet the dashboard on.
    """
    temps = []
    watts = []
    max_age = _minisplit_carry_max_age_seconds()
    for epoch, temp, _humid, delta_wh, window_start, window_close in rows:
        if unit != "C":
            temp = units.from_celsius(temp, unit)
        temps.append((epoch, temp))
        watts.append((epoch, _metered_watts_of(delta_wh, window_start, window_close)))
    return (
        carry_forward(temps, grid, max_age),
        carry_forward(watts, grid, max_age),
    )


def _head_humid_on_grid(rows, columns, grid):
    """One head's own relative humidity, carried onto a card's grid (#156).

    `columns` is the column tuple `rows` was read with, so the humidity's
    position is derived rather than typed -- the two heads are read with
    different column lists and an index literal here would be right for one of
    them.

    No unit conversion and none possible: a relative humidity is a percent on
    every surface this project has. It shares the humidity card's own y axis
    for the same reason the outdoor temperature shares the temp card's -- same
    quantity, same unit, and the gap between the lines is the point.

    Carried, not bucketed, and held by the same bound as the head's
    temperature: the source is one reading per bridge cycle, so there is no
    sub-bucket detail to average away. A head that reports no humidity at all
    -- which may be both of ours, see `minisplit._head_humidity` -- produces a
    full-length run of None, which draws as nothing and reads as a break.
    """
    index = 1 + columns.index("humid")
    return carry_forward(
        [(row[0], row[index]) for row in rows],
        grid,
        _minisplit_carry_max_age_seconds(),
    )


# How many indoor buckets one basement average stays on the temperature chart
# after the bucket that should have replaced it came up empty. Two, for the
# reason `_OUTDOOR_CARRY_INTERVALS` is two: one missed poll is bridged, a
# longer silence is a break.
_BASEMENT_CARRY_BUCKETS = 2

# The basement columns `/api/series` reads, in the order its two grid helpers
# unpack them. One query for both cards: the sensor publishes a temperature and
# a humidity from the same part a moment apart, stored on one row, and reading
# the row twice to draw two cards would be two scans of the same minutes.
_BASEMENT_SERIES_COLUMNS = ("temp", "humid")


def _basement_carry_max_age_seconds(bucket_seconds):
    """How long one basement bucket may be held onto the chart grid.

    Measured in the chart's own buckets rather than the sensor's 60 s publish,
    because the basement rows are bucketed onto that grid before they are
    carried: on 30 d one stamp is fifteen minutes of readings, and a bound of
    two *minutes* would null every stamp that is not an exact bucket start.
    """
    return _BASEMENT_CARRY_BUCKETS * bucket_seconds


def _basement_on_grid(points, grid, bucket_seconds):
    """One basement series, bucket-averaged, then held onto a card's x-grid.

    **Averaged into `bucket_seconds` first**, the same buckets the card's own
    line is drawn from, so on 7 d and 30 d each stamp is the mean of its bucket
    rather than whichever single minute happened to land at its start. Then
    held by `carry_forward`, whose stamps line up exactly because `bucket`
    snaps both series to the same boundaries.

    Nulls are dropped before bucketing, not carried into it: `bucket` sums the
    values in a window, so one None would raise. For the temperature that
    cannot happen (the column is NOT NULL); for the humidity it is the ordinary
    state of every row polled before #156 and of every row whose second GET
    failed, and dropping it is the same rule the rest of this module keeps --
    an empty window is "nothing landed", never a held value.

    The grid only spans the card's own data range, so an Awair outage hides the
    basement line over the same stretch. That is a property of drawing onto an
    indoor card, stated here rather than fixed.
    """
    bucketed = bucket([(t, v) for t, v in points if v is not None], bucket_seconds)
    return carry_forward(
        zip(bucketed["t"], bucketed["avg"], strict=True),
        grid,
        _basement_carry_max_age_seconds(bucket_seconds),
    )


def _basement_temp_on_grid(rows, grid, bucket_seconds, unit):
    """The basement temperature trace, in display units, on the temp card's grid.

    `rows` is `db.basement_readings_since(conn, since, _BASEMENT_SERIES_COLUMNS)`
    -- `[(epoch_seconds, celsius, percent)]` -- and `grid` is
    `metrics["temp"]["t"]`. Converted before the bucketing so each reading is
    converted once rather than once per stamp it is held across.
    """
    return _basement_on_grid(
        [(t, _in_unit(celsius, unit)) for t, celsius, _humid in rows],
        grid,
        bucket_seconds,
    )


def _basement_humid_on_grid(rows, grid, bucket_seconds):
    """The basement humidity trace on the humidity card's grid (#156).

    The same rows as `_basement_temp_on_grid` read in the same query, and no
    conversion: a percent is a percent whatever `TEMPERATURE_UNIT` says. The
    grid is the humidity card's own -- `metrics["humid"]["t"]`, which is not
    `metrics["temp"]["t"]`: the two are bucketed from the same readings but
    each drops the rows where its own column is null, so a reading that carried
    a temperature and no humidity shortens one grid and not the other.
    """
    return _basement_on_grid(
        [(t, humid) for t, _celsius, humid in rows], grid, bucket_seconds
    )


def _basement_watch(conn, now):
    """The basement watch (parsons-pulse #205), read with its own windows.

    **Deliberately not the chart's range.** Every other block on
    `/api/series` is a view of whatever span the reader clicked; this one is a
    verdict about *now*, and a verdict whose evidence shrank when somebody
    pressed "Today" would be a different rule on each button. Both windows
    come from `basement_watch`, which derives them from its own constants.

    Takes the open connection rather than the rows, because the two queries
    here answer to this function alone — nothing else on the page reads a
    window this wide.
    """
    since = datetime.fromtimestamp(now, UTC) - basement_watch.history_lookback()
    outdoor_since = datetime.fromtimestamp(now, UTC) - timedelta(
        seconds=basement_watch.attribution_lookback_seconds()
    )
    return basement_watch.watch(
        db.basement_readings_since(conn, since),
        db.outdoor_readings_since(conn, ("temp",), outdoor_since),
        now,
    )


def _watch_payload(watch, unit):
    """One `basement_watch.Watch` as JSON, temperatures in display units.

    Converted here and not in `basement_watch`, which stays in the units the
    rows are stored in — the same boundary every other temperature on this
    endpoint crosses, so the badge cannot print a Celsius number beside a
    Fahrenheit line.

    `status` is the whole contract for the card: `"on"` draws the badge,
    `"clear"` and `"unknown"` draw nothing. They are two keys rather than one
    boolean because they are two different facts — "the basement is fine" and
    "we have no reading to judge" — and a dashboard with no grey state can
    render them identically without the payload having to pretend they are
    the same.
    """
    return {
        "status": watch.status,
        "since": watch.since,
        "basement": units.from_celsius(watch.basement, unit),
        "outdoor_high": units.from_celsius(watch.outdoor_high, unit),
    }


def _metered_watts_of(delta_wh, window_start, window_close):
    """`minisplit.metered_watts` over two stored ISO stamps, or None.

    `TypeError` covers the naive/aware mix a hand-edited stamp could produce
    (`datetime - datetime` raises rather than returning something wrong), and
    `ValueError` covers an unparseable one. Both answer None, which is the same
    answer an undatable window gets from the parser -- a missing draw, not a
    broken page.
    """
    try:
        return minisplit.metered_watts(
            delta_wh,
            None if window_start is None else datetime.fromisoformat(window_start),
            None if window_close is None else datetime.fromisoformat(window_close),
        )
    except (TypeError, ValueError):
        return None


def _countable_windows(rows, columns, since_epoch):
    """`[((start, close), delta_wh)]` for the report windows a card may bill.

    The energy behind the azure Draw line, and *only* that: a row is counted
    exactly when `_metered_watts_of` gives that row a number, so the cost under
    a room card totals the windows drawn on it. A row whose window the bridge
    could not date is drawn as no draw at all (see `_minisplit_on_grid`), and
    billing it would put energy in the total that the chart above denies —
    where leaving it out matches a visible break. It is an undercount either
    way, and the honest undercount is the one the picture agrees with.

    Keyed on the device's own window bounds, which is what makes
    `energy.metered` able to de-duplicate: those bounds are the only thing on
    the row that says "this is the window you have already seen" when the next
    bridge cycle repeats it.

    `rows` carries up to one carry window of rows from *before* the range —
    `/api/series` reads them so the chart's left edge has something to hold —
    and `since_epoch` is what keeps that lookback out of the total. Without it
    every range would quietly bill one extra window, which on `today` shortly
    after midnight is most of the figure.

    Positions are derived from `columns` for `_head_humid_on_grid`'s reason:
    the two heads are read with different column lists, and an index literal
    here would be right for one of them.
    """
    delta_at = 1 + columns.index("delta_wh")
    start_at = 1 + columns.index("window_start")
    close_at = 1 + columns.index("window_close")
    counted = []
    for row in rows:
        if row[0] < since_epoch:
            continue
        window = (row[start_at], row[close_at])
        if _metered_watts_of(row[delta_at], *window) is not None:
            counted.append((window, row[delta_at]))
    return counted


def _energy_payload(rows, columns, since_epoch):
    """One room card's cost block, from the rows that card is already drawn from.

    No query of its own: both endpoints already read `delta_wh` and the window
    bounds for the Draw line, so the cost is a second reading of rows that are
    in hand rather than a second scan of the table.
    """
    return energy.payload(_countable_windows(rows, columns, since_epoch))


# How long the bedroom head's own temperature stays on the Bedroom card after
# the head switches off (scope 2026-10-31, step 4). `/status` keeps publishing
# an off head's last temperature, so past the grace window the number is a
# stale reading drawn as a live one. Thirty minutes keeps the drift just after
# a switch-off visible and drops the rest.
BEDROOM_TEMP_GRACE_SECONDS = 30 * 60

# The columns `_bedroom_series` unpacks, in its order. `raw` is not here and
# must never be: the head's raw status carries device identifiers, and this
# endpoint is on the unauthenticated dashboard (ADR-019).
_BEDROOM_SERIES_COLUMNS = (
    "temp",
    "switch",
    "setpoint",
    "target",
    "delta_wh",
    "window_start",
    "window_close",
)


def _bedroom_temp_shown(rows):
    """One bool per `(epoch, switch)` row: draw that row's head temperature?

    Yes while the head is on, and while it is off but last read on no more
    than `BEDROOM_TEMP_GRACE_SECONDS` ago. A switch the bridge did not report
    (None) is not "off", so it shows. An off head with no on reading in
    `rows` at all is hidden -- the caller reads one grace window before the
    range so an on reading just before the left edge still counts.
    """
    shown = []
    last_on = None
    for epoch, switch in rows:
        if switch == "on":
            last_on = epoch
        recently_on = (
            last_on is not None and epoch - last_on <= BEDROOM_TEMP_GRACE_SECONDS
        )
        shown.append(switch != "off" or recently_on)
    return shown


def _in_unit(celsius, unit):
    """A stored Celsius value in the display unit, None passing through."""
    if celsius is None or unit == "C":
        return celsius
    return units.from_celsius(celsius, unit)


def _bedroom_series(rows, since_epoch, until_epoch, unit):
    """The Bedroom card's traces on the bedroom head's own rows.

    `rows` is `db.minisplit_readings_since(conn, BEDROOM, _BEDROOM_SERIES_COLUMNS,
    ...)` read from one grace window before `since_epoch`; rows before it only
    decide whether the first rows in range show their temperature. Own x-axis
    rather than the indoor grid because the bedroom has no Awair to share one
    with, and gaps longer than the dining trace's carry bound become breaks.

    The first and last stamps are always `since_epoch` and `until_epoch`, None
    in every column, so the card's auto-fitted x-axis spans the range the other
    cards do: a head recorded for two of seven days reads as two days of
    seven, and an empty table still draws an empty range rather than nothing.
    """
    shown = _bedroom_temp_shown([(row[0], row[2]) for row in rows])
    t = []
    columns = {"temp": [], "setpoint": [], "target": [], "watts": []}
    for row, show in zip(rows, shown, strict=True):
        epoch, temp, _switch, setpoint, target, delta_wh, start, close = row
        if epoch < since_epoch:
            continue
        t.append(epoch)
        columns["temp"].append(_in_unit(temp, unit) if show else None)
        columns["setpoint"].append(_in_unit(setpoint, unit))
        columns["target"].append(_in_unit(target, unit))
        columns["watts"].append(_metered_watts_of(delta_wh, start, close))
    drawn = break_gaps(t, columns, _minisplit_carry_max_age_seconds())
    return _anchored(drawn, since_epoch, until_epoch)


def _anchored(drawn, since_epoch, until_epoch):
    """`drawn` with a None stamp at each end of the range."""
    return {
        name: [
            since_epoch if name == "t" else None,
            *values,
            until_epoch if name == "t" else None,
        ]
        for name, values in drawn.items()
    }


# The bedroom columns the temp and humidity cards read, in the order
# `_bedroom_overlays` unpacks them. A strict subset of `_BEDROOM_SERIES_COLUMNS`
# -- the Bedroom card's own setpoint, target and draw are its own business --
# and `switch` is here for the same reason it is there: `/status` keeps
# publishing an off head's last reading, so the grace rule needs it.
_BEDROOM_OVERLAY_COLUMNS = ("temp", "humid", "switch")


def _masked_carry(points, visible, grid):
    """`points` held onto `grid`, nulled wherever the newest row is hidden.

    Two carries over the same rows rather than one, and the second one is what
    makes the first honest. Dropping a hidden row from `points` would leave the
    previous *shown* row to carry across it -- up to a full report window of an
    off head's last temperature, drawn as live -- because `carry_forward`
    treats a None as "nothing landed in this window" rather than as "the
    reading ends here". Carrying the visibility beside the value asks the
    question the grid stamp actually poses: what is the newest row at or before
    this stamp, and may it be drawn?

    `visible` is `[(epoch, 1.0 or 0.0)]` -- numbers rather than bools because
    `carry_forward` holds values, and a float is what every other series it
    holds looks like.
    """
    max_age = _minisplit_carry_max_age_seconds()
    held = carry_forward(points, grid, max_age)
    shown = carry_forward(visible, grid, max_age)
    return [value if flag else None for value, flag in zip(held, shown, strict=True)]


def _bedroom_overlays(rows, temp_grid, humid_grid, unit):
    """The bedroom head's temperature and humidity, each on its card's grid (#156).

    `rows` is `db.minisplit_readings_since(conn, BEDROOM, _BEDROOM_OVERLAY_COLUMNS,
    ...)`, read from one grace window *and* one carry window before the range so
    that a row before the left edge can both start the grace and hold the first
    stamps.

    Both traces obey the Bedroom card's off-head grace rule
    (`_bedroom_temp_shown`), and that is the whole reason this is one function:
    the bridge republishes an off head's last reading, so an unmasked line
    would draw yesterday evening's bedroom across a morning the head spent off.
    Dining's traces need no such rule and have none -- that head runs.

    The temperature is converted and the humidity is not; see
    `_head_humid_on_grid` for why there is nothing to convert.
    """
    shown = _bedroom_temp_shown([(epoch, switch) for epoch, _t, _h, switch in rows])
    temps, humids, visible = [], [], []
    for (epoch, temp, humid, _switch), show in zip(rows, shown, strict=True):
        temps.append((epoch, _in_unit(temp, unit)))
        humids.append((epoch, humid))
        visible.append((epoch, 1.0 if show else 0.0))
    return (
        _masked_carry(temps, visible, temp_grid),
        _masked_carry(humids, visible, humid_grid),
    )


def _bedroom_overlay_lookback():
    """How far before the range `/api/series` reads the bedroom head.

    The grace window **and** a carry window, because the two answer different
    questions about the same row: the grace decides whether a row in range may
    be drawn at all (a head switched off needs an on reading up to 30 minutes
    earlier), and the carry decides whether the first grid stamps have anything
    to hold. Either one alone leaves a correct-looking line that is missing its
    left edge or showing an off head.
    """
    return BEDROOM_TEMP_GRACE_SECONDS + _minisplit_carry_max_age_seconds()


# ---------------------------------------------------------------------------
# The humidity view: dew point per place, and the main zone against a target
# (#161). Served by `/api/humidity`, which draws two cards.
# ---------------------------------------------------------------------------

#: One colour and one label per PLACE, keyed by the feed name.
#:
#: The colours are the ones those places already have on the temp and humidity
#: cards -- "one colour per place rather than per trace" is the rule
#: `--series-basement` records, and the dew point card is a third trace for
#: five of these six places. Only the humidifier needed a new one.
#:
#: `test_every_feed_has_a_place_on_the_dew_point_card` holds this against
#: `feeds.FEEDS`: the card draws one line per feed, so a seventh feed either
#: gets a colour here on purpose or fails that test. It cannot quietly not
#: appear, which is what a hand-written list of places on the card would have
#: allowed.
PLACE_SERIES = {
    "awair": ("Great room (Awair)", "--series-temp"),
    "basement": ("Basement", "--series-basement"),
    "outdoor": ("Outdoor", "--series-outdoor-temp"),
    "minisplit-dining": ("Dining head", "--series-dining-head"),
    "minisplit-bedroom": ("Bedroom head", "--series-bedroom-head"),
    "humidifier": ("Humidifier", "--series-humidifier"),
}

#: How many quarter-hour solar intervals one solar observation stays on the
#: `today` diverging-watts grid before a missed poll becomes a gap (#179).
#: Two, for `_OUTDOOR_CARRY_INTERVALS`' reason: one skipped poll is bridged,
#: a longer silence draws as a break rather than a flat production line.
_SOLAR_CARRY_INTERVALS = 2

#: The mini split columns `/api/power` reads per head.
_POWER_MINISPLIT_COLUMNS = ("delta_wh", "window_start", "window_close")


def _solar_carry_max_age_seconds():
    """How long one solar reading may be held onto the `today` watts grid.

    A function rather than a constant so derivation from
    `solar_production.SOURCE_INTERVAL_SECONDS` is observable in tests.
    """
    return _SOLAR_CARRY_INTERVALS * solar_production.SOURCE_INTERVAL_SECONDS


def _head_watts_on_grid(rows, grid):
    """One mini split head's metered watts carried onto `grid`."""
    points = [
        (epoch, _metered_watts_of(delta_wh, start, close))
        for epoch, delta_wh, start, close in rows
    ]
    return carry_forward(points, grid, _minisplit_carry_max_age_seconds())


def _power_today_payload(dining_rows, bedroom_rows, solar_rows, since, now):
    """Diverging 5-minute watts payload for `/api/power?range=today`."""
    since_epoch = since.timestamp()
    until_epoch = now.timestamp()
    grid = _grid(since_epoch, until_epoch, power.TODAY_BUCKET_SECONDS)
    dining_windows = power.windows_in_range(
        _countable_windows(dining_rows, _POWER_MINISPLIT_COLUMNS, since_epoch),
        since_epoch,
        until_epoch,
    )
    bedroom_windows = power.windows_in_range(
        _countable_windows(bedroom_rows, _POWER_MINISPLIT_COLUMNS, since_epoch),
        since_epoch,
        until_epoch,
    )
    solar_in_range = [(ep, w) for ep, w in solar_rows if ep >= since_epoch]
    return {
        "mode": "watts",
        "unit": "W",
        "t": grid,
        "solar_w": carry_forward(solar_rows, grid, _solar_carry_max_age_seconds()),
        "dining_w": _head_watts_on_grid(dining_rows, grid),
        "bedroom_w": _head_watts_on_grid(bedroom_rows, grid),
        "summary": power.summary(
            dining_windows,
            bedroom_windows,
            solar_in_range,
            solar_production.SOURCE_INTERVAL_SECONDS,
        ),
    }


def _power_now_and_tz():
    """Current UTC instant and process-local timezone for `/api/power`."""
    local_now = datetime.now().astimezone()
    return local_now.astimezone(UTC), local_now.tzinfo


def _power_since(spec, now, tz):
    """Local midnight starting `/api/power`'s calendar-day window, in UTC.

    `today` starts at today's local midnight (1 calendar day); `7d` and `30d`
    start `days - 1` calendar days earlier so every historical `kWh/day` bar
    spans a full 24-hour local calendar day instead of slicing mid-day through
    the oldest date and dropping its daylight solar production and daytime HVAC
    draw.
    """
    days = 1 if spec["days"] == "today" else spec["days"]
    start_date = now.astimezone(tz).date() - timedelta(days=days - 1)
    return datetime(
        start_date.year, start_date.month, start_date.day, tzinfo=tz
    ).astimezone(UTC)


def _power_daily_payload(dining_rows, bedroom_rows, solar_rows, since, now, tz):
    """Diverging daily kWh bar payload for `/api/power?range=7d|30d`."""
    since_epoch = since.timestamp()
    until_epoch = now.timestamp()
    dining_windows = power.windows_in_range(
        _countable_windows(dining_rows, _POWER_MINISPLIT_COLUMNS, since_epoch),
        since_epoch,
        until_epoch,
    )
    bedroom_windows = power.windows_in_range(
        _countable_windows(bedroom_rows, _POWER_MINISPLIT_COLUMNS, since_epoch),
        since_epoch,
        until_epoch,
    )
    solar_in_range = [
        (ep, w) for ep, w in solar_rows if since_epoch <= ep <= until_epoch
    ]
    bars = power.daily_bars(
        dining_windows,
        bedroom_windows,
        solar_in_range,
        since,
        now,
        tz,
        solar_production.SOURCE_INTERVAL_SECONDS,
    )
    partial_days = sum(1 for flag in bars["solar_partial"] if flag)
    missing_days = power.missing_solar_days(
        bars["solar_kwh"],
        since,
        now,
        tz,
        solar_production.SOURCE_INTERVAL_SECONDS,
    )
    return {
        "mode": "daily_kwh",
        "unit": "kWh",
        **bars,
        "summary": power.summary(
            dining_windows,
            bedroom_windows,
            solar_in_range,
            solar_production.SOURCE_INTERVAL_SECONDS,
            solar_partial_days=partial_days,
            solar_missing_days=missing_days,
        ),
    }


#: The dew point card's series, in `feeds.MOISTURE_FEEDS` order, as the template
#: renders them: one `<span class="place">` per entry, read back by
#: `dashboard.js`. The server owns the list for the same reason it owns the
#: range buttons (#108) -- a copy in the JS is a copy nothing keeps in step.
DEWPOINT_PLACES = tuple(
    {
        "key": feed.name,
        "label": PLACE_SERIES[feed.name][0],
        "color_var": PLACE_SERIES[feed.name][1],
    }
    for feed in feeds.MOISTURE_FEEDS
    if feed.name in PLACE_SERIES
)

#: The two columns every feed's dew point is computed from. Every table a feed
#: writes has both, which is what makes one loop over `feeds.FEEDS` possible.
_MOISTURE_COLUMNS = ("temp", "humid")

#: How many of the coarser of (a feed's cadence, the chart's bucket) one
#: observation is held for on the humidity view's grid. Two, for
#: `_OUTDOOR_CARRY_INTERVALS`' reason: one missed poll is bridged, a longer
#: silence is a break.
#:
#: The `max` is what makes one rule serve six feeds whose cadences differ by
#: 30x. Two *cadences* alone would null almost every stamp for the Awair on
#: the 30 d view (60 s of carry across 900 s stamps); two *buckets* alone
#: would hold an outdoor reading for half an hour on the `today` view, which
#: is less than its own publish interval and so draws a healthy feed as
#: dashes.
_MOISTURE_CARRY_INTERVALS = 2

#: The humidifier columns the shading spans are read from, in the order
#: `main_zone.spans` unpacks them after the epoch.
_HUMIDIFIER_SPAN_COLUMNS = ("switch", "water_lacks", "water_tank_lifted")


def _moisture_carry_max_age_seconds(feed, bucket_seconds):
    """How long one of `feed`'s observations may be held on the shared grid.

    A function, not a constant, so the derivation from each poller's own
    `poll_seconds` is observable: a test can move
    `AWAIR_HUMIDIFIER_POLL_SECONDS` and watch this window follow, which is the
    only way to tell a derivation from a coincidence while the number happens
    to be 300 (#109's review, applied to a sixth feed).
    """
    return _MOISTURE_CARRY_INTERVALS * max(feed.poll_seconds(), bucket_seconds)


def _grid(since_epoch, until_epoch, bucket_seconds):
    """The humidity view's x stamps: the whole range, on bucket boundaries.

    Built from the RANGE rather than from any one feed's data, which is the
    difference between this view and the metric cards. Those borrow the
    Awair's own bucket stamps, so an Awair outage shrinks the x axis and takes
    every overlay on the card with it -- stated as a known property in
    `_basement_on_grid`. Here the subject is a comparison between six sources,
    no one of which owns the axis, and a reader needs "the humidifier was dry
    from Tuesday" to be in the same place on the chart whatever the Awair was
    doing.

    One consequence worth knowing: both cards always span the full range, so
    an empty database draws an empty week rather than nothing at all.
    """
    start = int(since_epoch // bucket_seconds) * bucket_seconds
    return list(range(start, int(until_epoch) + 1, bucket_seconds))


def _on_grid(points, grid, max_age_seconds, bucket_seconds):
    """`[(epoch, value)]` bucket-averaged, then held onto `grid`.

    The pattern `_basement_on_grid` established: average into the chart's own
    buckets first, so a stamp on the 30 d view is the mean of its fifteen
    minutes rather than whichever single reading landed on its boundary, then
    hold by `carry_forward` -- whose stamps line up exactly because `bucket`
    snaps to the same boundaries this grid is built on.

    Nulls are dropped before bucketing, never carried into it: `bucket` sums a
    window's values and one None would raise, and a None here means "this row
    had no reading", which is not a value.
    """
    bucketed = bucket([(t, v) for t, v in points if v is not None], bucket_seconds)
    return carry_forward(
        zip(bucketed["t"], bucketed["avg"], strict=True), grid, max_age_seconds
    )


def _dew_point_on_grid(rows, grid, feed, bucket_seconds, unit):
    """One place's dew point, in display units, on the shared grid.

    `rows` is `[(epoch, temp_c, humid)]` for one feed. Converted AFTER the
    dew point is computed and before the bucketing: the formula is a Celsius
    one (`awair.dewpoint`), and converting each observation once rather than
    once per stamp it is held across is the same ordering `_outdoor_temp_on_grid`
    uses.
    """
    points = [(epoch, _in_unit(value, unit)) for epoch, value in dewpoint.series(rows)]
    return _on_grid(
        points,
        grid,
        _moisture_carry_max_age_seconds(feed, bucket_seconds),
        bucket_seconds,
    )


def _target_on_grid(outdoor_rows, grid):
    """The target in force at each grid stamp, in percent.

    One step line, not two constants: the target drops when it is very cold
    out, so the line itself has to move with the outdoor temperature rather
    than the reader having to hold both numbers and the threshold in mind.

    A stamp with no outdoor reading gets the warm target -- see
    `main_zone.target_for`, which owns that choice and the reason for it.
    """
    temps = carry_forward(outdoor_rows, grid, _outdoor_carry_max_age_seconds())
    return [main_zone.target_for(temp) for temp in temps]


def _hours_below_target(conn, feed, now):
    """Hours the main zone was observed below target in the last 7 days.

    Its own fixed window, not the range the reader clicked, for
    `_basement_watch`'s reason: it is a figure about the past week, and one
    that shrank when somebody pressed "Today" would be a different statistic
    under the same label.

    The target is evaluated at each reading's own moment, because a week in
    January contains both of its values. Outdoor temperatures are put onto the
    readings' own stamps by the same carry the charts use, so a stretch with
    no outdoor reading is judged against the warm target rather than skipped.

    **The gap bound is the feed's own staleness window** (`AWAIR_HEALTH_STALE_POLLS`
    times its cadence, the figure `/health` already judges it by) rather than
    the two intervals the charts carry a line for. The two numbers answer
    different questions and the wider one is right here: a chart asks "is
    this observation still worth drawing", where a total asks "was the feed
    recording across this stretch at all", and `/health` is where this app
    has already written down its answer to the second. At the Awair's 30 s
    cadence that is three minutes, so an ordinary restart costs nothing and a
    real outage still contributes no hours.

    **This is the one deliberately expensive thing on the humidity view**: a
    7-day read of the main zone feed's humidity column, which is about 20,000
    rows at the Awair's 30 s cadence. It is one column and one index-ordered
    scan, it is in an endpoint of its own that the page fetches in parallel
    with the other four, and the figure is the one thing on the card that
    cannot be read off the chart.
    """
    since = now - timedelta(days=main_zone.BELOW_TARGET_DAYS)
    points = db.feed_readings_since(conn, feed.table, feed.head, ("humid",), since)
    outdoor_rows = db.outdoor_readings_since(
        conn, ("temp",), since - timedelta(seconds=_outdoor_carry_max_age_seconds())
    )
    stamps = [epoch for epoch, _humid in points]
    temps = carry_forward(outdoor_rows, stamps, _outdoor_carry_max_age_seconds())
    targets = dict(zip(stamps, (main_zone.target_for(t) for t in temps), strict=True))
    return main_zone.hours_below_target(
        points, lambda epoch: targets[epoch], feed.stale_after_seconds()
    )


def _feed_named(name):
    """The `feeds.Feed` with this name. Raises if there is none.

    Raising is right here and wrong in `main_zone.feed`: this is called with a
    literal from three places on the humidity view, so a miss means the name
    in this file has drifted from `feeds.FEEDS` -- a bug, not a
    misconfiguration, and one a 500 on one endpoint reports better than a
    quietly empty trace.
    """
    return next(feed for feed in feeds.FEEDS if feed.name == name)


def _latest_of(values):
    """The newest non-null entry of a grid-aligned series, or None."""
    return next((value for value in reversed(values) if value is not None), None)


def _moisture_rows(conn, since, bucket_seconds):
    """Every moisture feed's `(epoch, temp_c, humid)` rows for the range.

    One read per moisture feed, each from one carry window before `since`, for
    the reason `/api/series` reads its overlays that way: the observation
    current at the left edge was published before it, so reading from `since`
    leaves the first stamps with nothing at or before them and draws a healthy
    feed with a blank first bucket.
    """
    return {
        feed.name: main_zone.humidity_rows(
            conn,
            feed,
            since
            - timedelta(seconds=_moisture_carry_max_age_seconds(feed, bucket_seconds)),
        )
        for feed in feeds.MOISTURE_FEEDS
    }


def _dew_point_series(rows, grid, bucket_seconds, unit):
    """One dew point trace per moisture feed, on the shared grid, in display units.

    Keyed and ordered by `feeds.MOISTURE_FEEDS`, which is what makes the dew
    point card a card about *every* place that records a temperature and a
    humidity rather than about the five somebody remembered.
    """
    return {
        feed.name: _dew_point_on_grid(rows[feed.name], grid, feed, bucket_seconds, unit)
        for feed in feeds.MOISTURE_FEEDS
    }


def _humid_on_grid(rows, grid, feed, bucket_seconds):
    """One feed's relative humidity on the shared grid.

    No conversion and none possible: a relative humidity is a percent on
    every surface this project has.
    """
    return _on_grid(
        [(epoch, humid) for epoch, _temp, humid in rows],
        grid,
        _moisture_carry_max_age_seconds(feed, bucket_seconds),
        bucket_seconds,
    )


def _main_zone_payload(rows, outdoor_rows, span_rows, grid, bucket_seconds, zone, unit):
    """The main zone card: three humidity traces, a target line, and shading.

    The three traces are the three sensors in the great room -- see
    `awair.main_zone`, which owns the reason they disagree. Which one is the
    zone's own is `AWAIR_MAIN_ZONE_FEED`; the other two are named here
    because their identity is the point of the comparison rather than a
    setting.

    A reader who points `AWAIR_MAIN_ZONE_FEED` at the humidifier or the
    dining head gets that sensor drawn twice, once as the zone and once as
    itself. Deliberately not special-cased: the card's legend names all
    three, so the duplicate is visible, and suppressing one would make the
    card's shape depend on a setting.
    """
    humidifier_feed = _feed_named("humidifier")
    return {
        "name": zone.name,
        "label": zone.label,
        # The zone sensor's own place colour, so the card's zone line is the
        # same colour that sensor is everywhere else on the page -- and so it
        # follows `AWAIR_MAIN_ZONE_FEED` rather than being a colour the JS
        # pins to whichever feed was the default when it was written.
        "color_var": PLACE_SERIES[zone.name][1],
        "humid": _humid_on_grid(rows[zone.name], grid, zone, bucket_seconds),
        "humidifier_humid": _humid_on_grid(
            rows["humidifier"], grid, humidifier_feed, bucket_seconds
        ),
        "dining_humid": _humid_on_grid(
            rows["minisplit-dining"],
            grid,
            _feed_named("minisplit-dining"),
            bucket_seconds,
        ),
        "target": _target_on_grid(outdoor_rows, grid),
        # Shading, not a series: "the humidifier was off" and "it was out of
        # water" are states with a duration, and drawing them as a line at
        # some height on a humidity axis would be a number nobody can read.
        "spans": main_zone.spans(
            span_rows,
            _moisture_carry_max_age_seconds(humidifier_feed, bucket_seconds),
        ),
        "below_target_days": main_zone.BELOW_TARGET_DAYS,
        # The three numbers #161 put in the environment, published so the card
        # can label its own target line with what is configured rather than
        # the defaults.
        **_humidity_rule(unit),
    }


def _humidity_rule(unit):
    """The target rule as configured: both targets and where it switches.

    Published in the humidity payload so the card states the numbers in the
    environment rather than the defaults. The threshold is in the display
    unit; the targets are percent. (The page's own prose explanation, which
    also read this, moved to docs/reading-the-dashboard.md.)
    """
    return {
        "target_warm": main_zone.target(),
        "target_cold": main_zone.cold_target(),
        "cold_outdoor_temp": _in_unit(main_zone.cold_outdoor_temp(), unit),
    }


def _bootstrap_schema(db_path, logger) -> None:
    """Run the schema bootstrap once, at app construction rather than per request.

    `connect_readonly` cannot create the database, so something has to, and a
    fresh install may bring the web unit up before either poller has ever run.
    The parent directory is created for the same reason the pollers create it
    (`poller.main`, `outdoor.main`) -- on a new box `~/data/awairelement/` does
    not exist yet.

    Gunicorn runs two workers, so this happens twice at startup. That is the
    same duplicate-column race `db._add_column` already tolerates against the
    pollers, and twice at startup is not once per request (#73).

    **A failure here is logged and swallowed, deliberately.** Raising would
    abort the gunicorn worker, and `awairelement-web.service` is
    `Restart=always`, so an unopenable path -- an unmounted volume, a
    permissions change -- would become a crash loop. Before #73 that same path
    left `/` rendering and 500ed only the `/api/*` routes, and this keeps it
    that way. Nothing is concealed: each request still fails loudly on its own
    `connect_readonly`.
    """
    try:
        parent = os.path.dirname(db_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        db.connect(db_path).close()
    except (OSError, sqlite3.Error) as exc:
        logger.warning("schema bootstrap failed for %s: %s", db_path, exc)


def create_app(db_path=None):
    app = Flask(
        __name__,
        template_folder=os.path.join(os.path.dirname(__file__), "..", "templates"),
        static_folder=os.path.join(os.path.dirname(__file__), "..", "static"),
    )
    app.config["AWAIR_DB"] = db_path or os.environ.get(
        "AWAIR_DB", os.path.expanduser("~/data/awairelement/awair.db")
    )
    app.config["TEMPERATURE_UNIT"] = units.get_temperature_unit()

    _bootstrap_schema(app.config["AWAIR_DB"], app.logger)
    # One log line and a `Server-Timing` header per request (#141). Installed
    # here rather than in the unit's gunicorn flags because an access log
    # cannot say which endpoint served a path, and because the canonical unit
    # file lives in the homelab repo -- a measurement that needs a second
    # repo's deploy to turn on is a measurement that does not happen.
    timing.install(app)

    def connect():
        """Read-only, per request. Every view below is query-only."""
        return db.connect_readonly(app.config["AWAIR_DB"])

    def temp_unit():
        return app.config["TEMPERATURE_UNIT"]

    @app.get("/")
    def dashboard():
        return render_template(
            "dashboard.html",
            metrics=METRIC_NAMES,
            ceilings=CEILINGS,
            temp_unit_symbol=units.symbol(temp_unit()),
            range_labels=RANGE_LABELS,
            default_range=DEFAULT_RANGE,
            overlays=METRIC_OVERLAYS,
            watch_metric=WATCH_METRIC,
            # The dew point card's series, one per feed (#161). Rendered into
            # the markup and read back by `dashboard.js`, so the list of
            # places lives in exactly one place -- here, derived from
            # `feeds.FEEDS`.
            dewpoint_places=DEWPOINT_PLACES,
        )

    @app.get("/health")
    def health():
        """Is every feed still recording? 200 if so, 503 if not (#158).

        The deploy check for this app was `GET /`, which proves the web process
        is up and the database opens and nothing whatever about the four
        pollers that fill it. This answers the question that one could not.

        **Unauthenticated, like every route here, and it publishes nothing the
        dashboard does not.** Four feed names, four timestamps already drawn as
        points on the page, and the cadences the README documents. No URL, no
        device identifier, no `minisplit_readings.raw` -- ADR-019's rule, and
        the reason `_BEDROOM_SERIES_COLUMNS` excludes that column too.

        **Database only.** No device, no bridge, no Open-Meteo. A check that
        reached for the network could not tell "the feed stopped recording"
        from "the check could not ask", and would fail during the outage it
        exists to describe.

        **The body is the same either way**, so a consumer that follows
        redirects, swallows the status, or is a human with `curl` gets the same
        answer; the code is for the deploy, the body is for whoever reads the
        failure. An unopenable database is deliberately NOT special-cased to a
        503 here -- it raises, and 500s, exactly as every sibling route does
        (`test_unopenable_database_does_not_abort_app_startup`). Both codes
        fail a check, and a second meaning for 503 would cost the one this
        endpoint is for: 503 means "the feeds are not recording".
        """
        conn = connect()
        try:
            payload = feeds.report(conn, datetime.now(UTC))
        finally:
            conn.close()
        return jsonify(payload), 503 if payload["stale"] else 200

    @app.get("/api/series")
    def series():
        since, bucket_seconds = _range_params()
        conn = connect()
        try:
            rows = db.readings_since(conn, METRIC_NAMES, since)
            # One carry window BEFORE `since`, not `since` (#109 review). The
            # observation that was current at the left edge was published
            # before it, so reading from `since` leaves the first grid stamps
            # with nothing at-or-before them and draws up to one publish
            # interval of blank on a perfectly healthy poller -- which the
            # docs/reading-the-dashboard.md promises means an outage. `carry_forward` clips to the
            # grid, so the extra rows cost one bucket's worth of scan.
            outdoor_rows = db.outdoor_readings_since(
                conn,
                ("temp",),
                since - timedelta(seconds=_outdoor_carry_max_age_seconds()),
            )
            # One carry window before `since` as well, and for the identical
            # reason -- the report that was current at the left edge closed
            # before it.
            # Dining's head only: `minisplit_temp` / `minisplit_watts` predate
            # the bedroom rows and keep meaning the dining head.
            minisplit_rows = db.minisplit_readings_since(
                conn,
                minisplit.DINING,
                _MINISPLIT_SERIES_COLUMNS,
                since - timedelta(seconds=_minisplit_carry_max_age_seconds()),
            )
            # The bedroom head, for its line on the temp card and its line on
            # the humidity card (#156). Its own read rather than a widened
            # dining one: `minisplit_readings_since` filters by head, and the
            # two heads want different columns.
            bedroom_rows = db.minisplit_readings_since(
                conn,
                minisplit.BEDROOM,
                _BEDROOM_OVERLAY_COLUMNS,
                since - timedelta(seconds=_bedroom_overlay_lookback()),
            )
            # And again for the basement sensor, whose window is in buckets.
            basement_rows = db.basement_readings_since(
                conn,
                since
                - timedelta(seconds=_basement_carry_max_age_seconds(bucket_seconds)),
                _BASEMENT_SERIES_COLUMNS,
            )
            # Its own windows, not this request's range -- see
            # `_basement_watch`. Inside the `try` so it shares the one
            # connection the endpoint opens.
            watch = _basement_watch(conn, datetime.now(UTC).timestamp())
        finally:
            conn.close()
        unit = temp_unit()
        metrics = {}
        for i, name in enumerate(METRIC_NAMES, start=1):
            points = [(row[0], row[i]) for row in rows if row[i] is not None]
            series_data = bucket(points, bucket_seconds)
            if name == "temp" and unit != "C":
                for key in ("avg", "min", "max"):
                    series_data[key] = [
                        units.from_celsius(v, unit) for v in series_data[key]
                    ]
            metrics[name] = series_data
        temp_grid = metrics["temp"]["t"]
        humid_grid = metrics["humid"]["t"]
        minisplit_temp, minisplit_watts = _minisplit_on_grid(
            minisplit_rows, temp_grid, unit
        )
        bedroom_temp, bedroom_humid = _bedroom_overlays(
            bedroom_rows, temp_grid, humid_grid, unit
        )
        return jsonify(
            {
                "bucket_seconds": bucket_seconds,
                "metrics": metrics,
                # The highest single reading per metric over this range (#116),
                # for the card header. Taken from the series AFTER the unit
                # conversion above rather than from the stored readings, so
                # there is exactly one conversion path and the header cannot
                # print a Celsius peak beside a Fahrenheit line. See
                # `series.peak` for why it reads `max` and not `avg`.
                "peaks": {name: peak(data) for name, data in metrics.items()},
                # #109. A flat list, not a `{t, avg, min, max}` block, because
                # its x values ARE `metrics["temp"]["t"]` -- shipping a second
                # `t` beside it would be the same value published twice with
                # nothing holding the copies in step, and the browser would
                # have to reconcile them before it could draw one chart.
                #
                # Every flat list below is on one of the two grids and which
                # one is not negotiable: a `*_temp` rides `metrics["temp"]["t"]`
                # and a `*_humid` rides `metrics["humid"]["t"]`. The two are
                # bucketed from the same readings and are usually identical,
                # which is exactly why the pairing is written down rather than
                # left to look obvious -- they diverge the moment one column is
                # null where the other is not.
                "outdoor_temp": _outdoor_temp_on_grid(outdoor_rows, temp_grid, unit),
                # #139, and flat lists on the temp grid for the same reason
                # `outdoor_temp` is one. The dining head's, and since #156 they
                # are the Great room card's two head lines rather than overlays
                # on the temp card -- the keys and their grid are unchanged,
                # which is why that card needs no endpoint of its own. Two keys
                # rather than a nested block because they are two quantities:
                # `minisplit_temp` is a temperature in `temp_unit_symbol`,
                # while `minisplit_watts` is a draw in watts and is read
                # against that card's right-hand axis.
                # `minisplit_watts_unit` is named here rather than implied
                # because every other unit this app publishes is (see
                # `/api/outdoor-latest`), and an unlabelled number a consumer
                # has to guess at is how a silent multiply gets in.
                "minisplit_temp": minisplit_temp,
                "minisplit_watts": minisplit_watts,
                "minisplit_watts_unit": "W",
                # What that draw cost over the visible range (#168), for the
                # Great room card's footer. A block rather than a bare number
                # because the card states the rate it used and whether that
                # rate is still live -- see `awair.energy`. Dining's, like
                # every other `minisplit_*` key here; the bedroom head's rides
                # `/api/bedroom-series` as `energy`.
                "minisplit_energy": _energy_payload(
                    minisplit_rows, _MINISPLIT_SERIES_COLUMNS, since.timestamp()
                ),
                # The dining head's own humidity, on the HUMIDITY grid (#156).
                # `minisplit_humid` rather than `dining_humid` because every
                # other `minisplit_*` key on this payload is already dining's
                # alone, and a second spelling for one head would read as a
                # third feed.
                "minisplit_humid": _head_humid_on_grid(
                    minisplit_rows, _MINISPLIT_SERIES_COLUMNS, humid_grid
                ),
                # The bedroom head (#156): its temperature is the temp card's
                # fourth line and its humidity the humidity card's fourth.
                # Both masked by the off-head grace rule -- see
                # `_bedroom_overlays`.
                "bedroom_temp": bedroom_temp,
                "bedroom_humid": bedroom_humid,
                # The basement ESPHome sensor, a flat list on the same grid
                # for the same reason as `outdoor_temp`, and on the temp
                # card's axis because it is a temperature in the same unit.
                "basement_temp": _basement_temp_on_grid(
                    basement_rows, temp_grid, bucket_seconds, unit
                ),
                # The same sensor's humidity, from the same rows, on the
                # humidity card's own grid (#156).
                "basement_humid": _basement_humid_on_grid(
                    basement_rows, humid_grid, bucket_seconds
                ),
                # parsons-pulse #205. A verdict rather than a series, and
                # the only block here whose window does not follow the
                # range buttons.
                "basement_watch": _watch_payload(watch, unit),
                "temp_unit_symbol": units.symbol(unit),
            }
        )

    @app.get("/api/bedroom-series")
    def bedroom_series():
        """The bedroom head for the Bedroom card: temperature, setpoint, target, draw.

        Temperatures in the display unit, the draw in `watts_unit`, and since
        #168 `energy`: what that draw cost over the range. Never the raw status
        -- see `_BEDROOM_SERIES_COLUMNS`. An unconfigured bedroom zone stores
        no rows, which is a 200 with empty traces and a cost block counting no
        windows.
        """
        since, _ = _range_params()
        conn = connect()
        try:
            rows = db.minisplit_readings_since(
                conn,
                minisplit.BEDROOM,
                _BEDROOM_SERIES_COLUMNS,
                since - timedelta(seconds=BEDROOM_TEMP_GRACE_SECONDS),
            )
        finally:
            conn.close()
        unit = temp_unit()
        return jsonify(
            {
                **_bedroom_series(
                    rows, since.timestamp(), datetime.now(UTC).timestamp(), unit
                ),
                "temp_unit_symbol": units.symbol(unit),
                "watts_unit": "W",
                # #168. The same block `/api/series` ships as
                # `minisplit_energy`, under the name the shared room-card
                # factory reads -- `greatRoomPayload` renames dining's to
                # match, the way it already renames that card's other traces.
                "energy": _energy_payload(
                    rows, _BEDROOM_SERIES_COLUMNS, since.timestamp()
                ),
            }
        )

    @app.get("/api/power")
    def power_series():
        """Combined mini split draw vs gross solar production (Option A, #179).

        One shared linear ruler for every electrical series on the page:
        - `range=today`: 5-minute diverging power curves (`+W` solar above zero,
          `−W` dining + bedroom stacked below zero).
        - `range=7d` / `range=30d`: diverging daily energy bars (`+kWh` solar
          above zero, `−kWh` dining + bedroom stacked below zero, plus net
          balance and partial-coverage indicators).

        Missing solar or mini split readings are `null`, never `0`. When no
        solar rows exist yet, the card still renders combined mini split draw
        and honest all-in Rate R cost.
        """
        range_name, spec = _range_name_and_spec()
        now, tz = _power_now_and_tz()
        since = _power_since(spec, now, tz)
        ms_lookback = since - timedelta(seconds=_minisplit_carry_max_age_seconds())
        solar_lookback = since - timedelta(seconds=_solar_carry_max_age_seconds())
        conn = connect()
        try:
            dining_rows = db.minisplit_readings_since(
                conn, minisplit.DINING, _POWER_MINISPLIT_COLUMNS, ms_lookback
            )
            bedroom_rows = db.minisplit_readings_since(
                conn, minisplit.BEDROOM, _POWER_MINISPLIT_COLUMNS, ms_lookback
            )
            solar_rows = db.solar_readings_since(conn, solar_lookback)
        finally:
            conn.close()
        if range_name == "today":
            body = _power_today_payload(
                dining_rows, bedroom_rows, solar_rows, since, now
            )
        else:
            body = _power_daily_payload(
                dining_rows, bedroom_rows, solar_rows, since, now, tz
            )
        return jsonify(body)

    @app.get("/api/humidity")
    def humidity():
        """The humidity view: a dew point per place, and the main zone vs target.

        Two cards, one endpoint, one x grid (`_grid`). They are one request
        because they are one question asked two ways -- "is there enough water
        in the air in the room we heat" -- and because the dew points the main
        zone card prints beside its three humidity traces are the same numbers
        the dew point card draws. Served separately they would read the same
        rows twice and could print a dew point from one request beside a
        humidity from another.

        Its own endpoint rather than more keys on `/api/series`, which is
        already the heaviest query on the page: `dashboard.js` fetches the
        five in parallel, so this one's cost (see `_hours_below_target`) is
        paid alongside that one rather than after it.

        Temperatures -- the dew points and the cold-weather threshold -- are
        in `TEMPERATURE_UNIT`, like every other temperature a browser gets
        here. Humidities and the target are percent, which has no unit to
        pick.
        """
        since, bucket_seconds = _range_params()
        now = datetime.now(UTC)
        zone = main_zone.feed()
        grid = _grid(since.timestamp(), now.timestamp(), bucket_seconds)
        unit = temp_unit()
        conn = connect()
        try:
            rows = _moisture_rows(conn, since, bucket_seconds)
            outdoor_rows = db.outdoor_readings_since(
                conn,
                ("temp",),
                since - timedelta(seconds=_outdoor_carry_max_age_seconds()),
            )
            span_rows = db.feed_readings_since(
                conn, "humidifier_readings", None, _HUMIDIFIER_SPAN_COLUMNS, since
            )
            hours_below = _hours_below_target(conn, zone, now)
        finally:
            conn.close()
        dew_points = _dew_point_series(rows, grid, bucket_seconds, unit)
        return jsonify(
            {
                "bucket_seconds": bucket_seconds,
                # One x array for both cards and every series on them, for the
                # reason `/api/series` ships its overlays as flat lists: the x
                # values ARE this, and a copy per series would be the same
                # numbers published seven times with nothing holding them in
                # step.
                "t": grid,
                "dew_points": dew_points,
                # The newest value of each, so the main zone card can print
                # three of them side by side without the browser deciding what
                # "newest" means. Read off the drawn series, so a number in
                # that header cannot disagree with a line on this card.
                "dew_point_latest": {
                    name: _latest_of(values) for name, values in dew_points.items()
                },
                "main_zone": _main_zone_payload(
                    rows, outdoor_rows, span_rows, grid, bucket_seconds, zone, unit
                )
                | {"hours_below_target": hours_below},
                "temp_unit_symbol": units.symbol(unit),
            }
        )

    @app.get("/api/events")
    def events():
        since, _ = _range_params()
        conn = connect()
        try:
            rows = db.events_since(conn, since)
        finally:
            conn.close()
        unit = temp_unit()
        if unit != "C":
            for event in rows:
                if event.get("metric") == "temp":
                    for field in _TEMP_EVENT_FIELDS:
                        if field in event:
                            event[field] = units.from_celsius(event[field], unit)
        return jsonify({"events": rows, "temp_unit_symbol": units.symbol(unit)})

    @app.get("/api/latest")
    def latest():
        """Latest indoor reading + open events, for the house hub (#70).

        **Always Celsius, whatever `TEMPERATURE_UNIT` says.** Every sibling
        endpoint converts here because it feeds a browser a human reads; this
        one feeds a machine that formats for itself. Inheriting the setting
        would hand that machine a silent 30-degree error the day the config
        flips, with nothing in the payload to reveal it — so the unit is a
        literal below, not a lookup, and it is named in the response.

        **An empty table is a 200 with a null reading, not an error.** The
        consumer distinguishes "awairelement answered, its poller is dead" from
        "awairelement is unreachable", and those are different colours on its
        card. A 5xx here would collapse the first case into the second.
        """
        conn = connect()
        try:
            reading = db.latest_reading(conn, ("ts", "received_at", *LATEST_METRICS))
            open_events = db.get_open_events(conn)
        finally:
            conn.close()

        payload = {
            # Celsius always — see the docstring. Not `temp_unit_symbol`: the
            # siblings publish "°C" for a template to print, and a consumer
            # parsing units wants the identifier, not the glyph.
            "temp_unit": "C",
            "reading": None,
            # Sorted on the *normalised* stamp rather than the parsed
            # datetime: `db.get_open_events` has no ORDER BY, so without a sort
            # the list arrives in the order rows happened to be written — and
            # sorting the datetimes directly would raise on a naive/aware mix
            # and 500 the endpoint, ahead of the branch in `_iso_utc` that
            # exists to survive exactly that row.
            "open_events": sorted(
                (
                    _public_event(event)
                    for metric, event in open_events.items()
                    if metric not in _NON_MEASUREMENT_METRICS
                ),
                key=lambda event: event["opened_at"],
            ),
        }
        if reading is not None:
            payload["reading"] = {
                # Both clocks, deliberately. `received_at` is this machine's,
                # and is the one a consumer runs staleness off; `ts` is the
                # Element's, and is what a human reads as "as of". Sending only
                # `ts` would make age a subtraction across two machines, so a
                # device clock running fast would render a dead poller green
                # forever instead of stale.
                "ts": _iso_utc(reading["ts"]),
                "received_at": _iso_utc(reading["received_at"]),
                **{name: reading[name] for name in LATEST_METRICS},
            }
        return jsonify(payload)

    @app.get("/api/outdoor-latest")
    def outdoor_latest():
        """Latest outdoor reading, for the house hub's weather card (#71).

        The outdoor sibling of `/api/latest`, and it inherits that endpoint's
        two machine-facing rules verbatim: **source units, always, whatever the
        display config says**, and **an empty table is a 200 with a null
        reading, not an error**.

        Five units are named in the payload rather than left implied: the
        five the consumer is known to convert. #71's own motivating card reads
        `62°F, 8 mph, 0.00 in`, so the hub turns Celsius into F, km/h into mph
        and mm into inches -- and this app separately turns hPa into inHg at
        the `/api/outdoor-series` boundary and Celsius into F at every
        browser-facing one. `snowfall_unit` joined them in #79, and it is `cm`
        rather than `mm`: Open-Meteo publishes snow depth and rain in different
        units, so one shared label would be a silent 10x. Every one of those is a silent multiply on a
        number the card exists to display, and an unlabelled payload gives a
        consumer no way to notice it guessed wrong.

        The particulate and gas fields are deliberately unlabelled. They have
        one spelling everywhere (Open-Meteo's µg/m³), `us_aqi` is a
        dimensionless index and `humid` a percent, and nothing on either side
        of this contract converts them -- so naming them would be
        documentation rather than disambiguation. The README carries that.

        `aq_ts` is the field to read carefully. It is the air-quality block's
        own observation time, which is hourly while `ts` is quarter-hourly, so
        it is *expected* to lag `ts` by up to an hour on a perfectly healthy
        row. NULL means this row's AQI has no known observation time -- either
        the air-quality fetch failed for that poll (`poll_once` returns
        "partial" and writes the weather half anyway) or the row predates #71.
        Per #71 the hub treats both as "no current AQI" and renders yellow,
        rather than folding an undateable number into a green.
        """
        conn = connect()
        try:
            reading = db.latest_outdoor_reading(
                conn, ("ts", "received_at", "aq_ts", *OUTDOOR_LATEST_FIELDS)
            )
        finally:
            conn.close()

        payload = {
            # Literals, not lookups — see the docstring. `temp_unit()` exists
            # in this module and must not reach this endpoint.
            "temp_unit": "C",
            "pressure_unit": "hPa",
            "wind_speed_unit": "km/h",
            "precipitation_unit": "mm",
            # cm, not mm, and it is the fifth unit rather than a second use of
            # `precipitation_unit` because Open-Meteo genuinely publishes the
            # two in different units (#79). Folding snow into the mm label
            # would be a silent 10x on the one number whose threshold is "more
            # than 4 inches".
            "snowfall_unit": "cm",
            "reading": None,
        }
        if reading is not None:
            payload["reading"] = {
                # Three clocks, and they answer three different questions.
                # `ts` is Open-Meteo's publish time for the weather block —
                # what a human reads as "as of". `received_at` is this
                # machine's poll time and is the one to measure staleness
                # against, for the same cross-clock reason `/api/latest`
                # publishes it. `aq_ts` dates the AQI specifically and is
                # routinely older than both.
                "ts": _iso_utc(reading["ts"]),
                "received_at": _iso_utc(reading["received_at"]),
                "aq_ts": _iso_utc(reading["aq_ts"]),
                **{name: reading[name] for name in OUTDOOR_LATEST_FIELDS},
            }
        return jsonify(payload)

    @app.get("/api/outdoor-today")
    def outdoor_today():
        """Today's outdoor totals and extremes, for the house hub (#79).

        The machine-facing sibling of `/api/outdoor-latest`, and it exists
        because `/api/outdoor-series?range=today` **cannot** answer "how much
        rain fell today", for two independent reasons. It converts to display
        units (`_MM_PER_INCH`, hPa to inHg, Celsius to F) -- the exact silent
        multiply `/api/outdoor-latest` was built to avoid -- and `series.bucket`
        emits avg/min/max with no sum at all.

        There is a trap here worth naming, because a consumer who falls into it
        finds that it works. At `range=today` the bucket is 900 s and so is the
        source cadence, so each bucket holds exactly one point and `avg`
        *equals* the raw value; summing `avg` therefore produces the right rain
        total today, by coincidence, and would start under-reporting silently
        the moment either number changed.

        Inherits the machine-facing rules: **source units regardless of
        `TEMPERATURE_UNIT`**, units named in the payload, and an empty window
        is a 200 rather than an error.

        `row_count` and `contributing_rows` are both published and they are not
        the same number. `row_count` separates "no rain today" from "the poller
        has been down since 03:00" -- a day total over three rows is not a day
        total, and without it the hub renders a confident zero.
        `contributing_rows` is per source column, because a column can be NULL
        on a row that exists: every row predating the `snowfall` migration is
        exactly that, so for one day after deploy `snowfall_total` is a real
        sum over a strict subset of the day. A field with no values at all is
        `null`, never `0`.
        """
        since = _since_for(OUTDOOR_RANGES["today"])
        conn = connect()
        try:
            aggregate = db.outdoor_day_aggregate(conn, since)
        finally:
            conn.close()
        return jsonify(
            {
                # Literals, not lookups, for the same reason the sibling
                # endpoints use literals -- see `/api/outdoor-latest`.
                "temp_unit": "C",
                "wind_speed_unit": "km/h",
                "precipitation_unit": "mm",
                "snowfall_unit": "cm",
                # The window this is a total over, so a consumer can tell which
                # local day it got and how much of it has happened yet.
                "start": _iso_utc(since),
                "end": _iso_utc(datetime.now(UTC)),
                "row_count": aggregate["row_count"],
                "contributing_rows": aggregate["contributing_rows"],
                **aggregate["values"],
            }
        )

    @app.get("/api/weather-alerts")
    def weather_alert_feed():
        """NWS active alerts for the parcel, for the house hub (#79).

        Tornado and hurricane warnings are two of the three conditions the
        hub's card goes red for and neither has an Open-Meteo equivalent, so
        the outdoor poller fetches them from api.weather.gov on its existing
        timer (`awair.weather_alerts`).

        **`alerts` is `null` until a poll has succeeded, and that is the
        contract.** An empty list means "we asked NWS and it said none"; `null`
        means "we have never had an answer". Collapsing the two into `[]` is
        the one failure that turns a missing number into a false all-clear
        about a tornado, so it is the shape rather than a caveat in the docs.
        Both clocks ship beside it: `last_attempt_at` says the poller is alive
        and trying, `last_success_at` is what an all-clear has to be measured
        against, and the two diverging is precisely a sustained NWS outage.

        The endpoint is `/api/weather-alerts` rather than `/api/alerts` as #79
        drafted it. `awair.alerts` is this app's ntfy notifier and
        `alert_events` is its own spike bookkeeping, both a year older than
        this; `/api/alerts` beside `/api/latest`'s `open_events` would read as
        those. One extra word, and the two senses stop colliding.
        """
        conn = connect()
        try:
            feed = weather_alerts.active_alerts(conn, datetime.now(UTC))
        finally:
            conn.close()
        return jsonify(
            {
                "last_attempt_at": _iso_utc(feed["last_attempt_at"]),
                "last_success_at": _iso_utc(feed["last_success_at"]),
                "alerts": _public_alerts(feed["alerts"]),
            }
        )

    @app.get("/api/outdoor-series")
    def outdoor_series():
        since, bucket_seconds = _outdoor_range_params()
        conn = connect()
        try:
            rows = db.outdoor_readings_since(
                conn, ("temp", "precipitation", "pressure"), since
            )
        finally:
            conn.close()
        unit = temp_unit()
        temp_points = [(row[0], row[1]) for row in rows if row[1] is not None]
        precip_points = [(row[0], row[2]) for row in rows if row[2] is not None]
        pressure_points = [(row[0], row[3]) for row in rows if row[3] is not None]
        temp_series = bucket(temp_points, bucket_seconds)
        precip_series = bucket(precip_points, bucket_seconds)
        pressure_series = bucket(pressure_points, bucket_seconds)
        if unit != "C":
            for key in ("avg", "min", "max"):
                temp_series[key] = [
                    units.from_celsius(v, unit) if v is not None else None
                    for v in temp_series[key]
                ]
        for key in ("avg", "min", "max"):
            precip_series[key] = [
                round(v / _MM_PER_INCH, 3) if v is not None else None
                for v in precip_series[key]
            ]
        for key in ("avg", "min", "max"):
            pressure_series[key] = [
                round(v / _HPA_PER_INHG, 2) if v is not None else None
                for v in pressure_series[key]
            ]
        return jsonify(
            {
                "bucket_seconds": bucket_seconds,
                "metrics": {
                    "temp": temp_series,
                    "precipitation": precip_series,
                    "pressure": pressure_series,
                },
                # No `peaks` here, unlike `/api/series` (#116): the one card
                # this endpoint draws is the composite storm card, whose header
                # has no room for a third number. Shipping a block nothing
                # renders would be a second, untested conversion path.
                "temp_unit_symbol": units.symbol(unit),
                "daily_events": solar.daily_events(since, datetime.now(UTC)),
            }
        )

    return app
