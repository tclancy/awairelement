"""What a mini split head's metered energy costs, at the rate in force (#168).

One rate, one place, and the arithmetic between a pile of report windows and a
dollar figure. Deliberately knows nothing about SQLite, Flask or a chart: it
takes `(window key, watt-hours)` pairs and answers with a block of numbers, so
every rule about *which* windows count lives beside the query that reads them
(`web._countable_windows`) and the money lives here.

**The rate expires and this module is the only thing that knows it.** Tom's
supply rate on #168 was good through the end of November 2026, so a dashboard
that quotes it in January is quoting a number nobody is being billed. There is
no way for this code to learn the new rate, so the next best thing is to say
so: `payload` publishes `rate_expired`, the room cards print it, and the fix is
to edit the two constants below. That is also why the rate is a constant rather
than an env var -- an env var would make the number settable without making a
stale one visible, and a stale one is the failure that actually happens.

Why `delta_wh` and not the plotted watts: the draw on the chart is a *mean*
over each report window (`minisplit.metered_watts`), and integrating a mean
back over a window whose length varies by a factor of four is a long way round
to the number the device already reported. The energy is the primitive here;
the watts are the derived thing.
"""

from datetime import date

#: Dollars per kilowatt-hour, as billed. Tom's supply rate on #168.
RATE_USD_PER_KWH = 0.1086

#: The last day `RATE_USD_PER_KWH` is known to be the rate. Past it the cost
#: on the dashboard is an estimate at a dead rate and says so.
RATE_EXPIRES_ON = date(2026, 11, 30)

WH_PER_KWH = 1000.0


def metered(windows):
    """`(watt_hours, window_count)` over DISTINCT report windows.

    `windows` is an iterable of `(key, delta_wh)` where `key` identifies the
    device's own report window. The de-duplication is the point and is not
    defensive: consecutive bridge cycles re-report one window, repeating its
    `deltaEnergy` -- `db.MINISPLIT_COLUMNS` says so, and on the chart that
    repeat is a hold rather than new energy. Summed naively, a head reporting
    the same 7 Wh window four times bills for 28 Wh it never used.

    A dict rather than a set of keys plus a running total because the two
    answers come from one pass and are read together: the count is what tells
    "no windows in this range" (nothing to total) apart from "windows that
    metered nothing" (a real zero).
    """
    per_window = dict(windows)
    return sum(per_window.values()), len(per_window)


def cost_usd(watt_hours):
    """`watt_hours` at `RATE_USD_PER_KWH`, unrounded."""
    return watt_hours / WH_PER_KWH * RATE_USD_PER_KWH


def payload(windows, today):
    """The room cards' cost block: what the energy in `windows` costs.

    Rounded here rather than in the browser so one number is computed once --
    `cost_usd` is taken from the unrounded kilowatt-hours, so the published
    cost is the cost of the published energy rather than of the figure beside
    it. `kwh` carries a third decimal the cards do not print: at this rate a
    cent is 92 Wh, and a block that rounded the energy to the two decimals it
    displays could show a cost the energy beside it does not explain.

    `today` is passed in rather than read from the clock, because a test that
    cannot move the date can only assert the branch it happens to be run on --
    and `rate_expired` is False on every day this was written and True on
    every day it matters.
    """
    watt_hours, counted = metered(windows)
    return {
        "kwh": round(watt_hours / WH_PER_KWH, 3),
        "cost_usd": round(cost_usd(watt_hours), 2),
        "windows": counted,
        "rate_usd_per_kwh": RATE_USD_PER_KWH,
        "rate_expires": RATE_EXPIRES_ON.isoformat(),
        "rate_expired": today > RATE_EXPIRES_ON,
    }
