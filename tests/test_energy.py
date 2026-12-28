"""The rate, and the arithmetic between report windows and dollars (#168).

What these hold:

- The rate is the one Tom is billed, and the dashboard's cost is that rate
  times the energy it published -- not a second, differently-rounded number.
- One report window re-reported by several bridge cycles is billed **once**.
  That is the defect this module exists to not have: `db.MINISPLIT_COLUMNS`
  records that consecutive cycles repeat a window's `deltaEnergy`, so a naive
  `SUM(delta_wh)` bills the same joules as many times as the bridge mentioned
  them. `test_the_dedup_is_doing_something_a_plain_sum_would_not` is the
  reachability control for that claim -- without it, a version of `metered`
  that simply added everything up passes every other test in this file.
- "No windows" and "windows that metered nothing" are different answers, and
  the count is what tells them apart.
- The published block carries the rate it costed at, so the card can name it.
  #170 retired the expiry date that used to ride beside it; the rate being
  pinned here is what a wrong one now trips over.
"""

import pytest

from awair import energy


def _windows(*pairs):
    """`(key, delta_wh)` pairs, keys spelled the way the endpoints spell them."""
    return [((start, close), wh) for start, close, wh in pairs]


def test_the_rate_is_the_one_tom_is_billed():
    """#179: Dec 2, 2026 Eversource NH Rate R + ENH Power all-in marginal rate."""
    assert energy.SUPPLY_USD_PER_KWH == 0.1086
    assert energy.DELIVERY_USD_PER_KWH == pytest.approx(0.1175)
    assert energy.RATE_USD_PER_KWH == 0.2261


def test_the_cost_is_the_published_energy_at_the_published_rate():
    """The card prints three numbers and two of them have to explain the third."""
    block = energy.payload(_windows(("a", "b", 10_000.0)))
    assert block["kwh"] == 10.0
    assert block["windows"] == 1
    assert block["cost_usd"] == pytest.approx(2.26)
    assert block["kwh"] * block["rate_usd_per_kwh"] == pytest.approx(
        block["cost_usd"], abs=0.005
    )
    assert block["supply_usd_per_kwh"] == energy.SUPPLY_USD_PER_KWH
    assert block["delivery_usd_per_kwh"] == energy.DELIVERY_USD_PER_KWH


def test_solar_wh_integrates_valid_quarter_hour_samples_and_ignores_null_or_negative():
    samples = [
        (0.0, 2000.0),  # 500 Wh
        (900.0, None),  # missing -> ignored
        (1800.0, -50.0),  # garbage -> ignored
        (2700.0, 0.0),  # night -> valid zero
        (3600.0, 1000.0),  # 250 Wh
    ]
    wh, count = energy.solar_wh(samples, 900)
    assert wh == pytest.approx(750.0)
    assert count == 3


def test_solar_credit_range_brackets_winter_net_import_and_self_consumption():
    low, high = energy.solar_credit_range_usd(10_000.0)
    assert low == pytest.approx(2.21)
    assert high == pytest.approx(2.26)
    assert low < high


def test_one_window_reported_four_times_is_billed_once():
    """A hold, not new energy -- the same window's bounds are what say so."""
    repeated = _windows(*[("09:00", "09:10", 7.0)] * 4)
    assert energy.metered(repeated) == (7.0, 1)


def test_the_dedup_is_doing_something_a_plain_sum_would_not():
    """The control: this fixture has to be one a naive total gets wrong.

    Without this, `metered` could be `sum(wh for _, wh in windows)` and every
    other test above still passes -- they would all be fed distinct windows.
    """
    repeated = _windows(*[("09:00", "09:10", 7.0)] * 4)
    naive = sum(wh for _, wh in repeated)
    assert naive == 28.0, "the fixture no longer repeats a window"
    assert energy.metered(repeated)[0] != naive


def test_distinct_windows_all_count():
    assert energy.metered(
        _windows(("09:00", "09:10", 7.0), ("09:10", "09:20", 9.0))
    ) == (16.0, 2)


def test_no_windows_at_all_reads_as_no_windows_rather_than_as_free():
    block = energy.payload([])
    assert block["windows"] == 0
    assert block["kwh"] == 0.0
    assert block["cost_usd"] == 0.0


def test_a_window_that_metered_nothing_is_a_real_zero():
    """A head that ran and drew nothing is not the same as a head not reporting."""
    block = energy.payload(_windows(("09:00", "09:10", 0.0)))
    assert block["windows"] == 1
    assert block["cost_usd"] == 0.0


def test_the_block_publishes_the_rate_it_costed_at_and_no_expiry():
    """#170: the card names the rate; the date that used to ride along is gone.

    Both halves matter. The rate has to be on the block or the footer cannot
    print it and a total at a moved rate reads as a fact. The expiry keys have
    to be *off* it, or `payload` is still computing a date nothing renders --
    which is how the stale-date parenthesis #170 removed would grow back.
    """
    block = energy.payload([])
    assert block["rate_usd_per_kwh"] == energy.RATE_USD_PER_KWH
    assert not {"rate_expires", "rate_expired"} & set(block)
    assert not hasattr(energy, "RATE_EXPIRES_ON")


def test_the_published_energy_keeps_a_digit_the_card_does_not_print():
    """At this rate a cent is about 71 Wh, so two decimals of kWh is coarse.

    The card prints `kwh` to two places; publishing it rounded to two would
    make a 15 Wh window read as `0.01 kWh` and `$0.00`, where the third decimal
    keeps the published energy able to explain the published cost.
    """
    block = energy.payload(_windows(("a", "b", 15.0)))
    assert block["kwh"] == 0.015
