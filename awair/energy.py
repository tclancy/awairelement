"""What a mini split head's metered energy costs, at the rate in force (#168).

One rate, one place, and the arithmetic between a pile of report windows and a
dollar figure. Deliberately knows nothing about SQLite, Flask or a chart: it
takes `(window key, watt-hours)` pairs and answers with a block of numbers, so
every rule about *which* windows count lives beside the query that reads them
(`web._countable_windows`) and the money lives here.

**The rate changes and this module is the only place that says what it is.**
Tom's supply rate moves when his supplier's does -- #168 priced it at 10.86
cents, #170 at 14.01 -- so updating it is `RATE_USD_PER_KWH` and nothing else.
The card names the rate it used (`rate_usd_per_kwh` travels on every cost
block) rather than printing a bare total, which is what makes a number quoted
at a rate Tom no longer pays visible on the page instead of silent. That is
also why the rate is a constant rather than an env var: an env var would put
the figure the dashboard quotes somewhere no test and no diff can see it.

#170 removed the companion expiry date this module used to carry. A rate with
a known last day sounds better than it read: the date was a second fact to
keep in step with the first, and when the rate moved on time the card had
nothing to warn about, while a date left behind turned every card footer into a
parenthesis about November. The rate itself, printed, is the honest version.

Why `delta_wh` and not the plotted watts: the draw on the chart is a *mean*
over each report window (`minisplit.metered_watts`), and integrating a mean
back over a window whose length varies by a factor of four is a long way round
to the number the device already reported. The energy is the primitive here;
the watts are the derived thing.
"""

#: Dollars per kilowatt-hour, as billed -- supply only, no delivery charge,
#: taxes or fees. Tom's supply rate on #170; it was 0.1086 on #168.
RATE_USD_PER_KWH = 0.1401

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


def payload(windows):
    """The room cards' cost block: what the energy in `windows` costs.

    Rounded here rather than in the browser so one number is computed once --
    `cost_usd` is taken from the unrounded kilowatt-hours, so the published
    cost is the cost of the published energy rather than of the figure beside
    it. `kwh` carries a third decimal the cards do not print: at this rate a
    cent is 71 Wh, and a block that rounded the energy to the two decimals it
    displays could show a cost the energy beside it does not explain.
    """
    watt_hours, counted = metered(windows)
    return {
        "kwh": round(watt_hours / WH_PER_KWH, 3),
        "cost_usd": round(cost_usd(watt_hours), 2),
        "windows": counted,
        "rate_usd_per_kwh": RATE_USD_PER_KWH,
    }
