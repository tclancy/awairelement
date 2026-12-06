"""The room cards' rough cost footer, end to end (#168).

The money itself is `tests/test_energy.py`. What lands here is everything
between a stored row and the line under a chart:

- **Which** windows a card bills: the ones in the range on screen, and the ones
  whose draw that card actually drew. Both endpoints read rows from *before*
  the range so the chart's left edge has something to hold, and billing those
  to the range would quietly add a window to every total on the page.
- Each head is billed its own energy and nobody else's.
- The two surfaces no Python runtime touches: the footer exists in the markup
  under the chart, `dashboard.js` fills it, and every key it reads off the
  payload is one both endpoints ship. Rename either side and the card renders
  an empty line where a number was -- nothing red, nothing in a log.
"""

import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from awair import db, energy, web
from tests._helpers import strip_js_comments

REPO = Path(__file__).resolve().parent.parent
DASHBOARD_JS = strip_js_comments((REPO / "static" / "dashboard.js").read_text())
DASHBOARD_HTML = (REPO / "templates" / "dashboard.html").read_text()

# A window length `minisplit.metered_watts` can measure, so every row seeded
# here has a drawable draw and is therefore billable. The exceptions are built
# by overriding, which is what makes them exceptions.
_WINDOW_SECONDS = 600
_DELTA_WH = 50.0


def _row(cycle_at, *, head, delta_wh=_DELTA_WH, window_start=-1, window_close=-1):
    """One bridge cycle's row. `window_*` default to a datable 600 s window."""
    opened = (cycle_at - timedelta(seconds=_WINDOW_SECONDS)).isoformat()
    return {
        "head": head,
        "ts": cycle_at.isoformat(),
        "received_at": cycle_at.isoformat(),
        "window_start": opened if window_start == -1 else window_start,
        "window_close": cycle_at.isoformat() if window_close == -1 else window_close,
        "delta_wh": delta_wh,
        "watts_spot": 30.0,
        "temp": 19.0,
        "mode": "heat",
        "switch": "on",
        "setpoint": 20.0,
        "target": 20.0,
        "target_source": "schedule",
        "decision_reason": "step",
        "temperature_at": None,
        "raw": None,
        "humid": 44.0,
    }


@pytest.fixture
def seed(tmp_path):
    db_path = tmp_path / "cost.db"

    def _seed(*rows):
        conn = db.connect(db_path)
        for row in rows:
            db.insert_minisplit_reading(conn, row)
        conn.close()
        return db_path

    db.connect(db_path).close()
    return _seed


@pytest.fixture
def client(tmp_path):
    app = web.create_app(db_path=str(tmp_path / "cost.db"))
    app.testing = True
    return app.test_client()


def _bedroom_cost(client, range_name="7d"):
    response = client.get(f"/api/bedroom-series?range={range_name}")
    assert response.status_code == 200
    return response.get_json()["energy"]


def _great_room_cost(client, range_name="7d"):
    response = client.get(f"/api/series?range={range_name}")
    assert response.status_code == 200
    return response.get_json()["minisplit_energy"]


def _ago(**kwargs):
    return datetime.now(UTC) - timedelta(**kwargs)


def test_the_bedroom_card_is_billed_its_heads_metered_energy(seed, client):
    seed(_row(_ago(hours=1), head="bedroom"), _row(_ago(hours=2), head="bedroom"))
    cost = _bedroom_cost(client)
    assert cost["windows"] == 2
    assert cost["kwh"] == pytest.approx(0.1)
    assert cost["cost_usd"] == pytest.approx(0.01)


def test_the_great_room_card_is_billed_the_dining_heads_metered_energy(seed, client):
    """Off `/api/series`, which is the payload that card is drawn from (#156).

    The dollar figure is one kilowatt-hour at `energy.RATE_USD_PER_KWH`, spelled
    out rather than computed: a literal is what makes a rate change land here
    as a red test, where recomputing it from the constant would pass at any
    rate at all.
    """
    seed(*[_row(_ago(hours=n), head="dining") for n in range(1, 21)])
    cost = _great_room_cost(client)
    assert cost["windows"] == 20
    assert cost["kwh"] == pytest.approx(1.0)
    assert cost["cost_usd"] == pytest.approx(0.14)


@pytest.mark.parametrize(
    ("head", "read"),
    [("bedroom", _bedroom_cost), ("dining", _great_room_cost)],
)
def test_a_window_from_before_the_range_is_not_billed_to_it(seed, client, head, read):
    """Both endpoints read a lookback, and the lookback is not the range.

    The row is seeded inside the window each endpoint reads from -- 30 minutes
    before `since` for the bedroom's off-head grace, one carry window for
    dining's left edge -- so the query *does* return it, and the range filter
    is what keeps it off the total. The control is the second half: the same
    row moved inside the range is billed, so "not billed" here is about where
    it sits rather than about the row being unbillable.
    """
    seed(_row(_ago(days=7, minutes=10), head=head))
    assert read(client)["windows"] == 0


@pytest.mark.parametrize(
    ("head", "read"),
    [("bedroom", _bedroom_cost), ("dining", _great_room_cost)],
)
def test_that_same_row_inside_the_range_is_billed(seed, client, head, read):
    seed(_row(_ago(days=6, hours=23), head=head))
    assert read(client)["windows"] == 1


@pytest.mark.parametrize(
    ("head", "read"),
    [("bedroom", _bedroom_cost), ("dining", _great_room_cost)],
)
def test_a_window_the_bridge_could_not_date_is_not_billed(seed, client, head, read):
    """The chart draws it as no draw at all, so the footer may not cost it.

    A row with energy and no window bounds is every row a box ran before
    parsons-pulse #182, and `_minisplit_on_grid` contributes no draw for it.
    Billing it would put energy under a chart that denies it.
    """
    seed(_row(_ago(hours=1), head=head, window_start=None))
    assert read(client)["windows"] == 0


@pytest.mark.parametrize(
    ("head", "read"),
    [("bedroom", _bedroom_cost), ("dining", _great_room_cost)],
)
def test_one_window_re_reported_by_two_cycles_is_billed_once(seed, client, head, read):
    """Two cycles, two rows, one window -- a hold rather than new energy."""
    closed = _ago(hours=1)
    seed(
        _row(closed, head=head),
        _row(
            closed + timedelta(minutes=3),
            head=head,
            window_start=(closed - timedelta(seconds=_WINDOW_SECONDS)).isoformat(),
            window_close=closed.isoformat(),
        ),
    )
    cost = read(client)
    assert cost["windows"] == 1
    assert cost["kwh"] == pytest.approx(_DELTA_WH / 1000)


def test_each_card_is_billed_only_its_own_heads_energy(seed, client):
    seed(
        _row(_ago(hours=1), head="bedroom", delta_wh=100.0),
        _row(_ago(hours=1), head="dining", delta_wh=400.0),
    )
    assert _bedroom_cost(client)["kwh"] == pytest.approx(0.1)
    assert _great_room_cost(client)["kwh"] == pytest.approx(0.4)


def test_an_unconfigured_head_reads_as_no_windows_rather_than_as_free(seed, client):
    """Which is the difference the footer's two sentences turn on."""
    seed()
    assert _bedroom_cost(client)["windows"] == 0
    assert _great_room_cost(client)["windows"] == 0


# ---------------------------------------------------------------------------
# The two surfaces with no Python runtime: the markup and `dashboard.js`.
# ---------------------------------------------------------------------------


def _room_card(html, room):
    """One room card's markup, from the card grid rather than the stylesheet."""
    grid = html[html.index("<main") : html.index("</main>")]
    start = grid.index(f'data-room="{room}"')
    return grid[start : grid.index("</section>", start)]


@pytest.mark.parametrize("room", ["great-room", "bedroom"])
def test_the_cost_line_is_a_footer_under_the_chart(seed, client, room):
    """Under the chart, not over it: it is a caption about what was drawn.

    Asserted by position rather than by presence, because an element that
    exists in the header reads as a number about *now* -- which is what the
    rest of that header is, and what this line is not.
    """
    seed()
    card = _room_card(client.get("/").get_data(as_text=True), room)
    assert 'class="cost"' in card, f"the {room} card has no cost footer"
    assert card.index('class="plot"') < card.index('class="cost"')


def test_the_cost_footer_is_styled_and_visible_in_both_palettes():
    """`.cost` needs its own rule; `.note` is above the chart and is not it."""
    assert re.search(r"\.card \.cost \{[^}]*color:", DASHBOARD_HTML), (
        "no `.card .cost` rule, so the footer inherits the body's 14px ink "
        "and reads as a sentence of content rather than as a caption"
    )
    assert "var(--ink-muted)" in re.search(
        r"\.card \.cost \{([^}]*)\}", DASHBOARD_HTML
    ).group(1), "the footer's colour is not a palette variable, so it is "
    "legible in at most one of light and dark"


def _cost_note():
    body = DASHBOARD_JS[DASHBOARD_JS.index("function costNote") :]
    return body[: body.index("\n  }")]


def test_every_cost_key_the_footer_reads_is_one_both_endpoints_ship(seed, client):
    """One sentence, two payloads: a key on only one of them is a blank card.

    The footer is drawn by the shared room-card factory, so it reads the same
    block whichever endpoint filled it -- and `/api/series` publishes it under
    a different name (`minisplit_energy`, renamed by `greatRoomPayload`), which
    is exactly the kind of asymmetry that goes wrong on one card only.
    """
    read = set(re.findall(r"energy\.(\w+)", _cost_note()))
    assert {"cost_usd", "kwh", "rate_usd_per_kwh", "windows"} <= read, (
        "the footer no longer reads the cost block by name -- if it moved, "
        "this guard has to move with it"
    )
    seed(_row(_ago(hours=1), head="bedroom"), _row(_ago(hours=1), head="dining"))
    for shipped in (_bedroom_cost(client), _great_room_cost(client)):
        assert read <= set(shipped), (
            f"the footer reads {sorted(read - set(shipped))} and the endpoint "
            "does not ship it"
        )


def test_the_footer_tells_no_draw_apart_from_no_cost(seed, client):
    """`windows` is the only thing that can, and the branch has to read it."""
    assert re.search(r"!energy\.windows|energy\.windows === 0", _cost_note()), (
        "the footer does not branch on the window count, so a head that "
        "reported nothing prints $0.00 as though it had run for free"
    )


def test_the_footer_names_its_period_from_the_range_buttons_not_from_the_js():
    """#108's rule: `web.RANGE_LABELS` is the one place a range is named.

    A total with no period is a number with no denominator, and the pressed
    button is several screens up the page on a phone -- so the line says which
    range it covers. Read out of the DOM, so renaming "7 days" moves it.
    """
    label = DASHBOARD_JS[DASHBOARD_JS.index("function rangeLabel") :]
    label = label[: label.index("\n  }")]
    assert 'aria-pressed="true"' in label
    for name in web.RANGE_LABELS.values():
        assert f'"{name}"' not in DASHBOARD_JS, (
            f"the range label {name!r} is written into dashboard.js, which is "
            "a second copy of web.RANGE_LABELS that nothing keeps in step"
        )


def test_the_footer_names_the_rate_and_reads_it_off_the_payload():
    """`awair.energy` is the one place the rate lives, and the card says it.

    Two halves of #170's replacement for the expiry parenthesis it removed.
    The footer has to *print* the rate, because a bare total quoted at a rate
    Tom no longer pays is a wrong number with nothing on the page to catch it.
    And it has to print the one off the payload: a literal in `dashboard.js`
    would be a second copy of `RATE_USD_PER_KWH` that nothing keeps in step,
    which is the failure the old date guard was really about.
    """
    note = _cost_note()
    assert "rate_usd_per_kwh" in note and "/kWh" in note, (
        "the footer no longer names the rate it costed at, so a total at a "
        "moved rate reads as a fact"
    )
    for literal in (str(energy.RATE_USD_PER_KWH), f"{energy.RATE_USD_PER_KWH:.4f}"):
        assert literal not in DASHBOARD_JS, (
            f"the rate {literal} is written into dashboard.js as well as into "
            "awair.energy, so moving it would leave a stale number on the card"
        )


def test_the_footer_grew_no_expiry_parenthesis_back():
    """#170 took it out; the keys that fed it are gone from the payload too.

    Pinned because the removal is the ask, and "the text is gone" is the kind
    of thing a later edit restores from an old docstring without noticing.
    """
    assert "expired" not in _cost_note().lower(), (
        "the footer is back to printing a rate-expired note, which #170 "
        "removed along with the date that drove it"
    )


def test_the_room_card_factory_actually_fills_the_footer():
    """The one line that joins the sentence to the element it is printed in.

    Without this, `costNote` can be perfect, the markup can carry the element,
    every key can line up -- and the card renders a blank line, because nothing
    ever assigns one to the other. The markup guard above cannot see it: an
    empty `<p class="cost">` is exactly what a card with no footer looks like.
    """
    body = DASHBOARD_JS[DASHBOARD_JS.index("function makeRoomPlot") :]
    body = body[: body.index("async function load")]
    assert re.search(r'querySelector\("\.cost"\)[\s\S]{0,80}costNote', body), (
        "makeRoomPlot never writes costNote's sentence into the card's "
        ".cost element, so both room cards print an empty footer"
    )
