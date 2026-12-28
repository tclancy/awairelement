"""Structural guards on the dashboard's CSS and JS (#86, #87).

The dashboard is the one part of this project with no runtime under test:
`templates/dashboard.html` and `static/dashboard.js` are shipped verbatim to a
browser, and a regression in either is invisible to every other test here.

These are deliberately structural rather than cosmetic. Each one pins the
*mechanism* a fix depends on, not the wording around it:

- uPlot's own stylesheet sizes the chart root with `width: min-content`. A
  legend locked to one line therefore makes the whole chart as wide as the
  populated legend string, which is what pushed a 604px precipitation legend
  out of a 334px card (#86). Both halves of that — the width pin and the
  absence of the nowrap lock — have to hold together, so both are asserted.
- uPlot binds its cursor to mouse events only, so every chart needs the touch
  plugin explicitly. Adding a third chart factory and forgetting it is the
  realistic regression, so the test counts plots rather than naming them (#87).
- uPlot nulls its cursor index for an out-of-range left, and with sync
  publishing on that blanks every card at once, so the touch read has to
  clamp. That is asserted here because it is invisible in a mouse-only test:
  a mouse cannot leave the element while still reporting moves to it.
- `cursor.sync.key` IS the subscription — uPlot's constructor ends with
  `syncGroup.sub(self)` — so an explicit `sync.sub(plot)` beside it registers
  every chart twice and doubles peer cursor work (#90). Both halves are pinned
  together: the key must be present *and* nothing may subscribe by hand.

Browser-side behaviour (does the crosshair actually track a finger, does the
card stay the same height on hover) is verified against a headless Chromium at
several viewports; that run is captured in the PR that landed this file. What
lives here is the part CI can hold without a browser.
"""

import re
from pathlib import Path

import pytest

from tests._helpers import strip_js_comments

REPO = Path(__file__).resolve().parent.parent
DASHBOARD_HTML = REPO / "templates" / "dashboard.html"
DASHBOARD_JS = REPO / "static" / "dashboard.js"
UPLOT_CSS = REPO / "static" / "uplot.min.css"


@pytest.fixture(scope="module")
def html():
    return DASHBOARD_HTML.read_text()


@pytest.fixture(scope="module")
def js():
    return DASHBOARD_JS.read_text()


def _rule_body(css, selector):
    """The declarations of the first `selector { ... }` rule, or None."""
    match = re.search(
        r"(?:^|\})\s*" + re.escape(selector) + r"\s*\{([^}]*)\}", css, re.MULTILINE
    )
    return match.group(1) if match else None


def test_uplot_still_sizes_its_root_with_min_content():
    """The premise #86's fix rests on, checked against the vendored library.

    If a future uPlot drops `width: min-content`, the `.plot .uplot` override
    below stops being load-bearing and this whole file needs re-reading rather
    than quietly continuing to pass.
    """
    body = _rule_body(UPLOT_CSS.read_text(), ".uplot")
    assert body is not None, "no `.uplot` rule in the vendored uplot.min.css"
    assert "width: min-content" in body, (
        "vendored uPlot no longer sizes its root with min-content; re-derive "
        "#86 before trusting the `.plot .uplot { width: 100% }` override"
    )


def test_chart_root_is_pinned_to_the_card_width(html):
    body = _rule_body(html, ".plot .uplot")
    assert body is not None, "`.plot .uplot` rule is gone — see #86"
    assert "width: 100%" in body


def test_legend_is_not_locked_to_one_line(html):
    """`white-space: nowrap` on the legend is what caused #86.

    It reads like a clipping instruction and is the opposite: it makes the
    legend's min-content width the entire populated string, which uPlot then
    grows the chart root to match.
    """
    body = _rule_body(html, ".u-legend")
    assert body is not None, "`.u-legend` rule is gone"
    assert "nowrap" not in body, (
        "the one-line lock is back; it grows the chart root past the card (#86)"
    )


def test_legend_reserves_a_fixed_height_and_clips(html):
    """No layout shift on hover, and an extra row can never spill the card.

    The `height:` here has to be anchored rather than substring-matched:
    `min-height: var(--legend-rows)...` contains the same text and is exactly
    the regression, since a min-height lets the legend grow on hover again.
    """
    body = _rule_body(html, ".u-legend")
    assert body is not None, "`.u-legend` rule is gone"
    assert "overflow: hidden" in body
    assert re.search(r"(?:^|;)\s*height:\s*calc\(var\(--legend-rows\)", body), (
        "legend height must be a plain `height`, not a min-/max- variant"
    )
    root = _rule_body(html, ":root")
    assert root is not None, "`:root` custom properties are gone"
    assert re.search(r"--legend-rows:\s*\d+\s*;", root), (
        "--legend-rows must be a whole number of rows; a content-derived "
        "height re-introduces the hover shift the nowrap lock was there to stop"
    )
    assert re.search(r"--legend-row-height:\s*[\d.]+em\s*;", root), (
        "the row height must scale with the font, or a browser-imposed "
        "minimum font size clips the last row instead of growing the box"
    )


def test_a_card_carrying_an_overlay_reserves_an_extra_legend_row(html):
    """An overlay card carries a 5th legend entry — #42's pressure, #109's outdoor.

    Measured at 375px and 390px it wraps to three rows where every other card
    needs two, so without its own reservation `overflow: hidden` clips the
    fifth reading away entirely — on the phone #87 exists to serve.

    Asserted on the *attribute* selector rather than on either card's name.
    The rule shipped for #42 named `[data-outdoor="precipitation"]`, and the
    day #109 put an overlay on the indoor temp card that selector went stale
    silently: the new card drew its fifth entry into a two-row box and clipped
    it, with nothing failing. A selector keyed on the marker covers the next
    one without an edit.

    The seventh-entry rules are one per overlay rather than one per card, and
    `test_every_overlay_card_reserves_four_rows` (in
    `tests/test_web_overlay_cards.py`) is what holds the pair in step with
    `web.METRIC_OVERLAYS`. Here they are only checked to exist: the temp card's
    (#109, #156) and the humidity card's (#156).
    """
    body = _rule_body(html, ".card[data-overlay] .u-legend")
    assert body is not None, (
        "no legend-height override keyed on `data-overlay` — a per-card "
        "selector goes stale the moment another card grows an overlay"
    )
    assert re.search(r"--legend-rows:\s*3\s*;", body)
    # The basement overlay is a sixth entry and needs a fourth row once the
    # legend is populated (measured at 375px, and at every width worst-case).
    both = _rule_body(html, '.card[data-overlay~="basement-temp"] .u-legend')
    assert both is not None and re.search(r"--legend-rows:\s*4\s*;", both)
    # The bedroom head's temperature is the temp card's seventh entry (#156, in
    # the slot #139's dining line held) and needs the same four rows, not a
    # fifth -- measured against a real database at 1440/768/430/390/360,
    # natural 72px against the 74.8px four reserve. Its own rule, because the
    # basement's is keyed to a different overlay.
    three = _rule_body(html, '.card[data-overlay~="bedroom-temp"] .u-legend')
    assert three is not None and re.search(r"--legend-rows:\s*4\s*;", three)
    # The humidity card carries the same seven entries (#156) and takes the
    # same four rows -- its populated legend is strictly narrower than the one
    # those widths were measured on.
    humid = _rule_body(html, '.card[data-overlay~="basement-humid"] .u-legend')
    assert humid is not None and re.search(r"--legend-rows:\s*4\s*;", humid)
    assert not re.search(r'\.card\[data-outdoor="[a-z]+"\]\s*\.u-legend', html), (
        "a legend reservation is still keyed to one named card; key it on "
        "`[data-overlay]` so every overlay card is covered"
    )


def _overlay_push_block(js_code):
    """The one `seriesConfig.push` every temperature overlay goes through."""
    match = re.search(
        r"for \(const overlay of overlays\) \{\s*seriesConfig\.push\(\{.*?\}\);",
        js_code,
        re.S,
    )
    assert match, (
        "no `for (const overlay of overlays)` loop pushing the temperature "
        "overlays — if the overlays moved, these guards have to move with them"
    )
    return match.group(0)


def test_the_overlay_loop_names_no_scale_at_all(js_code):
    """Every metric-card overlay is drawn against its card's own y axis.

    The guarantee #109 needs is that its outdoor trace shares the indoor
    temperature's y axis: both series are a temperature in the same unit, the
    gap between them IS the thing the chart was asked for, and two auto-fitted
    axes draw a 1° indoor drift and a 20° outdoor swing as the same stroke.
    Since #156 the humidity card wants the same thing of its three traces.

    **This rule has been round the loop once and is back where it started.**
    It began as "no `scale:` in the push block, ever". #139 put the dining
    head's metered draw on the temp card in watts, which made the rule "the
    claim is made once, per entry, as `scale: overlay.scale`". #156 took the
    draw off that card -- it rides the Great room card now, beside the head
    that produces it -- so no overlay on any metric card is anything but that
    card's own quantity, and the outright ban is the honest guard again. A
    per-entry scale would be a second unit on a shared AXIS, which was never
    the fix; a literal here would be the #109 regression under a new spelling.

    A card that genuinely carries two quantities still exists, two of them, and
    neither goes through this loop:
    `test_a_card_drawing_a_second_quantity_gives_it_its_own_right_hand_axis`
    covers those.
    """
    declared = [
        d.strip()
        for d in re.findall(r"\bscale\s*:\s*([^,\n}]+)", _overlay_push_block(js_code))
    ]
    assert declared == [], (
        f"the overlay push block declares scale(s) {declared}; an overlay on a "
        "metric card is that card's own quantity in that card's own unit, so "
        "it is drawn against that card's axis and names no scale (#156). A "
        "card carrying a second quantity declares it in its own factory"
    )


def test_a_card_drawing_a_second_quantity_gives_it_its_own_right_hand_axis(js_code):
    """A named scale with no axis is a trace drawn against nothing visible.

    uPlot will happily autoscale a series onto an unlabelled scale: the line
    renders, at a height no reader can convert into a number, and the only hint
    that it is not a temperature is the unit in the hover value. #42's pressure
    overlay pairs its scale with a `side: 1` axis for this reason, and the room
    cards' metered draw does the same.

    Both sites are checked by harvesting every series that names a scale and
    every axis that names one, and asserting the two sets agree: a series on a
    scale with no axis is the failure above, and an axis for a scale no series
    uses is a ruler for nothing. Keyed on the scale NAMES rather than on the
    factories, so the next card that carries a second unit is covered without
    an edit here.
    """
    on_series = set(re.findall(r'scale:\s*"(\w+)"', js_code))
    assert on_series, (
        "no series names a scale any more -- the precipitation card's pressure "
        "trace and the room cards' draw both should (#42, #139)"
    )
    axes = [body for body in re.findall(r"axes\.push\(\{(.*?)\}\);", js_code, re.S)]
    assert axes, "no chart pushes a right-hand axis"
    on_axes = set()
    for body in axes:
        named = re.search(r'scale:\s*"(\w+)"', body)
        assert named, f"a right-hand axis names no scale: {body.strip()[:80]!r}"
        assert re.search(r"side:\s*1\b", body), (
            f"a second-quantity axis is not on side 1: {body.strip()[:80]!r}"
        )
        on_axes.add(named.group(1))
    assert on_series == on_axes, (
        f"series are drawn on scales {sorted(on_series)} and axes are drawn "
        f"for {sorted(on_axes)} -- a scale with no axis is a line at a height "
        "no reader can convert into a number"
    )


def test_an_axis_is_only_drawn_for_a_trace_that_has_a_reading(js_code):
    """An empty trace must not put a ruler on the card for a line that is absent.

    Measured, not reasoned: served a copy of the homelab database with every
    `delta_wh` and window bound NULLed — which is what every box ran before
    parsons-pulse #182 and what any box runs with the bridge down — the card
    rendered three axes, the third being the literal labels `0.00` through
    `1.00` (measured 2026-11-06; `0` and `1` when that was first written,
    before `tickValues` began writing a label to its increment) down
    the right-hand edge of a temperature chart. With the gate, two. The legend
    entry stays in both, which is how a dead source already renders here; it is
    the axis that has nothing to say.

    The gate lives in the room-card factory since #156, where the draw now is.
    Keyed on the guard being in the axis push's condition rather than on the
    helper existing somewhere in the file: `hasReading` defined and not called
    there is exactly the regression. The precipitation card's pressure axis
    takes a FIXED range rather than a data-backed one, so it has nothing to
    gate -- an empty pressure trace still leaves a ruler that reads correctly.
    """
    factory = _function_source(js_code, "makeRoomPlot")
    condition = re.search(
        r"if \(([^)]*(?:\([^)]*\)[^)]*)*)\)\s*\{\s*scales\.", factory, re.S
    )
    assert condition, "the room card's axis push is no longer guarded by an `if`"
    assert "hasReading(payload.watts)" in condition.group(1), (
        "the room card's watts axis is created without checking the trace has "
        f"a reading; condition is `{condition.group(1).strip()}`"
    )


def test_plot_container_clips_its_contents(html):
    """The outer guarantee: nothing inside a card paints outside it."""
    body = _rule_body(html, ".plot")
    assert body is not None
    assert "overflow: hidden" in body


def test_every_chart_registers_the_touch_cursor_plugin(js):
    """Counted, not named — a new chart factory that forgets it fails here."""
    plots = len(re.findall(r"\bnew uPlot\(", js))
    registrations = len(re.findall(r"(?<!function )\btouchCursorPlugin\(\)", js))
    assert plots >= 2, f"expected at least two uPlot instantiations, found {plots}"
    assert registrations == plots, (
        f"{plots} charts but {registrations} touchCursorPlugin() registrations — "
        "a chart without it has no touch path to the crosshair (#87)"
    )


def test_touch_cursor_publishes_to_the_sync_group(js):
    """`setCursor(opts)` moves one chart; the third argument moves all of them.

    Without `_pub` the scrubbed card updates and the other five stay at "--",
    which is a subtler version of the bug #87 is about.
    """
    call = re.search(r"u\.setCursor\(\s*\{[^}]*\},\s*([^)]*)\)", js)
    assert call is not None, "touch handler no longer calls u.setCursor"
    args = [a.strip() for a in call.group(1).split(",") if a.strip()]
    assert args == ["true", "true"], (
        f"expected setCursor(opts, _fire, _pub) with both true, got {args}"
    )


def test_touch_handlers_track_the_finger_on_this_chart(js):
    """`touches` is every finger on the screen; `targetTouches` is ours.

    With a finger already resting anywhere on the page, `e.touches[0]` is that
    stationary finger: `start` records its coordinates, every move re-reads it,
    dx/dy stay at zero, the axis never locks and the drag silently does
    nothing. The same wrong-finger read turns a pinch into a scrub.
    """
    assert "e.touches[" not in js, "touch handlers must read e.targetTouches"
    assert js.count("e.targetTouches[0]") == 2, (
        "touchstart and touchmove both read the finger on this chart"
    )
    assert "e.changedTouches[0]" in js, (
        "touchend has no live touches — the lifted finger is in changedTouches"
    )


def test_touch_listeners_stay_passive(js):
    """`touch-action: pan-y` does the scroll arbitration, not preventDefault.

    A non-passive touch listener here would let a future edit block scrolling
    on every chart — the exact failure #36 fixed.
    """
    handlers = re.findall(
        r'addEventListener\(\s*"(touch\w+)"(.*?)\{\s*passive:\s*(\w+)\s*\}',
        js,
        re.DOTALL,
    )
    assert handlers, "no touch listeners found in dashboard.js"
    # Superset, not equality: the three below are what the crosshair needs, and
    # a fourth (touchcancel) is hardening, not a regression.
    assert {name for name, _, _ in handlers} >= {
        "touchstart",
        "touchmove",
        "touchend",
    }
    for name, body, passive in handlers:
        assert passive == "true", f"{name} listener is not passive"
        assert "preventDefault" not in body, f"{name} calls preventDefault"


def test_touch_reads_are_clamped_to_the_plot_area(js):
    """An unclamped left below zero blanks every synced card at once.

    Implicit touch capture keeps delivering touchmove after the finger leaves
    the element, and the plot area starts ~65px into the card, so scrubbing
    left toward older data crosses zero well before the finger leaves the
    screen. uPlot then nulls the cursor index and — because the read publishes
    to the sync group — every legend on the page snaps back to "--" and stays
    there, since touchend only re-reads for a tap.
    """
    assert re.search(r"const clamp = \(", js), "the clamp helper is gone"
    call = re.search(r"u\.setCursor\(\s*\{(.*?)\},", js, re.DOTALL)
    assert call is not None, "touch handler no longer calls u.setCursor"
    args = call.group(1)
    assert "left: clamp(" in args, "left is passed to setCursor unclamped"
    assert "top: clamp(" in args, "top is passed to setCursor unclamped"


@pytest.fixture(scope="module")
def js_code(js):
    """dashboard.js with comments stripped — see `strip_js_comments`."""
    return strip_js_comments(js)


def test_the_comment_stripper_keeps_strings_and_drops_comments():
    """The helper the two sync guards rest on, checked against its own traps."""
    stripped = strip_js_comments(
        'const u = "http://x//y";\n'
        "sync.sub(a); // sync.sub(b)\n"
        "/* sync.sub(c)\n   sync.sub(d) */\n"
        "const t = `//not a comment`;\n"
        "const esc = 'it\\'s // fine';\n"
        "const apos = /it's/;\n"
        "const slashes = s.replace(/\\/\\//g, ''); \n"
        "const cls = /[/*]/;\n"
        "const div = total / count; // trailing\n"
    )
    assert '"http://x//y"' in stripped, "a URL in a string was eaten as a comment"
    assert "`//not a comment`" in stripped, "template literal truncated"
    assert "'it\\'s // fine'" in stripped, "escaped quote ended the string early"
    assert "/it's/" in stripped, "an apostrophe in a regex opened a phantom string"
    assert "/\\/\\//g" in stripped, "a regex containing // was read as a comment"
    assert "/[/*]/" in stripped, "`/` inside a character class ended the regex"
    assert "total / count" in stripped, "division was mistaken for a regex literal"
    assert "trailing" not in stripped, "a comment after division survived"
    assert stripped.count("sync.sub(") == 1, (
        f"expected only the live call to survive, got {stripped.count('sync.sub(')}"
    )


def test_every_chart_joins_the_sync_group_through_its_cursor_config(js_code):
    """`cursor.sync.key` is the *whole* mechanism — uPlot subscribes on construct.

    Counted rather than named, like the touch-plugin guard above: the realistic
    regression is a new chart factory that renders fine and silently never joins
    the group, so its crosshair neither follows the other cards nor leads them.

    The key's *value* is pinned, not just the `sync: { key: ... }` shape. A
    shape-only match passes on `key: null` — and `uPlot.sync(null)` returns a
    fresh, uncached group every call, so that chart is subscribed to a private
    group of one. It renders correctly and its crosshair silently stands alone,
    which is this test's whole subject. A typo'd literal (`"awiar"`) does the
    same thing. Both were green against a shape-only match.

    This is also the reachability control for the absence assertion below. That
    one asserts something is *missing* from this file, and a file that stopped
    instantiating charts would satisfy it vacuously; pinning the positive
    mechanism to the chart count is what keeps the pair honest.
    """
    plots = len(re.findall(r"\bnew uPlot\(", js_code))
    keyed = len(re.findall(r"sync:\s*\{\s*key:\s*sync\.key\b", js_code))
    assert plots >= 2, f"expected at least two uPlot instantiations, found {plots}"
    assert keyed == plots, (
        f"{plots} charts but {keyed} `cursor: {{ sync: {{ key: sync.key }} }}` "
        "configs — a chart without one is absent from the shared sync group and "
        "its crosshair stands alone. If you hoisted the cursor config into a "
        "shared object or spread it in, count that instead of loosening this "
        "(#90)"
    )


def test_no_chart_subscribes_to_the_sync_group_a_second_time(js_code):
    """uPlot's constructor already ran `syncGroup.sub(self)`; a manual sub doubles it.

    Verified against the vendored v1.6.32, whose constructor ends
    `return Gi.sub(k), ...` with `Gi = uPlot.sync(cursor.sync.key)` — so passing
    a key *is* the subscription. An explicit `sync.sub(plot)` on the next line
    put every chart in the group's `plots[]` twice, and `pub()` walks that array,
    so each cursor move ran `updateCursor` twice on all seven peers. Measured on
    the live dashboard: 16 subscriptions for 8 cards and 2 pub calls per peer per
    move, against 8 and 1 after removal — with every peer's `cursor.idx` and
    `cursor.left` identical at both probe positions (#90).

    Harmless while a mouse was the only cursor source. #87 added a touch path
    that publishes on every `touchmove`, which is where the doubling started
    costing something on the device least able to absorb it.

    Bans *any* explicit `.sub(`, not the literal `sync.sub(`: a group reached as
    `uPlot.sync("awair").sub(plot)` or held in another local is the same defect
    in a different spelling, and a one-literal ban waves both through.
    """
    plots = len(re.findall(r"\bnew uPlot\(", js_code))
    assert plots >= 2, f"expected at least two uPlot instantiations, found {plots}"
    explicit = re.findall(r"\.sub\s*\(", js_code)
    assert not explicit, (
        f"{len(explicit)} explicit sync-group subscription(s) in dashboard.js — "
        "`cursor.sync.key` already subscribes each chart at construction, so "
        "this registers every plot twice and doubles peer cursor work (#90)"
    )


def test_the_opening_range_is_read_from_the_dom_not_written_into_the_js(js):
    """`state.range` must be derived from the pressed button, never a literal (#108).

    The default used to be written down three times — twice in `web.py`, once
    as `aria-pressed="true"` in the template, once here — and a change to any
    one of them left the other two behind. `web.DEFAULT_RANGE` is now the only
    copy, and this is the half of that no Flask test can reach: `dashboard.js`
    is shipped verbatim to a browser.

    Asserted on the *mechanism* rather than the absent string. A ban on the
    literal `"7d"` would pass the day somebody wrote `"today"` here instead —
    which is the same defect, and the one a reader implementing #108 by hand
    is most likely to introduce.
    """
    match = re.search(r"const state\s*=\s*\{(.*?)\}\s*;", js, re.S)
    assert match, "no `const state = { ... };` in dashboard.js"
    body = match.group(1)
    initialiser = re.search(r"\brange:\s*([^,]+),", body)
    assert initialiser, f"no `range:` key in the state initialiser: {body!r}"
    expression = initialiser.group(1)
    assert "dataset.range" in expression, (
        "`state.range` is initialised from "
        f"{expression.strip()!r} rather than from a button's `dataset.range` — "
        "the opening range belongs to `web.DEFAULT_RANGE` and is read back out "
        "of the rendered markup (#108)"
    )
    assert not re.search(r"""["'`]""", expression), (
        f"`state.range` is initialised from {expression.strip()!r}, which "
        "contains a string literal -- that is a second copy of a default that "
        "lives in `web.DEFAULT_RANGE` (#108). Scoped to the captured "
        "expression rather than to the whole state object, and scoped to ANY "
        "quote rather than to one immediately after `range:`: a literal in the "
        "SECOND position of a fallback -- `pressed ? pressed.dataset.range : "
        '"7d"` -- satisfies both the mechanism assertion above and a '
        "`range:\\s*[\"']` ban, and is the same defect."
    )


def test_the_template_presses_a_range_button_by_derivation_not_by_hand(html):
    """No range name and no pressed state is typed into `dashboard.html` (#108).

    The `<button>` row is rendered from `web.RANGE_LABELS` and pressed from
    `web.DEFAULT_RANGE`. Both halves are asserted, because either one alone
    leaves a working copy of the defect: a hand-written button list drifts from
    the ranges the endpoints accept, and a hand-written `aria-pressed="true"`
    drifts from the range they default to.

    The CSS rule `.ranges button[aria-pressed="true"]` is a *selector*, not a
    pressed button, so the search is scoped to the `<nav class="ranges">`
    element rather than run over the whole file.
    """
    nav = re.search(r'<nav class="ranges".*?</nav>', html, re.S)
    assert nav, 'no `<nav class="ranges">` in dashboard.html'
    markup = nav.group(0)
    assert 'aria-pressed="true"' not in markup, (
        "a range button is pressed by hand in the template — press it from "
        "`web.DEFAULT_RANGE` instead (#108)"
    )
    assert not re.search(r'data-range="[a-z0-9]', markup), (
        "a range name is typed into the template — render the row from "
        "`web.RANGE_LABELS` so it cannot drift from the ranges the endpoints "
        "accept (#108)"
    )
    assert "range_labels" in markup and "default_range" in markup


def test_the_overlay_trace_breaks_rather_than_spanning_a_stale_gap(js_code):
    """`spanGaps: false` on the outdoor series, and the reason is not cosmetic.

    `web._outdoor_temp_on_grid` nulls the trace once the last outdoor
    observation is older than `_OUTDOOR_CARRY_MAX_AGE_SECONDS`, so a dead
    outdoor poller arrives at the browser as a run of nulls. Spanned, uPlot
    joins the two live ends into one straight line across the outage — and a
    flat outdoor trace beside a moving indoor one reads as "the weather held
    steady", which is the single most misleading thing this chart can say.

    uPlot's default is `spanGaps: false`, so this asserts the key is present
    and false rather than merely absent: an explicit `true` is the regression,
    and "absent" and "present and false" are different edits to review.
    """
    assert re.search(r"spanGaps:\s*false", _overlay_push_block(js_code)), (
        "an overlay trace spans its gaps, so a poller outage draws as a flat "
        "line across the outage instead of a break (#109)"
    )


def test_the_overlay_series_is_actually_given_a_data_column(js_code):
    """A 5th series config with no 5th data array is a blank chart, not a bug report.

    uPlot indexes `data` by series position, so the config and the data array
    have to grow together. They are built in two separate places here — the
    ternary on `data` and the `push` onto `seriesConfig` — under one flag, and
    editing one without the other is the realistic slip. Neither structural
    guard above can see it: both read the series config alone.
    """
    match = re.search(r"const data = \[(.*?)\];", js_code, re.S)
    assert match, "no `const data = [...]` building the temp card's data array"
    columns = [part.strip() for part in match.group(1).split(",") if part.strip()]
    # ORDER, not membership. uPlot maps `data[i]` to `series[i]`, so
    # `[series.t, outdoorTemp, series.min, series.max, series.avg]` contains
    # every column, differs by exactly one comma, and silently makes the
    # outdoor trace the hidden `low` band while the real average is drawn as
    # the overlay — every number on the card wrong, nothing red. A membership
    # assertion cannot see that, and it was the mutant this test missed on
    # its first draft (#109 review).
    assert columns == [
        "series.t",
        "series.min",
        "series.max",
        "series.avg",
        "...overlays.map((o) => payload[o.payload])",
    ], (
        "the data columns must be the four base columns with the overlays "
        f"spread after them, in that order — got {columns}. The overlay "
        "series are pushed onto `seriesConfig` last and in `overlays` order, "
        "so their columns have to be last and in the same order too."
    )


def test_the_range_peak_is_rendered_on_the_metric_cards_and_only_there(js_code):
    """Counted on both sides, because both counts are decisions (#116).

    Six metric cards get a peak. The seventh chart -- the composite
    precipitation card -- does not: its header already carries rain
    accumulation plus the pressure trace's value and trend arrow (#42) under
    the longest name on the page, and a third segment measured at 1440px
    wrapped `.card h2` onto a second line, growing that card taller than its
    row-mates.

    The eighth, the Bedroom card (mini split scope, step 4), does not either:
    its header already carries the head temperature and its setpoint, and a
    peak head temperature answers no "how bad did it get" question -- the
    card's question is whether the head is heating, which the draw answers.

    The fourth factory is the humidity view's (#161), which draws two cards
    and reports no peak on either. Both refusals are decisions:

    - **Dew point** has six places on one axis and so no single current
      value, let alone a single extreme. A peak over all six would be
      whichever place was wettest, unlabelled -- and the extreme that matters
      on that card is a *gap between* two lines rather than a height.
    - **Main zone humidity** is read against a target, so its interesting
      extreme is the LOW and "peak" is the wrong end. The figure that answers
      the question is already on the card: hours below target over the last
      seven days, in its own sentence under the header.

    A sixth chart factory moves `plots` and fails here whichever way it goes,
    which is the point: the next card has to decide, rather than inherit
    either answer by omission.

    The fifth factory is **Power & Solar** (`makePowerPlot`, #179), which also
    reports no range peak: it balances three series around a zero horizon
    (Solar `+`, Great room `−`, Bedroom `−`) and puts the physical kWh totals
    and Rate R dollars in a dedicated two-line footer instead of a single
    spike peak.

    Reads `js_code`, not `js`, and that is the difference between a guard and
    a decoration: commenting out the one `peakSuffix` call leaves its text in
    the raw file, so the raw counts stay (2, 1) while the shipped dashboard
    renders no peak at all. Measured — raw (2, 1), stripped (2, 0).
    """
    plots = len(re.findall(r"\bnew uPlot\(", js_code))
    renders = len(re.findall(r"(?<!function )\bpeakSuffix\(", js_code))
    assert plots == 5, (
        f"{plots} chart factories, expected 5 — does the new one report a "
        "range peak in its card header (#116)?"
    )
    assert renders == 1, (
        f"{renders} peakSuffix() calls, expected exactly 1 (the metric-card "
        "factory). A card with no peak reports no range extreme at all; a "
        "peak on the precipitation card wraps its header."
    )


def _params(js, name):
    match = re.search(r"function " + name + r"\(([^)]*)\)", js)
    assert match, f"no `function {name}(...)` definition"
    return [p.strip() for p in match.group(1).split(",") if p.strip()]


def _call_args(js, name):
    match = re.search(
        r"(?<!function )\b" + name + r"\(([^()]*(?:\[[^\]]*\][^()]*)*)\)", js
    )
    assert match, f"no call to `{name}(...)`"
    return [a.strip() for a in match.group(1).split(",") if a.strip()]


def test_the_peak_is_handed_to_the_factory_in_the_slot_it_declares(js_code):
    """POSITION, not membership — the same hazard as the overlay data columns.

    `makePlot(card, metric, series, outdoorTemp, peak)` ends with two
    arguments of different shapes and no way to tell them apart at runtime.
    Swap them at the call site and JavaScript says nothing: `outdoorTemp`
    becomes a number, `Array.isArray(38000)` is false, and the outdoor trace
    silently vanishes from a card whose stylesheet still reserves a legend row
    for it — while `peak` becomes an array that `fmt` renders through
    `Number([...])` as `NaN`. A membership assertion over the argument list
    cannot see any of it. (`makeOutdoorPlot` has no peak slot by design; its
    fourth argument is `allMetrics`, and the count test above is what keeps
    that a decision.)

    Also pins the peak's *source*: it is the server's `peaks`, keyed by this
    card's metric. Deriving it in the browser from `series.max` would pass a
    position check and re-introduce the second conversion path `/api/series`
    exists to avoid.
    """
    factory, payload = "makePlot", "seriesPayload"
    params = _params(js_code, factory)
    args = _call_args(js_code, factory)
    assert len(args) == len(params), (
        f"{factory} declares {params} and is called with {args}"
    )
    assert params[-1] == "peak", (
        f"{factory}'s last parameter is no longer `peak`: {params}"
    )
    assert args[params.index("peak")] == f"{payload}.peaks[metric]", (
        f"{factory} is handed {args[params.index('peak')]!r} in its `peak` "
        f"slot — it must be `{payload}.peaks[metric]`, the server-computed "
        "peak for THIS card's metric (#116)"
    )
    assert args[params.index("metric")] == "metric", (
        f"{factory}'s `metric` slot is {args[params.index('metric')]!r}"
    )


# --- Y-axis tick spacing (#139) ----------------------------------------------
#
# uPlot picks tick increments by fitting them to `axis.space`, the minimum
# pixel gap it will leave between two labels. Its own y default is 30, and at
# this dashboard's 83px of plot height that collapses a narrow range to ONE
# labelled value — measured in Chromium at a 375px viewport against the live
# homelab database on 2026-11-06, the temp card's degree axis rendered the
# single split `[20]` for four temperature traces, while the watts axis
# beside it rendered three. `AXIS_TICK_SPACE_PX` is what buys the finer
# increment back; these guards hold the three things that make it work.

UPLOT_JS = REPO / "static" / "uplot.iife.min.js"
UPLOT_Y_AXIS_DEFAULT_SPACE = 30


def _axes_arrays(js_code):
    """Every `const axes = [...]` initialiser, one per chart factory."""
    found = re.findall(r"const axes = \[(.*?)\];", js_code, re.S)
    assert found, "no chart factory builds an `axes` array any more"
    return found


def _function_source(js_code, name):
    """One brace-balanced `function name(...) { ... }`, body included."""
    start = js_code.index(f"function {name}(")
    depth, i = 0, js_code.index("{", start)
    while i < len(js_code):
        if js_code[i] == "{":
            depth += 1
        elif js_code[i] == "}":
            depth -= 1
            if depth == 0:
                return js_code[start : i + 1]
        i += 1
    raise AssertionError(f"`function {name}` is not brace-balanced")


def _tick_space_px(js_code):
    match = re.search(r"const AXIS_TICK_SPACE_PX = (\d+);", js_code)
    assert match, (
        "`AXIS_TICK_SPACE_PX` is gone from dashboard.js — the y-axis tick "
        "spacing is back to whatever uPlot defaults to (#139)"
    )
    return int(match.group(1))


def test_the_tick_space_is_tighter_than_uplots_own_default(js_code):
    """Derived from the vendored bundle, so a uPlot bump cannot make this inert.

    If `AXIS_TICK_SPACE_PX` were >= uPlot's own y default, every axis on the
    page would choose exactly the increments it chose before and the whole
    change would be a no-op that still reads as shipped. Pinning our number
    against a hard-coded 30 would have the same hole one layer up — uPlot
    could raise its default and our "tighter" value would silently stop being
    tighter — so the default is read out of the file that defines it.
    """
    bundle = UPLOT_JS.read_text()
    # Read the Y default out of uPlot's y-axis defaults object, not as a bare
    # substring. `"space:30" in bundle` is true of the X default too, so it
    # survives uPlot lowering its y default to 25 — the exact bump this test
    # claims to catch. Keyed on `scale:"y"`, because a minifier renames
    # identifiers and never object keys.
    found = re.search(r'scale:\s*"y"[^}]*?\bspace:\s*(\d+)', bundle)
    assert found, (
        "cannot find uPlot's y-axis default `space` in the vendored bundle. "
        "It is the number this dashboard's own spacing has to beat; measure "
        "it by hand in a browser before editing this test (#139)"
    )
    uplot_default = int(found.group(1))
    assert uplot_default == UPLOT_Y_AXIS_DEFAULT_SPACE, (
        f"the vendored uPlot's y-axis default `space` is {uplot_default}, not "
        f"{UPLOT_Y_AXIS_DEFAULT_SPACE}. Every split in the comment on "
        "`AXIS_TICK_SPACE_PX` was measured against the old default — "
        "re-measure in a browser before updating this number (#139)"
    )
    ours = _tick_space_px(js_code)
    assert ours < uplot_default, (
        f"AXIS_TICK_SPACE_PX is {ours}, which is not tighter than uPlot's own "
        f"y default of {uplot_default} — every axis would pick "
        "the increments it picked before and the temp card would be back to "
        "one labelled degree (#139)"
    )


def test_no_x_axis_carries_the_y_tick_spacing(js_code):
    """The x axis keeps uPlot's wider default, and that is the point of two styles.

    An x label here is a timestamp — `12am`, and on the first tick a second
    line carrying `11/6/26` — several times wider than a two-digit
    temperature. Spread the y style onto `axes[0]` and uPlot fits ticks to
    20px of a label that needs ~40, so the fix for an unreadable y axis
    arrives as an unreadable x one. Asserted on position 0 of every factory's
    array rather than on a count, because that is the slot uPlot treats as x.
    """
    for axes in _axes_arrays(js_code):
        first = axes.split(",")[0].strip()
        assert "yAxisStyle" not in first, (
            f"an `axes` array starts with {first!r}: the x axis must be built "
            "from `axisStyle()`, which leaves uPlot's 50px default in place "
            "(#139)"
        )
        assert first.startswith("axisStyle()"), (
            f"an `axes` array starts with {first!r} rather than `axisStyle()` "
            "— every chart's x axis is styled from one place"
        )


def test_every_right_hand_overlay_axis_carries_the_y_tick_spacing(js_code):
    """A second ruler on a card is a y axis too, and has to agree with the first.

    These are the `axes.push({...})` sites: the room cards' shared watts axis
    and the precipitation card's pressure axis. Built from the bare style they
    would fit ticks to a different rule than the axis facing them across the
    same chart — two rulers on one card, disagreeing about how dense a ruler
    is.

    Two since #156, where it was three: the temp card's watts axis went with
    the draw it was for, and the Bedroom card's became the shared room-card
    factory's, which the Great room card now draws through as well.
    """
    pushes = re.findall(r"axes\.push\(\{(.*?)\}\);", js_code, re.S)
    assert len(pushes) == 2, (
        f"expected 2 right-hand axis pushes (the room cards' watts, "
        f"pressure), found {len(pushes)} — a new one needs a decision here"
    )
    for body in pushes:
        assert "...yAxisStyle()" in body, (
            "a right-hand axis is spread from something other than "
            f"`yAxisStyle()`: {body.strip()[:80]!r} (#139)"
        )


def test_every_cards_own_y_axis_carries_the_tick_spacing(js_code):
    """No exemptions, and the first draft of this change had one.

    That draft kept uPlot's wider default on the rainfall axis, because at
    20px the finer increment it admits is 0.0025 in and uPlot's own
    formatter, capped at three decimal places, prints that tick `0.003`.
    The exemption was wrong twice over. It treated a LABEL problem as a
    SPACING problem — and measured against the 30-day record, a 0.006 in
    daily maximum makes the wider spacing choose 0.0025 too, so the
    exemption did not even buy what it claimed. `tickValues` fixes the
    labels instead, which lets every y axis take the same spacing.

    An exemption is what this guards against, not a spelling: a card built
    from the bare `axisStyle()` renders an axis that looks exactly like one
    that took the tighter rule.
    """
    exempt = [a for a in _axes_arrays(js_code) if "yAxisStyle" not in a]
    assert exempt == [], (
        f"{len(exempt)} chart factories build their own y axis from the bare "
        "`axisStyle()`, which is the x-axis style. Every y axis takes "
        "`yAxisStyle()`; if one genuinely cannot, the reason belongs beside "
        "it and in this test, measured (#139)"
    )


def test_the_tick_spacing_is_wired_to_the_constant_that_documents_it(js_code):
    """The constant and the style are two tokens, and only one was pinned.

    Found by mutation: `return { ...axisStyle(), space: 50 };` left
    `AXIS_TICK_SPACE_PX = 20` sitting above it, untouched and fully
    documented, while the temp card went straight back to a single `20`
    label — and all the other guards here stayed green. The constant is
    where the measurement lives, so the style has to read it rather than
    carry a number of its own.

    The second half is the inverse: `axisStyle()` must stay silent about
    spacing, or the x axis inherits a minimum calibrated for a two-digit
    temperature and crams its timestamps.
    """
    y_body = _function_source(js_code, "yAxisStyle")
    assert "space: AXIS_TICK_SPACE_PX" in y_body, (
        f"`yAxisStyle` does not read AXIS_TICK_SPACE_PX: {y_body.strip()!r} "
        "— the measured constant and the spacing that is actually applied "
        "have come apart (#139)"
    )
    x_body = _function_source(js_code, "axisStyle")
    assert "space" not in x_body, (
        f"`axisStyle` names a tick spacing: {x_body.strip()!r}. It is the "
        "x-axis style; a spacing here reaches the timestamps (#139)"
    )


def test_no_axis_pins_its_tick_precision(js_code):
    """Every axis label is written to its own increment's precision.

    A pinned precision is how a gridline ends up labelled with a number it
    is not drawn at, and both live cases were measured in Chromium at the
    card's real 83px rather than reasoned about:

    - an IDLE mini-split head. `overlayScaleRange` answers `[0, 1]` for a
      head that metered no energy, which is a real reading, so the axis is
      drawn. uPlot fits a 0.25 W increment and `toFixed(0)` printed the
      five gridlines `0 0 1 1 1`.
    - rainfall at a 0.006 in daily maximum, present in the 30-day record:
      uPlot's default formatter caps at three places and printed a
      0.0025 in increment as `0.003`.

    So the guard is on the mechanism rather than on any one axis: a
    `values:` on an axis goes through `tickValues`, whose floor argument may
    not be *lowered* by anything (it is a minimum, and uPlot's increment
    raises it). A bare `toFixed` in an axis formatter is the regression.
    """
    formatters = re.findall(r"\bvalues:\s*([^\n]+)", js_code)
    assert formatters, "no axis declares a `values` formatter any more"
    for f in formatters:
        assert f.startswith("tickValues("), (
            f"an axis formats its ticks with {f.strip().rstrip(',')!r} rather "
            "than `tickValues(...)`; a pinned precision labels a gridline "
            "with a number it is not drawn at (#139)"
        )
    assert "foundIncr" in _function_source(js_code, "tickValues"), (
        "`tickValues` ignores the increment uPlot hands it, which is the "
        "only thing that can tell it how many places a label needs (#139)"
    )
