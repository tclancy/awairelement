"""What a mini split head's metered energy costs, and what solar offsets (#168, #179).

One rate schedule, one place, and the arithmetic between a pile of report
windows (or quarter-hour solar samples) and dollar figures. Deliberately knows
nothing about SQLite, Flask or a chart: it takes `(window key, watt-hours)`
pairs or `(epoch, watts)` samples and answers with blocks of numbers, so every
rule about *which* windows count lives beside the query that reads them
(`web._countable_windows`) and the money lives here.

**Eversource NH Rate R all-in marginal rate (#179):** #168 and #170 priced
energy at supply only (`$0.1401/kWh`), which understated real marginal grid
cost by ~45% because Eversource NH Residential Rate R adds roughly 11.8 ¢/kWh
in volumetric delivery charges (Distribution, Transmission, System Benefits,
Stranded Cost Recovery, and minor delivery riders; see
`docs/research/177-electrical-usage-and-solar-offset.md`).

The components are published as explicit constants below so updating any line
item off an Eversource bill (rates adjust February 1 and August 1) is a
one-line edit and nothing else. The fixed monthly Customer Charge (~$19.81/mo)
is intentionally excluded: it is unavoidable regardless of mini split runtime
or solar output and is not a marginal per-kWh cost.

Every cost block names the rate it used (`rate_usd_per_kwh`) alongside its
supply/delivery split rather than printing a bare total, so a moved rate is
visible on the page instead of silent. Constants rather than env vars for the
same reason: an env var puts the figure the dashboard quotes somewhere no test
and no diff can see it.

Why `delta_wh` and not the plotted watts: the draw on the chart is a *mean*
over each report window (`minisplit.metered_watts`), and integrating a mean
back over a window whose length varies by a factor of four is a long way round
to the number the device already reported. The energy is the primitive here;
the watts are the derived thing.
"""

#: Eversource NH Residential Rate R volumetric components (dollars per kWh,
#: from Tom's December 2, 2026 Eversource bill, statement 10/30/26–12/02/26,
#: ENH Power competitive supplier). Update from the latest bill when rates
#: change in Feb / Aug. Fixed Customer Charge ($19.81/mo) is excluded because
#: it is unavoidable regardless of mini split runtime or solar output.
SUPPLY_USD_PER_KWH = 0.1086
DISTRIBUTION_USD_PER_KWH = 0.06727
TRANSMISSION_USD_PER_KWH = 0.04265
#: Regulatory Reconciliation Adj (+0.296 ¢) + Pole Plant Adjustment (-0.005 ¢)
#: — net-billed delivery riders alongside Distribution and Transmission.
DELIVERY_RIDERS_USD_PER_KWH = 0.00291
#: System Benefits Charge (+0.618 ¢) + Stranded Cost Recovery Chrg (-0.148 ¢)
#: — billed on gross grid imports under NEM 2.0 (non-bypassable).
NON_BYPASSABLE_USD_PER_KWH = 0.0047

#: Total volumetric delivery charge per kWh (Distribution + Transmission +
#: net-billed delivery riders + Non-Bypassable riders).
DELIVERY_USD_PER_KWH = round(
    DISTRIBUTION_USD_PER_KWH
    + TRANSMISSION_USD_PER_KWH
    + DELIVERY_RIDERS_USD_PER_KWH
    + NON_BYPASSABLE_USD_PER_KWH,
    4,
)

#: All-in marginal grid cost per kWh (Supply + Delivery), excluding the fixed
#: monthly Customer Charge.
RATE_USD_PER_KWH = round(SUPPLY_USD_PER_KWH + DELIVERY_USD_PER_KWH, 4)

#: Value of 1 kWh of solar exported and re-imported within a net-import month
#: under Eversource NH NEM 2.0 (typical Oct–Mar heating season): Supply,
#: Distribution, Transmission, and net-billed riders net 1:1 monthly; only
#: Non-Bypassable Charges are lost on gross imports. Behind-the-meter
#: self-consumption avoids the full `RATE_USD_PER_KWH`, so
#: `[SOLAR_WINTER_EXPORT_USD_PER_KWH, RATE_USD_PER_KWH]` brackets 1 kWh of
#: solar value during a net-import month.
SOLAR_WINTER_EXPORT_USD_PER_KWH = round(
    SUPPLY_USD_PER_KWH
    + DISTRIBUTION_USD_PER_KWH
    + TRANSMISSION_USD_PER_KWH
    + DELIVERY_RIDERS_USD_PER_KWH,
    4,
)

#: Value of 1 kWh of cross-month surplus banked from a net-export month under
#: Eversource NH NEM 2.0 with a competitive supplier (ENH Power): Eversource
#: excludes the Default Energy Service supply credit on net exports (confirmed
#: on the June 3, 2026 bill: $0.00 supply, -$15.46 on -255 kWh = ~$0.0606/kWh),
#: leaving 100% Transmission + 25% Distribution + 0% Supply/Non-Bypassables.
SOLAR_BANKED_CREDIT_USD_PER_KWH = round(
    TRANSMISSION_USD_PER_KWH + 0.25 * DISTRIBUTION_USD_PER_KWH,
    4,
)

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


def cost_usd(watt_hours, rate=None):
    """`watt_hours` at `rate` (default `RATE_USD_PER_KWH`), unrounded."""
    per_kwh = RATE_USD_PER_KWH if rate is None else rate
    return watt_hours / WH_PER_KWH * per_kwh


def solar_wh(samples, interval_seconds):
    """`(watt_hours, sample_count)` from `(epoch, watts)` solar samples.

    Each sample represents average power over `interval_seconds` (900 s for
    SolarEdge quarter-hours), so its energy is `watts * interval_seconds / 3600`.
    Null or negative samples are ignored rather than coerced to zero; the count
    distinguishes "no readings" from "nighttime readings that were 0 W".
    """
    valid = [w for _, w in samples if w is not None and w >= 0]
    hours_per_sample = interval_seconds / 3600.0
    return sum(valid) * hours_per_sample, len(valid)


def solar_credit_range_usd(watt_hours):
    """`(low_usd, high_usd)` value of solar production in a net-import month.

    Low bound: exported and re-imported in the same billing month (loses only
    non-bypassable charges). High bound: behind-the-meter self-consumption
    (avoids full all-in retail Rate R). Both rounded to cents from unrounded
    watt-hours.
    """
    return (
        round(cost_usd(watt_hours, SOLAR_WINTER_EXPORT_USD_PER_KWH), 2),
        round(cost_usd(watt_hours, RATE_USD_PER_KWH), 2),
    )


def payload(windows):
    """The room cards' cost block: what the energy in `windows` costs.

    Rounded here rather than in the browser so one number is computed once --
    `cost_usd` is taken from the unrounded kilowatt-hours, so the published
    cost is the cost of the published energy rather than of the figure beside
    it. `kwh` carries a third decimal the cards do not print: at Rate R a cent
    is ~39 Wh, and rounding kWh to two decimals first could show a cost the
    energy beside it does not explain.
    """
    watt_hours, counted = metered(windows)
    return {
        "kwh": round(watt_hours / WH_PER_KWH, 3),
        "cost_usd": round(cost_usd(watt_hours), 2),
        "windows": counted,
        "rate_usd_per_kwh": RATE_USD_PER_KWH,
        "supply_usd_per_kwh": SUPPLY_USD_PER_KWH,
        "delivery_usd_per_kwh": DELIVERY_USD_PER_KWH,
    }
