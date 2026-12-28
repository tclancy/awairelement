/* Awair dashboard: six single-series small multiples with min/max bands,
   synced crosshairs, and alert-event washes. No build step. */
(function () {
  "use strict";

  // Temp unit symbol is stamped on <body data-temp-unit-symbol="..."> by
  // the server so a single TEMPERATURE_UNIT env var flips both API values
  // and the display label together.
  const TEMP_UNIT = document.body.dataset.tempUnitSymbol || "°C";
  const NON_METRIC_LABELS = { device: "Device", outdoor: "Outdoor" };
const METRICS = {
    co2:   { name: "CO₂",      unit: "ppm",     digits: 0 },
    voc:   { name: "TVOC",     unit: "ppb",     digits: 0 },
    pm25:  { name: "PM2.5",    unit: "µg/m³",   digits: 1 },
    temp:  { name: "Temp",     unit: TEMP_UNIT, digits: 1 },
    humid: { name: "Humidity", unit: "%",       digits: 1 },
    score: { name: "Score",    unit: "",        digits: 0 },
  };
  const OUTDOOR_METRICS = {
    temp: {
      name: "Outdoor Temp",
      unit: TEMP_UNIT,
      digits: 1,
      colorVar: "--series-outdoor-temp",
    },
    precipitation: {
      name: "Precipitation",
      unit: "in",
      digits: 2,
      colorVar: "--series-outdoor-precip",
    },
    pressure: {
      name: "Pressure",
      unit: "inHg",
      digits: 2,
      colorVar: "--series-outdoor-pressure",
    },
  };

  // The overlays each metric card can carry, keyed by the card's metric and in
  // draw order. `key` is the word in the card's space-separated
  // `data-overlay`; `payload` is the `/api/series` key holding the trace,
  // already on that card's own x-grid; `prefix` labels its latest value in the
  // card header, and an overlay with no prefix stays out of the header.
  //
  // **Every entry is its card's own quantity in its card's own unit, drawn
  // against the card's own y axis**, and that shared axis is the whole point:
  // the distance between an indoor line and an outdoor one IS the answer #109
  // asked for, where two auto-fitted axes would draw a 1 degree indoor drift
  // and a 20 degree outdoor swing as the same stroke. `web.METRIC_OVERLAYS`
  // carries the rule; the push loop below has no `scale:` to declare, which is
  // what makes it true of every entry rather than of the ones that remembered.
  //
  // The `scale:` machinery that used to live here arrived with #139's metered
  // draw and left with it in #156: the draw now rides the Great room card
  // beside the head that produces it, where a second quantity is declared in
  // the chart factory rather than in a list whose other entries share one
  // ruler. Two cards still carry two units -- precipitation's pressure trace
  // and the room cards' draw -- and both say so in their own factory.
  //
  // Only `outdoor-temp` has a header prefix, and it is a measured limit rather
  // than a preference: a fourth number needs ~265px against the ~245px the
  // header has at the card's 330-340px (measured at 1440 and 390), and the
  // wrapped header pushed the temp chart ~19px below its row-mates' and grew
  // the whole grid row. Every other overlay on either card is read from the
  // chart and its legend.
  const CARD_OVERLAYS = {
    // One temperature per place (#156): the Awair's own room is the card's
    // line, and outdoors, the basement and the bedroom head ride it. The
    // dining head is NOT here -- it reads the same room the Awair does, so the
    // two belong on the Great room card together.
    temp: [
      {
        key: "outdoor-temp",
        payload: "outdoor_temp",
        label: OUTDOOR_METRICS.temp.name,
        colorVar: OUTDOOR_METRICS.temp.colorVar,
        prefix: "out",
      },
      {
        key: "basement-temp",
        payload: "basement_temp",
        label: "Basement",
        colorVar: "--series-basement",
        prefix: null,
      },
      {
        key: "bedroom-temp",
        payload: "bedroom_temp",
        label: "Bedroom",
        colorVar: "--series-bedroom-head",
        prefix: null,
      },
    ],
    // The house's humidity in one place (#156). The Awair's reading is the
    // card's own series; the basement sensor and both heads ride it. All four
    // are a relative humidity in percent, so there is nothing to convert and
    // nothing that could want a second axis.
    //
    // **A head that reports no humidity draws as nothing at all**, which is
    // the honest rendering and may well be what both heads do: whether these
    // units carry SmartThings' `relativeHumidityMeasurement` has never been
    // verified (see `minisplit._head_humidity`). The entry stays either way,
    // the same way the temperature overlays stay through a dead poller -- a
    // break means "no reading", and here that covers "no such sensor" too.
    humid: [
      {
        key: "basement-humid",
        payload: "basement_humid",
        label: "Basement",
        colorVar: "--series-basement",
        prefix: null,
      },
      {
        key: "minisplit-humid",
        payload: "minisplit_humid",
        label: "Dining",
        colorVar: "--series-dining-head",
        prefix: null,
      },
      {
        key: "bedroom-humid",
        payload: "bedroom_humid",
        label: "Bedroom",
        colorVar: "--series-bedroom-head",
        prefix: null,
      },
    ],
  };

  // The words of a card's `data-overlay`, which is space-separated so one card
  // can carry more than one overlay.
  function overlayKeys(card) {
    return (card.dataset.overlay || "").split(" ").filter(Boolean);
  }

  // Storm-warning threshold: a 3-hour pressure drop of ~2 hPa (~0.06 inHg) is
  // the classic "front moving in" signal (#42). Arrow shows current direction
  // of change over the last 3 hours of the visible range.
  const PRESSURE_TREND_THRESHOLD_INHG = 0.06;
  const PRESSURE_TREND_WINDOW_SECONDS = 3 * 3600;
  // uPlot right-side y-axis (side: 1 = right). Fixed range keeps the eye on
  // rate-of-change; auto-fit would visually flatten normal variance.
  const PRESSURE_SCALE_MIN_INHG = 28.5;
  const PRESSURE_SCALE_MAX_INHG = 31.0;

  // The opening range is NOT written down here (#108). `web.DEFAULT_RANGE`
  // renders it as `aria-pressed="true"` on one button, and this reads it back
  // out; a literal here would be a second copy of the default that nothing
  // keeps in step with the server's, which is how the button row and the data
  // it fetched could disagree.
  //
  // The `||` covers a rendered row with NOTHING pressed, which happens if
  // `DEFAULT_RANGE` is ever set to a key absent from `RANGE_LABELS`.
  // `test_range_labels_cover_exactly_the_ranges_both_endpoints_accept` forbids
  // that today, so this is defence against a future edit, not a live path. It
  // is deliberately NOT a hard-coded range name: falling back to the first
  // button keeps the highlight and the fetch agreeing, which is the whole
  // point above. With no `.ranges button` at all the read throws and the
  // dashboard does not start -- correct, since there would be no way to change
  // range and nothing to fall back to.
  const opening =
    document.querySelector('.ranges button[aria-pressed="true"]') ||
    document.querySelector(".ranges button");
  const state = { range: opening.dataset.range, plots: [], events: [], dailyEvents: [] };
  // Cursor-broadcast group for the synced crosshair. Charts join it by
  // passing `cursor: { sync: { key: sync.key } }` — uPlot's constructor ends
  // with `syncGroup.sub(self)`, so that config IS the subscription. Do not
  // also call `sync.sub(plot)`: it registers each chart twice, and `pub()`
  // walks the group's array, so one cursor move ran `updateCursor` twice on
  // every peer (#90). Nothing here unsubscribes — `destroy()` does it, which
  // is what makes `load()`'s five-minute rebuild leak-free.
  const sync = uPlot.sync("awair");

  const cssVar = (name) =>
    getComputedStyle(document.documentElement).getPropertyValue(name).trim();

  function hexToRgba(hex, alpha) {
    const n = parseInt(hex.slice(1), 16);
    return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${alpha})`;
  }

  // Thousands-grouped, because uPlot groups the numbers this one sits beside:
  // the axis reads "40,000" and the legend "8,410", so a header reading
  // "38400 ppb" is the same quantity written two ways on one card (#116).
  // `navigator.language`, not the ICU default, because that is the locale
  // uPlot constructs its own `Intl.NumberFormat` with -- resolving the two
  // separately is how they would come to group differently.
  function fmt(value, digits) {
    return value == null
      ? "–"
      : Number(value).toLocaleString(navigator.language || "en-US", {
          minimumFractionDigits: digits,
          maximumFractionDigits: digits,
        });
  }

  // The header's second number: the highest single reading in the visible
  // range, which before #116 the card had no way to tell you.
  //
  // The drawn line is `avg` and uPlot's legend is LIVE — its `low`/`high` are
  // the extremes of the one bucket under the cursor, not of the range — so
  // reading the peak off the chart meant hovering the exact bucket that set
  // it. On `today` that bucket is 60 s wide and a spike is one of them, a few
  // pixels across. Tom's report was a 35,000-topping TVOC line against a
  // legend saying "high: 8,410": both numbers correct, neither one the answer.
  //
  // Computed in `awair.series.peak` and shipped on the payload rather than
  // derived here, so it is unit-tested and converted exactly once, with the
  // series it summarises. Bare of its unit on purpose — the header states the
  // unit once already, and this segment has to fit beside the overlay
  // suffixes on the temp and precipitation cards at phone widths.
  function peakSuffix(peak, digits) {
    return peak == null ? "" : " · peak " + fmt(peak, digits);
  }

  // The basement watch's badge (parsons-pulse #205): the basement is above
  // 62 degrees while the outdoor high of the last day cannot account for it.
  //
  // Its own line under the header rather than another segment in it — the
  // temp card's header already carries six numbers, and the badge is a
  // sentence. Drawn only on `status === "on"`: `"clear"` and `"unknown"` are
  // both silence here, because this card has no grey state and inventing one
  // for "we have no reading" would say more than the payload knows.
  //
  // Composed here rather than shipped as a sentence from the server, so the
  // endpoint keeps publishing facts and the wording is a presentation
  // decision — the same split `/api/latest` keeps when it ships open events
  // instead of a colour.
  function renderWatch(card, watch, unit) {
    const badge = card.querySelector(".watch");
    if (!badge) return;
    const on = watch && watch.status === "on";
    badge.hidden = !on;
    if (!on) {
      badge.textContent = "";
      return;
    }
    // Both numbers, because either alone is half the claim: the basement
    // reading without the outdoor high reads as a thermostat complaint, and
    // the high without the basement reading does not say what is warm.
    //
    // "now" and "then" are load-bearing, not filler. `basement` is the newest
    // reading and `outdoor_high` is the high as of the TRIP, which the latch
    // can hold up to 42 hours behind it — so a standing watch can show
    // "41 °F" through an afternoon that actually reached 77 °F. Stating the
    // two tenses is cheaper than publishing a second high, and it is the
    // honest sentence: the watch's claim has always been about the day
    // behind the trip.
    badge.textContent =
      "Warm for the weather" + sinceSuffix(watch.since) +
      " — now " + fmt(watch.basement, 1) + " " + unit +
      ", outdoor high then " + fmt(watch.outdoor_high, 1) + " " + unit;
  }

  // When the watch was raised, in the reader's own clock. Omitted rather than
  // guessed at if the payload carries no stamp: a badge that said "since
  // Invalid Date" would be worse than one that said nothing about when.
  //
  // The date is dropped when the trip was today, which is the ordinary case
  // and the one that costs the most: the badge is a sentence on a card that
  // is 330px wide on a phone, and "11/14/2026, 5:52:00 PM" is most of a line
  // on its own. The latch can hold overnight, so the date is kept when it
  // actually says something.
  function sinceSuffix(since) {
    if (since == null) return "";
    const at = new Date(since * 1000);
    if (Number.isNaN(at.getTime())) return "";
    const clock = at.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
    const sameDay = at.toDateString() === new Date().toDateString();
    return " since " + (sameDay ? clock : at.toLocaleDateString() + " " + clock);
  }

  // Wash alert-event spans onto a chart, clipped to the plotting area.
  function eventWashPlugin(metric) {
    return {
      hooks: {
        drawClear: (u) => {
          const ctx = u.ctx;
          ctx.save();
          ctx.beginPath();
          ctx.rect(u.bbox.left, u.bbox.top, u.bbox.width, u.bbox.height);
          ctx.clip();
          for (const ev of state.events) {
            if (ev.metric !== metric) continue;
            const color = cssVar(`--event-${ev.tier}`) || cssVar("--event-relative");
            const x0 = u.valToPos(ev.opened_at, "x", true);
            const x1 = u.valToPos(ev.closed_at ?? Date.now() / 1000, "x", true);
            ctx.fillStyle = hexToRgba(color, 0.12);
            ctx.fillRect(x0, u.bbox.top, Math.max(x1 - x0, 2), u.bbox.height);
          }
          ctx.restore();
        },
      },
    };
  }

  // Sunrise/sunset glyphs painted along the top of the plot canvas (#32).
  // Server ships `daily_events: [{ts, kind: "sunrise"|"sunset"}]` computed from
  // AWAIR_LAT/AWAIR_LON in the AWAIR_TZ zone; the plugin just paints them.
  // Drawn in `draw` so glyphs land above series and event wash but below the
  // crosshair overlay, same slot as the ceiling line.
  //
  // Glyph size scales with the active date range (#47) — 30d packs ~60 glyphs
  // into the plot so they stay small; today shows just 1–2 and needs the
  // headroom. Y-offset tracks font size so the glyph never clips off the top.
  const SOLAR_GLYPH_PX = { today: 16, "7d": 13, "30d": 10 };
  function sunMoonMarkersPlugin() {
    return {
      hooks: {
        draw: (u) => {
          if (!state.dailyEvents.length) return;
          const ctx = u.ctx;
          const size = SOLAR_GLYPH_PX[state.range] || 10;
          const y = u.bbox.top + size;
          ctx.save();
          ctx.beginPath();
          ctx.rect(u.bbox.left, u.bbox.top, u.bbox.width, u.bbox.height);
          ctx.clip();
          ctx.fillStyle = cssVar("--ink-muted") || "#898781";
          ctx.textAlign = "center";
          ctx.textBaseline = "middle";
          ctx.font = `${size}px system-ui, -apple-system, sans-serif`;
          for (const ev of state.dailyEvents) {
            const x = u.valToPos(ev.ts, "x", true);
            if (x < u.bbox.left || x > u.bbox.left + u.bbox.width) continue;
            ctx.fillText(ev.kind === "sunrise" ? "☀" : "☾", x, y);
          }
          ctx.restore();
        },
      },
    };
  }

  // uPlot binds its cursor to mouse events only, and no browser synthesises
  // mousemove during a touch drag — so on a phone there is no gesture that
  // reads a value off a chart and the legend never populates (#87). Drive the
  // cursor from touch directly instead of hoping for compatibility events.
  //
  // `.plot { touch-action: pan-y }` already hands vertical gestures to the
  // page and horizontal ones to us, so these listeners stay passive and never
  // preventDefault. The axis lock is still needed on top of that: a vertical
  // page scroll that starts on a chart streams touchmove at us the whole way
  // down the page, and without the lock the crosshair rides along with it.
  const TOUCH_AXIS_LOCK_PX = 8;

  function touchCursorPlugin() {
    return {
      hooks: {
        ready: (u) => {
          let start = null;
          let axis = null;
          // Captured once per gesture rather than per touchmove: reading it in
          // the move handler forces a synchronous layout right after the
          // previous move retransformed eight plots. Safe to cache because an
          // x-locked gesture is one `touch-action: pan-y` will not scroll.
          let rect = null;

          // uPlot nulls the cursor index — and blanks the legend to "--" — for
          // a left below zero or a top past the plot height, and with _pub on
          // that blank publishes to every synced card. The plot area starts
          // ~65px into the card, so scrubbing left toward older data crosses
          // zero long before the finger leaves the screen. Clamp so the read
          // saturates at the edge instead of wiping the page.
          const clamp = (v, hi) => (v < 0 ? 0 : v > hi ? hi : v);

          // (_fire, _pub) — _pub is what republishes to the `awair` sync
          // group, so scrubbing one card moves the crosshair on all of them
          // the way a mouse does. Omit it and the other five cards stay "--".
          const readAt = (touch) => {
            if (rect === null) return;
            u.setCursor(
              {
                left: clamp(touch.clientX - rect.left, rect.width - 1),
                top: clamp(touch.clientY - rect.top, rect.height - 1),
              },
              true,
              true
            );
          };

          u.over.addEventListener(
            "touchstart",
            (e) => {
              // targetTouches, not touches: `touches` is every finger on the
              // screen, so a finger already resting elsewhere would be the one
              // we tracked and the gesture would silently never move.
              const touch = e.targetTouches[0];
              if (!touch) return;
              start = { x: touch.clientX, y: touch.clientY };
              axis = null;
              rect = u.over.getBoundingClientRect();
              // Deliberately no read here. A gesture that turns out to be a
              // page scroll would otherwise still yank the crosshair to
              // wherever the finger happened to land. Taps read on touchend.
            },
            { passive: true }
          );

          u.over.addEventListener(
            "touchmove",
            (e) => {
              const touch = e.targetTouches[0];
              if (!touch || start === null) return;
              if (axis === null) {
                const dx = Math.abs(touch.clientX - start.x);
                const dy = Math.abs(touch.clientY - start.y);
                if (Math.max(dx, dy) < TOUCH_AXIS_LOCK_PX) return;
                // Locked once and kept for the rest of the gesture: a scroll
                // that drifts sideways halfway down must not become a scrub.
                axis = dx > dy ? "x" : "y";
              }
              if (axis === "x") readAt(touch);
            },
            { passive: true }
          );

          u.over.addEventListener(
            "touchend",
            (e) => {
              const touch = e.changedTouches[0];
              // axis === null means the finger never travelled far enough to
              // be classified — that is a tap, and a tap is a read.
              if (touch && start !== null && axis === null) readAt(touch);
              start = null;
              axis = null;
              rect = null;
            },
            { passive: true }
          );

          // touchcancel is the same teardown: the OS took the gesture (a call
          // arrived, a system edge-swipe won) and no touchend is coming.
          u.over.addEventListener(
            "touchcancel",
            () => {
              start = null;
              axis = null;
              rect = null;
            },
            { passive: true }
          );

          // Nothing clears the values afterwards, on purpose. There is no
          // mouseleave on touch, and leaving the last-read values on screen
          // is the whole point — clearing them puts us back at #87.
        },
      },
    };
  }

  // Dashed horizontal reference line at the alert ceiling for this metric.
  // Anchors the eye when uPlot autoscales Y to a peak so 1500 ppb VOC doesn't
  // read as "cleared" when it's still 15× baseline and above the ceiling (#25).
  // Drawn in the `draw` hook so it lands over the series and event wash but
  // below the crosshair overlay.
  function ceilingLinePlugin(ceiling) {
    return {
      hooks: {
        draw: (u) => {
          if (u.scales.y.min == null || u.scales.y.max == null) return;
          if (ceiling < u.scales.y.min || ceiling > u.scales.y.max) return;
          const ctx = u.ctx;
          const y = Math.round(u.valToPos(ceiling, "y", true)) + 0.5;
          const color = cssVar("--event-ceiling") || "#d03b3b";
          ctx.save();
          ctx.beginPath();
          ctx.rect(u.bbox.left, u.bbox.top, u.bbox.width, u.bbox.height);
          ctx.clip();
          ctx.strokeStyle = hexToRgba(color, 0.55);
          ctx.lineWidth = 1;
          ctx.setLineDash([4, 3]);
          ctx.beginPath();
          ctx.moveTo(u.bbox.left, y);
          ctx.lineTo(u.bbox.left + u.bbox.width, y);
          ctx.stroke();
          ctx.restore();
        },
      },
    };
  }

  // An overlay that brings its own axis gets that axis anchored at zero rather
  // than auto-fitted. The one quantity that needs one here is a power draw,
  // which has a true zero, and "is it drawing anything at all" is the first
  // question the line answers -- auto-fitted, a head cycling between 490 W and
  // 1000 W fills the card with the top half of its range and draws the
  // rounding on an idle head as a mountain range. Headroom keeps the peak off
  // the card's top edge.
  //
  // `max <= 0` is every sample metered at zero, which is a real reading of a
  // head that drew nothing: it answers [0, 1] and draws a flat floor.
  //
  // `max == null` is a live path, not defence, and an earlier draft of this
  // comment said the opposite. The axis is only created for a trace with a
  // reading in it (`hasReading`, at the axis push below), so the FIRST paint
  // never hits it -- but uPlot re-derives a data-backed range on every
  // x-zoom, and the range it hands this function is taken over the visible
  // window alone. Measured: on `30d`, drag-selecting the leftmost eighth (2
  // to 5 October, before parsons-pulse #182 shipped the window fields) leaves
  // the right-hand axis reading `0.00` through `1.00` (it was `0` and `1`
  // until `tickValues` started writing a label to its own increment's
  // precision). That is the honest picture of a
  // window the head reported no energy for, and it is why the arm returns a
  // range rather than letting a degenerate [0, 0] through.
  const OVERLAY_SCALE_HEADROOM = 1.05;
  function overlayScaleRange(u, min, max) {
    return [0, max == null || !(max > 0) ? 1 : max * OVERLAY_SCALE_HEADROOM];
  }

  // Minimum pixel gap uPlot must leave between two tick labels on a y axis.
  // uPlot's own default is 30, and at this card's 83px of plot height that is
  // large enough to collapse a narrow range to a SINGLE labelled value --
  // measured in Chromium at a 375px viewport against the live homelab
  // database on 2026-11-06, with the rendered `_splits` read off each plot:
  //
  //   card           y range        space 30      space 20
  //   Temp (°C)      15.8 - 23.5    [20]          [16, 18, 20, 22]
  //   Bedroom (°C)   12.1 - 19.6    [15]          [14, 16, 18]
  //   TVOC (ppb)     0 - 7400       [0, 5000]     [0, 2000, 4000, 6000]
  //   Humidity (%)   53 - 70        [60, 70]      [55, 60, 65, 70]
  //   CO2 (ppm)      390 - 1250     [500, 1000]   [500, 750, 1000, 1250]
  //   Precip. (in)   0 - 0.0088     [0, 0.005]    [0, 0.0025, 0.005, 0.0075]
  //
  // The two °C cards are why this exists. Four temperature traces drawn
  // against one labelled gridline is not a ruler, and on the Temp card that
  // single label is `20` while the right-hand watts axis also prints a `20`,
  // at a different height, for a different quantity -- so the one number the
  // degree axis offered was the one number most able to be read as the other
  // axis's.
  //
  // Five of the eleven axes do not move at all -- PM2.5, Score, both `watts`
  // axes and `pressure`. Their next-finer increment still does not fit at
  // 20, which is the point of a minimum rather than a target. There is no
  // exemption: a finer increment is only a hazard when a label is written to
  // fewer places than it needs, and `tickValues` above is what stops that,
  // on every axis, at any increment.
  //
  // Not a tick COUNT, deliberately: a count forces labels onto an axis that
  // has no room for them, and the failure that produces -- overlapping text
  // on a phone -- is worse than the one being fixed.
  const AXIS_TICK_SPACE_PX = 20;

  // One axis style for every card. A function and not a constant because
  // `cssVar` reads the live palette: a theme flip rebuilds the plots, and a
  // style object built once at load would hold the colours of whichever
  // palette happened to be active then.
  function axisStyle() {
    return {
      stroke: cssVar("--ink-muted"),
      grid: { stroke: cssVar("--grid"), width: 1 },
      ticks: { stroke: cssVar("--axis"), width: 1 },
      font: "11px system-ui, sans-serif",
    };
  }

  // How many decimal places it takes to write this increment exactly.
  // uPlot's increments come off a decimal ladder (1, 2, 2.5, 5 x a power of
  // ten), so `String` renders them cleanly; the exponent branch is for the
  // small end, where JS switches to `2.5e-7` on its own.
  function decimalsOf(incr) {
    const text = String(incr);
    const e = text.indexOf("e");
    if (e < 0) return (text.split(".")[1] || "").length;
    const fraction = (text.slice(0, e).split(".")[1] || "").length;
    return Math.max(0, fraction - Number(text.slice(e + 1)));
  }

  // Tick labels that name the value their gridline is drawn at.
  //
  // uPlot hands `values` the increment it settled on, and the only way a
  // label can be wrong is to be written to fewer places than that increment
  // needs. Pinning a precision instead is what produces a ruler that lies,
  // and the tighter spacing below makes that reachable on ordinary data
  // rather than only in theory. Both measured in Chromium at 375px against
  // the live database on 2026-11-06, at the card's real 83px of plot height:
  //
  //   the watts axis of an IDLE head. `overlayScaleRange` answers [0, 1] for
  //   a head that metered no energy -- a real reading, so the axis is drawn.
  //   At a 20px minimum uPlot fits a 0.25 W increment, and `toFixed(0)` then
  //   prints the five gridlines 0 / 0.25 / 0.5 / 0.75 / 1 as
  //   `0 0 1 1 1`: three labels naming a value their line is not at.
  //
  //   the rainfall axis at a 0.006 in daily maximum, which is present in the
  //   30-day record. uPlot's own default formatter caps at three decimals,
  //   so the 0.0025 in increment prints `0 / 0.003 / 0.005` -- and this one
  //   happens at uPlot's WIDER default spacing, which is where this card has
  //   always been. The lie is older than the spacing change and is not
  //   caused by it.
  //
  // So `minDigits` is a floor and never a ceiling: pressure keeps reading
  // `29.0` rather than `29` at its usual 1-unit increment, and gains a place
  // if an increment ever needs one.
  function tickValues(minDigits, signed) {
    return (u, splits, axisIdx, foundSpace, foundIncr) => {
      const places = Math.max(minDigits, decimalsOf(foundIncr));
      return splits.map((v) => {
        if (!signed) return v.toFixed(places);
        if (v > 0) return "+" + v.toFixed(places);
        if (v < 0) return "−" + Math.abs(v).toFixed(places);
        return (0).toFixed(places);
      });
    };
  }

  // The same style plus the tick spacing, for a Y axis ONLY. The x axis keeps
  // uPlot's own default of 50, which is a different number for a different
  // reason: an x label here is a timestamp ("12am", "11/6/26") and is several
  // times wider than a two-digit temperature, so 20px between them would
  // overlap the labels rather than reveal them. Every axis on this page is
  // built from one of these two, and which one is the claim about whether the
  // labels are short.
  function yAxisStyle() {
    return { ...axisStyle(), space: AXIS_TICK_SPACE_PX };
  }

  // Does a trace have any reading at all? Gates the axis below. `!= null`
  // catches both null and undefined; the server ships null for a stale or
  // undatable reading and never NaN.
  function hasReading(trace) {
    return Array.isArray(trace) && trace.some((v) => v != null);
  }

  // The hover value for one overlay: the card's own unit and precision, read
  // from `METRICS`, because that is exactly what an overlay on a metric card
  // now is. The variant that read a scaled overlay's own `unit`/`digits` went
  // with the draw it was written for (#139, removed in #156).
  function overlayFormatter(meta) {
    return (u, v) =>
      v == null ? "–" : v.toFixed(meta.digits) + (meta.unit ? " " + meta.unit : "");
  }

  function makePlot(card, metric, series, payload, peak) {
    const meta = METRICS[metric];
    const color = cssVar(`--series-${metric}`);
    const plotEl = card.querySelector(".plot");
    plotEl.innerHTML = "";

    // #109, and since #156 two cards do this: the outdoor, basement and
    // bedroom temperatures ride the temp card, and the basement's and both
    // heads' humidity ride the humidity card. Dispatched on `data-overlay`,
    // not on the metric name, because the CSS reserves each card's extra
    // legend rows from the same attribute — one marker, so the entries and the
    // space for them cannot disagree.
    //
    // The server ships each trace already on this card's own `series.t` (see
    // `web._outdoor_temp_on_grid` and its siblings): uPlot takes one x array
    // per chart. Nothing here resamples, interpolates or holds anything — that
    // is a decision about what a stale reading means, and it belongs in Python
    // where it is tested.
    const keys = overlayKeys(card);
    const overlays = (CARD_OVERLAYS[metric] || []).filter(
      (o) => keys.includes(o.key) && Array.isArray(payload[o.payload])
    );

    // Server stamps the alert ceiling on the card when the metric has one in
    // spikes.METRICS. Missing → no reference line for this chart.
    const ceilingRaw = card.dataset.ceiling;
    const ceiling = ceilingRaw ? Number(ceilingRaw) : null;
    const plugins = [
      eventWashPlugin(metric),
      sunMoonMarkersPlugin(),
      touchCursorPlugin(),
    ];
    if (ceiling != null && Number.isFinite(ceiling)) {
      plugins.push(ceilingLinePlugin(ceiling));
    }

    // Overlay columns appended in the same order their series are pushed onto
    // `seriesConfig` below: uPlot pairs `data[i]` with `series[i]`.
    const data = [
      series.t,
      series.min,
      series.max,
      series.avg,
      ...overlays.map((o) => payload[o.payload]),
    ];
    const seriesConfig = [
      // Year-free hover timestamp: the full default ("2026-07-11 10:50am")
      // wraps the legend row in a card this narrow, and the row growing to
      // two lines shifts every chart below it.
      { value: "{M}/{D} {h}:{mm}{aa}" },
      { label: "low", stroke: null, points: { show: false } },
      { label: "high", stroke: null, points: { show: false } },
      {
        label: "avg",
        stroke: color,
        width: 2,
        points: { show: false },
        spanGaps: false,
      },
    ];
    const scales = { x: { time: true } };
    const axes = [axisStyle(), { ...yAxisStyle(), size: 52 }];
    for (const overlay of overlays) {
      seriesConfig.push({
        label: overlay.label,
        stroke: cssVar(overlay.colorVar),
        width: 1.5,
        // No `scale:`, and its absence is the claim: every overlay on a metric
        // card is that card's own quantity in that card's own unit, so it is
        // drawn against the card's own ruler. A literal here would apply to
        // every overlay the loop draws, which is the #109 regression under a
        // new spelling, and a per-entry one would be a second unit on a shared
        // AXIS -- the thing that was never the fix. A card that genuinely
        // carries two quantities declares the second in its own factory; see
        // `makeRoomPlot` and `makeOutdoorPlot`.
        value: overlayFormatter(meta),
        points: { show: false },
        // The server nulls the trace once the last observation goes stale, so
        // a dead poller has to render as a break. Spanned,
        // it would render as a flat line instead — a wrong answer, not a
        // missing one.
        spanGaps: false,
      });
    }

    const plot = new uPlot(
      {
        width: plotEl.clientWidth || 320,
        height: 150,
        cursor: { sync: { key: sync.key }, points: { size: 7 } },
        legend: { live: true },
        scales,
        bands: [{ series: [2, 1], fill: hexToRgba(color, 0.14) }],
        series: seriesConfig,
        axes,
        plugins,
      },
      data,
      plotEl
    );
    state.plots.push(plot);

    // Header: name, unit, colored dot, latest value.
    card.querySelector(".name").textContent = meta.name;
    card.querySelector(".unit").textContent = meta.unit;
    card.querySelector(".dot").style.background = color;
    const latest = [...series.avg].reverse().find((v) => v != null);
    let nowText = fmt(latest, meta.digits) + (meta.unit ? " " + meta.unit : "");
    // Before the overlay suffix, so this card's own two numbers stay adjacent.
    nowText += peakSuffix(peak, meta.digits);
    for (const overlay of overlays.filter((o) => o.prefix)) {
      const latestOverlay = [...payload[overlay.payload]]
        .reverse()
        .find((v) => v != null);
      // Prefixed rather than bare: two numbers in the same unit side by side
      // is exactly the header that reads as a range.
      nowText +=
        " · " + overlay.prefix + " " + fmt(latestOverlay, meta.digits) +
        (meta.unit ? " " + meta.unit : "");
    }
    card.querySelector(".now").textContent = nowText;
  }

  function renderEvents() {
    const box = document.getElementById("events-body");
    if (!state.events.length) {
      box.innerHTML = '<div class="empty">No alert events in this range. 🎉</div>';
      return;
    }
    const rows = state.events
      .slice()
      .reverse()
      .map((ev) => {
        const opened = new Date(ev.opened_at * 1000).toLocaleString();
        const closed = ev.closed_at
          ? new Date(ev.closed_at * 1000).toLocaleString()
          : "open";
        const meta = METRICS[ev.metric];
        // `/api/events` applies no metric filter, so both health events reach
        // this table. Falling through to "Device" labelled an outdoor poller
        // outage as the indoor Element (#94).
        const label = meta ? meta.name : NON_METRIC_LABELS[ev.metric] || "Device";
        const peak = ev.peak_value == null ? "–" : ev.peak_value;
        return `<tr>
          <td>${label}</td>
          <td><span class="badge ${ev.tier}">${ev.tier}</span></td>
          <td>${opened}</td>
          <td>${closed}</td>
          <td>${peak}</td>
        </tr>`;
      })
      .join("");
    box.innerHTML = `<table>
      <thead><tr><th>Metric</th><th>Tier</th><th>Opened</th><th>Closed</th><th>Peak</th></tr></thead>
      <tbody>${rows}</tbody></table>`;
  }

  // Latest non-null pressure (uses the min series) and the direction of change
  // over the last 3 hours. Returns {value, arrow} or null if no signal.
  function pressureSummary(series) {
    if (!series || !series.t || !series.min) return null;
    let latestIdx = -1;
    for (let i = series.min.length - 1; i >= 0; i--) {
      if (series.min[i] != null) {
        latestIdx = i;
        break;
      }
    }
    if (latestIdx < 0) return null;
    const latestT = series.t[latestIdx];
    const latestV = series.min[latestIdx];
    const windowStart = latestT - PRESSURE_TREND_WINDOW_SECONDS;
    let earlyV = null;
    for (let i = 0; i <= latestIdx; i++) {
      if (series.min[i] != null && series.t[i] >= windowStart) {
        earlyV = series.min[i];
        break;
      }
    }
    let arrow = "";
    if (earlyV != null) {
      const delta = latestV - earlyV;
      if (delta < -PRESSURE_TREND_THRESHOLD_INHG) arrow = "↓";
      else if (delta > PRESSURE_TREND_THRESHOLD_INHG) arrow = "↑";
      else arrow = "→";
    }
    return { value: latestV, arrow };
  }

  function makeOutdoorPlot(card, metric, series, allMetrics) {
    const meta = OUTDOOR_METRICS[metric];
    const color = cssVar(meta.colorVar);
    const plotEl = card.querySelector(".plot");
    plotEl.innerHTML = "";

    // Pressure overlays onto the precipitation chart (#42) — one card carries
    // the storm-signal glance: rain accumulation + pressure trace + trend
    // arrow. The pressure series is min-per-bucket (the trough matters more
    // than the average for a front-moving-in signal).
    // `data-overlay`, not the metric name: the CSS reserves this card's third
    // legend row from the same attribute (#109), so a card that loses the
    // marker loses the fifth entry and the space for it together rather than
    // drawing one into a box sized for four.
    const overlayPressure =
      overlayKeys(card).includes("pressure") && allMetrics && allMetrics.pressure;
    const pressureSeries = overlayPressure ? allMetrics.pressure : null;
    const pressureColor = overlayPressure
      ? cssVar(OUTDOOR_METRICS.pressure.colorVar)
      : null;

    const data = overlayPressure
      ? [series.t, series.min, series.max, series.avg, pressureSeries.min]
      : [series.t, series.min, series.max, series.avg];
    const seriesConfig = [
      { value: "{M}/{D} {h}:{mm}{aa}" },
      { label: "low", stroke: null, points: { show: false } },
      { label: "high", stroke: null, points: { show: false } },
      {
        label: "avg",
        stroke: color,
        width: 2,
        points: { show: false },
        spanGaps: false,
      },
    ];
    const scales = { x: { time: true } };
    // Rainfall is the finest-grained quantity on the page -- hundredths of
    // an inch -- so it is the axis whose labels most need their increment's
    // precision rather than a pinned one. `tickValues(0)` gives it that:
    // measured on the live database, a 0.006 in daily maximum draws ticks at
    // 0.002 in and labels them `0.000 / 0.002 / 0.004 / 0.006` where uPlot's
    // own formatter, capped at three places, had been printing a 0.0025 in
    // increment as `0.003`.
    const axes = [
      axisStyle(),
      { ...yAxisStyle(), size: 52, values: tickValues(0) },
    ];
    if (overlayPressure) {
      seriesConfig.push({
        label: "Pressure",
        stroke: pressureColor,
        width: 1.5,
        scale: "pressure",
        value: (u, v) => (v == null ? "–" : v.toFixed(2) + " inHg"),
        points: { show: false },
        spanGaps: false,
      });
      scales.pressure = {
        range: [PRESSURE_SCALE_MIN_INHG, PRESSURE_SCALE_MAX_INHG],
      };
      axes.push({
        ...yAxisStyle(),
        side: 1,
        scale: "pressure",
        size: 44,
        values: tickValues(1),
      });
    }
    const plot = new uPlot(
      {
        width: plotEl.clientWidth || 320,
        height: 150,
        cursor: { sync: { key: sync.key }, points: { size: 7 } },
        legend: { live: true },
        scales,
        bands: [{ series: [2, 1], fill: hexToRgba(color, 0.14) }],
        series: seriesConfig,
        axes,
        plugins: [sunMoonMarkersPlugin(), touchCursorPlugin()],
      },
      data,
      plotEl
    );
    state.plots.push(plot);
    card.querySelector(".name").textContent = meta.name;
    card.querySelector(".unit").textContent = meta.unit;
    card.querySelector(".dot").style.background = color;
    const latest = [...series.avg].reverse().find((v) => v != null);
    let nowText = fmt(latest, meta.digits) + (meta.unit ? " " + meta.unit : "");
    // Deliberately NO peak on this card, and it is a layout fact rather than a
    // preference (#116). This is the composite storm-signal card: its header
    // already carries two numbers of two different quantities (rain
    // accumulation and the pressure trace's latest + trend arrow, #42), under
    // the longest card name on the page. Measured at 1440px, a third segment
    // wrapped `.card h2` onto a second line, which grows this card taller than
    // its row-mates -- the same "a populated row is taller than an idle one"
    // shift `--legend-rows` exists to prevent, one element up. The peak is a
    // metric-card feature; `test_the_range_peak_is_rendered_on_the_metric_
    // cards_and_only_there` is what makes a third chart factory decide rather
    // than inherit.
    if (overlayPressure) {
      const summary = pressureSummary(pressureSeries);
      if (summary != null) {
        nowText +=
          " · " + fmt(summary.value, 2) + " inHg " + summary.arrow;
      }
    }
    card.querySelector(".now").textContent = nowText;
  }

  // ---------------------------------------------------------------------
  // Power & Solar card (Option A, #179): one shared linear ruler across
  // Solar (+ above zero) and stacked Great room + Bedroom mini splits
  // (− below zero). Diverging 5-min watts on Today; diverging daily kWh bars
  // with net-balance markers and partial-coverage hatching on 7d / 30d.
  // ---------------------------------------------------------------------

  const DIVERGING_HEADROOM = 1.1;
  const DIVERGING_EMPTY_SIDE = 0.08;
  const HALF_DAY_SECONDS = 12 * 3600;

  function divergingScaleRange(u, min, max) {
    let hi = max != null && max > 0 ? max * DIVERGING_HEADROOM : 0;
    let lo = min != null && min < 0 ? min * DIVERGING_HEADROOM : 0;
    if (hi === 0 && lo === 0) return [-1, 1];
    if (hi === 0) hi = Math.abs(lo) * DIVERGING_EMPTY_SIDE;
    if (lo === 0) lo = -hi * DIVERGING_EMPTY_SIDE;
    return [lo, hi];
  }

  // Crisp horizon line at y = 0 separating +Solar above from −Mini splits below.
  function zeroLinePlugin() {
    return {
      hooks: {
        draw: (u) => {
          if (u.scales.y.min == null || u.scales.y.max == null) return;
          if (0 < u.scales.y.min || 0 > u.scales.y.max) return;
          const ctx = u.ctx;
          const y = Math.round(u.valToPos(0, "y", true)) + 0.5;
          ctx.save();
          ctx.beginPath();
          ctx.rect(u.bbox.left, u.bbox.top, u.bbox.width, u.bbox.height);
          ctx.clip();
          ctx.strokeStyle = cssVar("--axis") || "#c3c2b7";
          ctx.lineWidth = 1;
          ctx.beginPath();
          ctx.moveTo(u.bbox.left, y);
          ctx.lineTo(u.bbox.left + u.bbox.width, y);
          ctx.stroke();
          ctx.restore();
        },
      },
    };
  }

  // Fill the stacked Bedroom band between Dining's bottom (or 0 if Dining is
  // null) and the combined bottom, respecting gaps cleanly so a missing sample
  // never bridges across an outage.
  function bedroomStackFillPlugin(t, diningRaw, bedroomRaw, color) {
    return {
      hooks: {
        draw: (u) => {
          const ctx = u.ctx;
          ctx.save();
          ctx.beginPath();
          ctx.rect(u.bbox.left, u.bbox.top, u.bbox.width, u.bbox.height);
          ctx.clip();
          ctx.fillStyle = hexToRgba(color, 0.28);
          let i = 0;
          while (i < t.length) {
            while (i < t.length && bedroomRaw[i] == null) i++;
            const start = i;
            while (i < t.length && bedroomRaw[i] != null) i++;
            const end = i - 1;
            if (end > start) {
              ctx.beginPath();
              for (let j = start; j <= end; j++) {
                const x = u.valToPos(t[j], "x", true);
                const topVal = -(diningRaw[j] || 0);
                const y = u.valToPos(topVal, "y", true);
                if (j === start) ctx.moveTo(x, y);
                else ctx.lineTo(x, y);
              }
              for (let j = end; j >= start; j--) {
                const x = u.valToPos(t[j], "x", true);
                const botVal = -((diningRaw[j] || 0) + bedroomRaw[j]);
                ctx.lineTo(x, u.valToPos(botVal, "y", true));
              }
              ctx.closePath();
              ctx.fill();
            }
          }
          ctx.restore();
        },
      },
    };
  }

  function drawPartialHatch(ctx, left, top, width, height, strokeColor) {
    ctx.save();
    ctx.beginPath();
    ctx.rect(left, top, width, height);
    ctx.clip();
    ctx.strokeStyle = hexToRgba(strokeColor, 0.55);
    ctx.lineWidth = 1;
    const step = 6;
    for (let offset = -height; offset < width + height; offset += step) {
      ctx.beginPath();
      ctx.moveTo(left + offset, top + height);
      ctx.lineTo(left + offset + height, top);
      ctx.stroke();
    }
    ctx.restore();
  }

  // Diverging daily kWh columns for 7d and 30d: +Solar above zero (hatched
  // when coverage is partial), −Dining and −Bedroom stacked below zero, and a
  // net-balance marker dot where both sides exist.
  function divergingBarsPlugin(payload, colors) {
    return {
      hooks: {
        draw: (u) => {
          const t = payload.t;
          if (!t || !t.length) return;
          const ctx = u.ctx;
          let stepPx = u.bbox.width * 0.4;
          if (t.length >= 2) {
            stepPx = Math.abs(
              u.valToPos(t[1], "x", true) - u.valToPos(t[0], "x", true)
            );
          }
          const barW = Math.max(4, Math.min(28, stepPx * 0.72));
          const halfW = barW / 2;
          const y0 = u.valToPos(0, "y", true);
          const ink = cssVar("--ink-1") || "#0b0b0b";
          const surface = cssVar("--surface-1") || "#fcfcfb";

          ctx.save();
          ctx.beginPath();
          ctx.rect(u.bbox.left, u.bbox.top, u.bbox.width, u.bbox.height);
          ctx.clip();

          for (let i = 0; i < t.length; i++) {
            const x = u.valToPos(t[i], "x", true);
            const left = x - halfW;
            const sVal = payload.solar_kwh[i];
            if (sVal != null) {
              const yTop = u.valToPos(sVal, "y", true);
              const h = Math.max(1, y0 - yTop);
              const isPartial = Boolean(payload.solar_partial && payload.solar_partial[i]);
              ctx.fillStyle = hexToRgba(colors.solar, isPartial ? 0.16 : 0.45);
              ctx.fillRect(left, yTop, barW, h);
              if (isPartial) {
                drawPartialHatch(ctx, left, yTop, barW, h, colors.solar);
              }
              ctx.save();
              ctx.strokeStyle = colors.solar;
              ctx.lineWidth = 1;
              if (isPartial) ctx.setLineDash([3, 2]);
              ctx.strokeRect(left + 0.5, yTop + 0.5, Math.max(0, barW - 1), Math.max(0, h - 1));
              ctx.restore();
            }

            const dVal = payload.dining_kwh[i];
            let belowBase = 0;
            if (dVal != null) {
              const yBot = u.valToPos(-dVal, "y", true);
              const h = Math.max(1, yBot - y0);
              ctx.fillStyle = hexToRgba(colors.dining, 0.55);
              ctx.fillRect(left, y0, barW, h);
              ctx.strokeStyle = colors.dining;
              ctx.lineWidth = 1;
              ctx.strokeRect(left + 0.5, y0 + 0.5, Math.max(0, barW - 1), Math.max(0, h - 1));
              belowBase = dVal;
            }

            const bVal = payload.bedroom_kwh[i];
            if (bVal != null) {
              const yStart = u.valToPos(-belowBase, "y", true);
              const yEnd = u.valToPos(-(belowBase + bVal), "y", true);
              const h = Math.max(1, yEnd - yStart);
              ctx.fillStyle = hexToRgba(colors.bedroom, 0.55);
              ctx.fillRect(left, yStart, barW, h);
              ctx.strokeStyle = colors.bedroom;
              ctx.lineWidth = 1;
              ctx.strokeRect(left + 0.5, yStart + 0.5, Math.max(0, barW - 1), Math.max(0, h - 1));
            }

            const net = payload.net_kwh[i];
            if (net != null) {
              const yNet = u.valToPos(net, "y", true);
              ctx.beginPath();
              ctx.arc(x, yNet, 3.5, 0, Math.PI * 2);
              ctx.fillStyle = ink;
              ctx.fill();
              ctx.lineWidth = 1.5;
              ctx.strokeStyle = surface;
              ctx.stroke();
            }
          }
          ctx.restore();
        },
      },
    };
  }

  function powerHeaderNow(payload) {
    const s = payload.summary;
    if (payload.mode === "watts") {
      const solarNow = latestOf(payload.solar_w);
      const dNow = latestOf(payload.dining_w);
      const bNow = latestOf(payload.bedroom_w);
      const hasHvac = dNow != null || bNow != null;
      const parts = [];
      if (solarNow != null) parts.push("Solar " + fmt(solarNow, 0) + " W");
      if (hasHvac) parts.push("HVAC " + fmt((dNow || 0) + (bNow || 0), 0) + " W");
      return parts.length ? parts.join(" · ") : "–";
    }
    if (s.solar_kwh != null && s.minisplit_kwh != null) {
      const net = s.solar_kwh - s.minisplit_kwh;
      const sign = net > 0 ? "+" : net < 0 ? "−" : "";
      return "Net " + sign + fmt(Math.abs(net), 1) + " kWh";
    }
    if (s.minisplit_kwh != null) return fmt(s.minisplit_kwh, 1) + " kWh HVAC";
    if (s.solar_kwh != null) return fmt(s.solar_kwh, 1) + " kWh solar";
    return "–";
  }

  function powerPhysicalNote(summary, label) {
    const hasMs = summary.minisplit_windows > 0 && summary.minisplit_kwh != null;
    const hasSolar = summary.solar_samples > 0 && summary.solar_kwh != null;
    if (!hasMs && !hasSolar) {
      return label + ": no metered mini split or solar readings yet";
    }
    const parts = [];
    if (hasMs) {
      const split = [];
      if (summary.dining_kwh != null) {
        split.push("Great room " + fmt(summary.dining_kwh, 1));
      }
      if (summary.bedroom_kwh != null) {
        split.push("Bedroom " + fmt(summary.bedroom_kwh, 1));
      }
      parts.push(
        "Mini splits " + fmt(summary.minisplit_kwh, 1) + " kWh" +
        (split.length ? " (" + split.join(" · ") + ")" : "")
      );
    } else {
      parts.push("Mini splits: no metered draw");
    }
    if (hasSolar) {
      let solarText = "Solar " + fmt(summary.solar_kwh, 1) + " kWh";
      if (summary.offset_pct != null) {
        solarText += " (up to " + fmt(summary.offset_pct, 0) + "% offset)";
      }
      if (summary.solar_partial_days > 0 || summary.solar_missing_days > 0) {
        solarText += " · partial solar";
      }
      parts.push(solarText);
    } else {
      parts.push("Solar: no readings yet");
    }
    return label + ": " + parts.join(" · ");
  }

  function powerDollarNote(summary) {
    const hasMs = summary.minisplit_windows > 0 && summary.gross_cost_usd != null;
    const hasSolar = summary.solar_samples > 0 && summary.solar_credit_low_usd != null;
    const rate = "$" + fmt(summary.rate_usd_per_kwh, 4) + "/kWh";
    const split =
      "$" + fmt(summary.supply_usd_per_kwh, 4) + " supply + $" +
      fmt(summary.delivery_usd_per_kwh, 4) + " delivery";
    if (hasMs && hasSolar) {
      return (
        "Gross ≈ $" + fmt(summary.gross_cost_usd, 2) + " at " + rate +
        " all-in · Solar credit ≈ $" + fmt(summary.solar_credit_low_usd, 2) +
        "–$" + fmt(summary.solar_credit_high_usd, 2) + " (winter net-import)"
      );
    }
    if (hasMs) {
      return "Gross ≈ $" + fmt(summary.gross_cost_usd, 2) + " at " + rate + " all-in (" + split + ")";
    }
    if (hasSolar) {
      return (
        "Solar credit ≈ $" + fmt(summary.solar_credit_low_usd, 2) +
        "–$" + fmt(summary.solar_credit_high_usd, 2) +
        " (winter net-import at $" + fmt(summary.solar_credit_low_rate, 4) +
        "–$" + fmt(summary.solar_credit_high_rate, 4) + "/kWh)"
      );
    }
    return "Rate R all-in marginal: " + rate + " (" + split + ")";
  }

  function buildPowerWattsSpec(payload, colors) {
    const diningNeg = payload.dining_w.map((v) => (v == null ? null : -v));
    const bedroomStacked = payload.bedroom_w.map((v, i) =>
      v == null ? null : -((payload.dining_w[i] || 0) + v)
    );
    const data = [payload.t, payload.solar_w, diningNeg, bedroomStacked];
    const seriesConfig = [
      { value: "{M}/{D} {h}:{mm}{aa}" },
      {
        label: "Solar",
        stroke: colors.solar,
        fill: hexToRgba(colors.solar, 0.22),
        fillTo: () => 0,
        width: 2,
        value: (u, v) => (v == null ? "–" : fmt(v, 0) + " W"),
        points: { show: false },
        spanGaps: false,
      },
      {
        label: "Great room",
        stroke: colors.dining,
        fill: hexToRgba(colors.dining, 0.25),
        fillTo: () => 0,
        width: 1.5,
        value: (u, v, si, idx) => {
          const raw = idx == null ? null : payload.dining_w[idx];
          return raw == null ? "–" : fmt(raw, 0) + " W";
        },
        points: { show: false },
        spanGaps: false,
      },
      {
        label: "Bedroom",
        stroke: colors.bedroom,
        width: 1.5,
        value: (u, v, si, idx) => {
          const raw = idx == null ? null : payload.bedroom_w[idx];
          return raw == null ? "–" : fmt(raw, 0) + " W";
        },
        points: { show: false },
        spanGaps: false,
      },
    ];
    const scales = {
      x: { time: true },
      y: { range: divergingScaleRange },
    };
    const plugins = [
      bedroomStackFillPlugin(payload.t, payload.dining_w, payload.bedroom_w, colors.bedroom),
      zeroLinePlugin(),
      sunMoonMarkersPlugin(),
    ];
    return { data, seriesConfig, scales, plugins, unitLabel: "W" };
  }

  function buildPowerDailySpec(payload, colors) {
    const diningNeg = payload.dining_kwh.map((v) => (v == null ? null : -v));
    const bedroomStacked = payload.bedroom_kwh.map((v, i) =>
      v == null ? null : -((payload.dining_kwh[i] || 0) + v)
    );
    const data = [payload.t, payload.solar_kwh, diningNeg, bedroomStacked, payload.net_kwh];
    const noPath = () => null;
    const seriesConfig = [
      { value: "{M}/{D}" },
      {
        label: "Solar",
        stroke: colors.solar,
        paths: noPath,
        points: { show: false },
        value: (u, v, si, idx) => {
          if (v == null) return "–";
          const partial =
            idx != null && payload.solar_partial && payload.solar_partial[idx];
          return fmt(v, 1) + " kWh" + (partial ? " (partial)" : "");
        },
      },
      {
        label: "Great room",
        stroke: colors.dining,
        paths: noPath,
        points: { show: false },
        value: (u, v, si, idx) => {
          const raw = idx == null ? null : payload.dining_kwh[idx];
          return raw == null ? "–" : fmt(raw, 1) + " kWh";
        },
      },
      {
        label: "Bedroom",
        stroke: colors.bedroom,
        paths: noPath,
        points: { show: false },
        value: (u, v, si, idx) => {
          const raw = idx == null ? null : payload.bedroom_kwh[idx];
          return raw == null ? "–" : fmt(raw, 1) + " kWh";
        },
      },
      {
        label: "Net",
        stroke: cssVar("--ink-1") || "#0b0b0b",
        paths: noPath,
        points: { show: false },
        value: (u, v) => {
          if (v == null) return "–";
          const sign = v > 0 ? "+" : v < 0 ? "−" : "";
          return sign + fmt(Math.abs(v), 1) + " kWh";
        },
      },
    ];
    const t = payload.t;
    const xRange =
      t && t.length
        ? [t[0] - HALF_DAY_SECONDS, t[t.length - 1] + HALF_DAY_SECONDS]
        : [0, 1];
    const scales = {
      x: { time: true, range: xRange },
      y: { range: divergingScaleRange },
    };
    const plugins = [divergingBarsPlugin(payload, colors), zeroLinePlugin()];
    return { data, seriesConfig, scales, plugins, unitLabel: "kWh/day" };
  }

  function makePowerPlot(card, payload) {
    const plotEl = card.querySelector(".plot");
    plotEl.innerHTML = "";
    const colors = {
      solar: cssVar("--series-solar"),
      dining: cssVar("--series-dining-head"),
      bedroom: cssVar("--series-bedroom-head"),
    };
    const spec =
      payload.mode === "watts"
        ? buildPowerWattsSpec(payload, colors)
        : buildPowerDailySpec(payload, colors);
    const axes = [
      axisStyle(),
      { ...yAxisStyle(), size: 54, values: tickValues(0, true) },
    ];
    const plot = new uPlot(
      {
        width: plotEl.clientWidth || 320,
        height: 165,
        cursor: { sync: { key: sync.key }, points: { size: 7 } },
        legend: { live: true },
        scales: spec.scales,
        series: spec.seriesConfig,
        axes,
        plugins: [...spec.plugins, touchCursorPlugin()],
      },
      spec.data,
      plotEl
    );
    state.plots.push(plot);
    card.querySelector(".name").textContent = "Power & Solar";
    card.querySelector(".unit").textContent = spec.unitLabel;
    card.querySelector(".dot").style.background = colors.solar;
    card.querySelector(".now").textContent = powerHeaderNow(payload);
    card.querySelector(".power-physical").textContent = powerPhysicalNote(
      payload.summary,
      rangeLabel()
    );
    card.querySelector(".power-dollars").textContent = powerDollarNote(
      payload.summary
    );
  }


  // ---------------------------------------------------------------------
  // The humidity view (#161): the main zone against its target, and one dew
  // point per place. Both cards are drawn from `/api/humidity`.
  // ---------------------------------------------------------------------

  // What each shading span is painted with. Two reasons, two colours, and
  // both are colours this palette already has: `off` is the device grey the
  // events table uses for a transport fact, `dry` is the ceiling red, because
  // an empty reservoir is the one of the two a reader can do something about.
  //
  // Washes, not strokes, so the dE76 sweep that chose the line colours does
  // not apply -- and the colour is never the only carrier: the card's own
  // sentence and the legend name what happened.
  const SPAN_COLORS = { off: "--event-device", dry: "--event-ceiling" };
  const SPAN_ALPHA = 0.14;

  // Wash the humidifier's off / out-of-water spans onto a chart. The sibling
  // of `eventWashPlugin`, and deliberately a second function rather than a
  // generalised one: that one reads `state.events` and filters by metric,
  // this one is handed the spans it draws, and merging them would mean a
  // parameter that selects which of two unrelated sources to read.
  function spanWashPlugin(spans) {
    return {
      hooks: {
        drawClear: (u) => {
          if (!spans || !spans.length) return;
          const ctx = u.ctx;
          ctx.save();
          ctx.beginPath();
          ctx.rect(u.bbox.left, u.bbox.top, u.bbox.width, u.bbox.height);
          ctx.clip();
          for (const span of spans) {
            const color = cssVar(SPAN_COLORS[span.reason] || "--event-device");
            const x0 = u.valToPos(span.start, "x", true);
            const x1 = u.valToPos(span.end, "x", true);
            ctx.fillStyle = hexToRgba(color, SPAN_ALPHA);
            ctx.fillRect(x0, u.bbox.top, Math.max(x1 - x0, 2), u.bbox.height);
          }
          ctx.restore();
        },
      },
    };
  }

  // The dew point card's places, read back out of the markup the server
  // rendered them into (`web.DEWPOINT_PLACES`, derived from
  // `awair.feeds.FEEDS`). The same rule the range buttons follow: the server
  // owns the list, the DOM carries it, and this file holds no copy that
  // could fall out of step -- so a seventh feed draws a seventh line with no
  // edit here.
  function dewPointPlaces(card) {
    return [...card.querySelectorAll(".place")].map((el) => ({
      key: el.dataset.place,
      label: el.dataset.label,
      colorVar: el.dataset.color,
    }));
  }

  // One chart factory for both humidity-view cards. `lines` is resolved by
  // each card's own wrapper below -- from the DOM for the dew point card,
  // from the payload for the main zone card -- because that is the only thing
  // the two differ in beyond their labels and their plugins.
  //
  // A `lines` entry's `trace` is the ARRAY, where `ROOM_CARDS` uses the same
  // word for a key to look up on its payload. The difference is not
  // carelessness: those two cards each read one object whose keys are their
  // traces, and these two read several blocks of one payload (`dew_points`
  // keyed by feed, `main_zone`'s four series), so there is no single object
  // for a key to index into. Resolving before the factory is also what lets
  // the dew point card's lines come from the DOM at all.
  //
  // Every line shares the card's one y axis, and both cards earn that: a dew
  // point in degrees and a dew point in degrees, a humidity in percent and a
  // target in percent. Nothing here declares a `scale`, which is the same
  // claim the metric cards' overlay loop makes by the same absence.
  function makeTracePlot(card, config) {
    const plotEl = card.querySelector(".plot");
    plotEl.innerHTML = "";
    const data = [config.t];
    const seriesConfig = [{ value: "{M}/{D} {h}:{mm}{aa}" }];
    for (const line of config.lines) {
      seriesConfig.push({
        label: line.label,
        stroke: cssVar(line.colorVar),
        width: line.width || 1.5,
        ...(line.dash ? { dash: line.dash } : {}),
        value: (u, v) => (v == null ? "–" : v.toFixed(1) + " " + config.unit),
        points: { show: false },
        // The server nulls a trace once its source's last observation goes
        // stale and never holds one across a gap, so a dead feed has to draw
        // as a break. Spanned, it would draw as a straight line between two
        // observations hours apart -- a wrong answer rather than a missing
        // one.
        spanGaps: false,
      });
      data.push(line.trace);
    }
    const plot = new uPlot(
      {
        width: plotEl.clientWidth || 320,
        height: 150,
        cursor: { sync: { key: sync.key }, points: { size: 7 } },
        legend: { live: true },
        scales: { x: { time: true } },
        series: seriesConfig,
        axes: [axisStyle(), { ...yAxisStyle(), size: 52 }],
        plugins: [sunMoonMarkersPlugin(), touchCursorPlugin(), ...(config.plugins || [])],
      },
      data,
      plotEl
    );
    state.plots.push(plot);
    card.querySelector(".name").textContent = config.name;
    card.querySelector(".unit").textContent = config.unit;
    card.querySelector(".dot").style.background = cssVar(config.dotVar);
    card.querySelector(".now").textContent = config.now;
    return plot;
  }

  // The newest drawn value of a trace. Same shape as the room cards' own
  // `latestOf`: the server has already nulled whatever must not be read as
  // current, so "last non-null" is the newest value there is.
  function latestOf(trace) {
    return Array.isArray(trace)
      ? [...trace].reverse().find((v) => v != null)
      : null;
  }

  // One dew point per place: the card that makes a warm room comparable with
  // a cool one. Relative humidity cannot be compared across temperatures --
  // the stove drops the great room's reading by heating the air, with no
  // water having left the room -- and a dew point can, because it moves with
  // the moisture and stays put with the heat.
  //
  // No peak and no "now" number for one chosen place: six places on one axis
  // have no single current value, and picking one for the header would be
  // picking a favourite. The three that share a room are printed on the Main
  // zone card's own line instead, where the comparison is the point.
  function makeDewPointPlot(card, payload) {
    makeTracePlot(card, {
      name: "Dew point",
      unit: payload.temp_unit_symbol,
      dotVar: "--series-temp",
      t: payload.t,
      now: "",
      lines: dewPointPlaces(card).map((place) => ({
        label: place.label,
        colorVar: place.colorVar,
        trace: payload.dew_points[place.key],
      })),
    });
  }

  // The main zone card: the great room's humidity, the two other sensors in
  // that room, and the target the house is being held to.
  //
  // The zone sensor's colour comes from the payload, not from this file: it
  // follows `AWAIR_MAIN_ZONE_FEED`, so pointing that at the humidifier moves
  // the colour with it rather than drawing two lines in one colour.
  function makeMainZonePlot(card, payload) {
    const zone = payload.main_zone;
    const plot = makeTracePlot(card, {
      name: "Main zone humidity",
      unit: "%",
      dotVar: zone.color_var,
      t: payload.t,
      now:
        fmt(latestOf(zone.humid), 1) + " %" +
        " · target " + fmt(latestOf(zone.target), 0) + " %",
      lines: [
        { label: zone.label, colorVar: zone.color_var, trace: zone.humid, width: 2 },
        {
          label: "Humidifier",
          colorVar: "--series-humidifier",
          trace: zone.humidifier_humid,
        },
        {
          label: "Dining",
          colorVar: "--series-dining-head",
          trace: zone.dining_humid,
        },
        {
          label: "Target",
          colorVar: "--series-humidity-target",
          trace: zone.target,
          dash: [5, 3],
        },
      ],
      plugins: [spanWashPlugin(zone.spans)],
    });
    card.querySelector(".note").textContent = zoneNote(zone, payload);
    return plot;
  }

  // The card's sentence: the three dew points side by side, and the week's
  // hours below target.
  //
  // The dew points are the comparison #161 asked for -- in one open room the
  // three should roughly agree even when the three relative humidities do
  // not, and a standing gap between them means the room is not mixing. They
  // are words rather than a second chart because three numbers are not a
  // shape.
  //
  // The hours figure is always the last seven days, whatever range button is
  // pressed, and says so for that reason: the server computes it over its own
  // fixed window (`main_zone.BELOW_TARGET_DAYS`), so a label without the
  // window would read as a figure about the visible range.
  function zoneNote(zone, payload) {
    const unit = payload.temp_unit_symbol;
    const dew = payload.dew_point_latest;
    const places = [
      [zone.label, dew[zone.name]],
      ["humidifier", dew.humidifier],
      ["dining", dew["minisplit-dining"]],
    ];
    const dewText = places
      .map(([label, value]) => label + " " + fmt(value, 1))
      .join(" · ");
    return (
      "Dew point: " + dewText + " " + unit +
      " — " + fmt(zone.hours_below_target, 1) +
      " h below target in the last " + zone.below_target_days + " days"
    );
  }

  // The room cards: one room, the mini split head that serves it, and that
  // head's metered draw (#156). The Bedroom card (scope 2026-10-31, step 4)
  // was the first of these and the Great room card is the second, built from
  // the same factory rather than a fourth one -- they differ in which traces
  // they draw, not in how a room card works.
  //
  // `trace` is a key on the payload this card is handed, which is NOT the same
  // payload for both cards:
  //
  // - `bedroom` reads `/api/bedroom-series`, the bedroom head on its own rows.
  // - `great-room` reads `/api/series`, re-shaped by `greatRoomPayload` below.
  //   The three traces that card needs are already on that payload, on one
  //   grid, converted once: the Awair's bucket average is the room line and
  //   the dining head's temperature and draw are carried onto the same stamps
  //   (`web._minisplit_on_grid`). An endpoint of its own would re-run the
  //   heaviest query on the page to publish numbers the browser already holds.
  //
  // Every `lines` entry shares the card's degree axis because they are one
  // quantity in one unit. The draw is pushed separately below, against a
  // right-hand watts axis, because it is not -- on a degree ruler a 600 W
  // trace puts every temperature on the floor.
  //
  // `header` is the card's "now" text, in order: the first segment bare, the
  // rest prefixed, because two bare numbers in one unit read as a range.
  //
  // The server has already nulled what must not be drawn -- a long-off head's
  // temperature, a stale carry -- and broken every line at a gap, so nothing
  // here decides what a stale reading means.
  const ROOM_CARDS = {
    "great-room": {
      name: "Great room",
      dotVar: "--series-temp",
      lines: [
        // The Awair's own bucket average: the same series the Temp card draws
        // as its indoor line, which is what #156 asked this card to show.
        { trace: "room", label: "Room", colorVar: "--series-temp", width: 2 },
        { trace: "head", label: "Head", colorVar: "--series-dining-head", width: 1.5 },
      ],
      header: [
        { trace: "room", digits: 1 },
        { trace: "head", prefix: "head", digits: 1 },
      ],
    },
    bedroom: {
      name: "Bedroom",
      dotVar: "--series-bedroom-head",
      lines: [
        { trace: "temp", label: "Head", colorVar: "--series-bedroom-head", width: 2 },
        { trace: "setpoint", label: "Setpoint", colorVar: "--series-bedroom-setpoint", width: 1.5, dash: [5, 3] },
        { trace: "target", label: "Target", colorVar: "--series-bedroom-target", width: 1.5, dash: [1, 3] },
      ],
      header: [
        { trace: "temp", digits: 1 },
        { trace: "setpoint", prefix: "set", digits: 0 },
      ],
    },
  };

  // The Great room card's traces, out of the `/api/series` payload the metric
  // cards are already drawn from. Field selection only: every decision about
  // bucketing, carrying and what a stale reading means was made in Python.
  //
  // `t` is the temp card's grid, which is what the dining head's two traces
  // are carried onto -- so these three columns are aligned by construction
  // rather than by this function hoping they are.
  function greatRoomPayload(payload) {
    return {
      t: payload.metrics.temp.t,
      room: payload.metrics.temp.avg,
      head: payload.minisplit_temp,
      watts: payload.minisplit_watts,
      temp_unit_symbol: payload.temp_unit_symbol,
      watts_unit: payload.minisplit_watts_unit,
      energy: payload.minisplit_energy,
    };
  }

  // The card's footer: roughly what the head on it cost to run over the range
  // the chart above is showing (#168).
  //
  // Words rather than a number in the header, for `zoneNote`'s reason: the
  // header's numbers are this instant and this one is the whole range, and
  // putting a total beside a current reading is how the two get read as the
  // same kind of thing. Hence also the period at the front -- the pressed
  // range button is at the top of a page that is several screens long on a
  // phone, so a total naming no period is a number with no denominator.
  //
  // `label` is that button's own text, read from the DOM rather than written
  // here, which is the rule #108 set for the opening range: `web.RANGE_LABELS`
  // is the one place a range is named, so renaming "7 days" moves this
  // sentence with it.
  //
  // "≈" is load-bearing and so is "rough" in the issue that asked for this.
  // The total is the energy the heads metered over their own report windows
  // and nothing else in the house, at a supply rate with no delivery charge,
  // taxes or fees on it, over the windows that were both reported AND datable.
  // It is a floor on one appliance's cost, not a bill.
  //
  // The rate is named rather than only applied, and it is read off the payload
  // rather than written here (`awair.energy.RATE_USD_PER_KWH` is the one place
  // it lives): a total quoted at a rate that has since moved is then wrong on
  // the face of the line instead of silently wrong. #170 dropped the "(rate
  // expired …)" parenthesis this line used to grow once its companion date
  // passed -- see `awair/energy.py` for why the date went with it.
  //
  // Everything numeric arrives computed (`awair.energy`): this function picks
  // a sentence and formats digits.
  function costNote(energy, label) {
    if (!energy || !energy.windows) {
      return label + ": no metered draw, so nothing to cost";
    }
    return (
      label + ": ≈ $" + fmt(energy.cost_usd, 2) + " to run · " +
      fmt(energy.kwh, 2) + " kWh at $" + fmt(energy.rate_usd_per_kwh, 4) +
      "/kWh all-in"
    );
  }

  // The pressed range button's label, e.g. "Today". Read back out of the
  // markup the server rendered from `web.RANGE_LABELS`, never written down
  // here -- same reason as `opening` above.
  function rangeLabel() {
    const pressed = document.querySelector('.ranges button[aria-pressed="true"]');
    return pressed ? pressed.textContent : "";
  }

  function makeRoomPlot(card, config, payload) {
    const plotEl = card.querySelector(".plot");
    plotEl.innerHTML = "";
    const tempUnit = payload.temp_unit_symbol;
    const seriesConfig = [{ value: "{M}/{D} {h}:{mm}{aa}" }];
    const data = [payload.t];
    for (const line of config.lines) {
      seriesConfig.push({
        label: line.label,
        stroke: cssVar(line.colorVar),
        width: line.width,
        ...(line.dash ? { dash: line.dash } : {}),
        value: (u, v) => (v == null ? "–" : v.toFixed(1) + " " + tempUnit),
        points: { show: false },
        spanGaps: false,
      });
      data.push(payload[line.trace]);
    }
    seriesConfig.push({
      label: "Draw",
      stroke: cssVar("--series-minisplit-watts"),
      width: 1.5,
      scale: "watts",
      value: (u, v) => (v == null ? "–" : v.toFixed(0) + " " + payload.watts_unit),
      points: { show: false },
      spanGaps: false,
    });
    data.push(payload.watts);
    // On the Bedroom card the server anchors `t` at both ends of the range, so
    // this auto-fits to the range the other cards show and drag-zoom still
    // works. The Great room card inherits the temp card's own grid, which
    // spans the Awair's readings, so the two cards agree about the x axis
    // without either of them being told what the range is.
    const scales = { x: { time: true } };
    const axes = [axisStyle(), { ...yAxisStyle(), size: 52 }];
    // No right-hand ruler for a trace with nothing on it. Measured against a
    // copy of the homelab database with every `delta_wh` NULLed -- which is
    // what every box ran before parsons-pulse #182 and what any box runs with
    // the bridge down -- an ungated axis renders as the literal labels `0.00`
    // through `1.00` down the right-hand edge of a temperature chart: a ruler
    // for a line that is not there. The legend entry stays in both cases,
    // which is how a dead source already renders here.
    if (hasReading(payload.watts)) {
      scales.watts = { range: overlayScaleRange };
      axes.push({
        ...yAxisStyle(),
        side: 1,
        scale: "watts",
        size: 44,
        values: tickValues(0),
      });
    }
    const plot = new uPlot(
      {
        width: plotEl.clientWidth || 320,
        height: 150,
        cursor: { sync: { key: sync.key }, points: { size: 7 } },
        legend: { live: true },
        scales,
        series: seriesConfig,
        axes,
        plugins: [sunMoonMarkersPlugin(), touchCursorPlugin()],
      },
      data,
      plotEl
    );
    state.plots.push(plot);
    card.querySelector(".name").textContent = config.name;
    card.querySelector(".unit").textContent = tempUnit;
    card.querySelector(".dot").style.background = cssVar(config.dotVar);
    // No range peak on either room card, and that is a decision rather than
    // an omission (#116): a peak head temperature answers no "how bad did it
    // get" question, and the header already carries two numbers.
    const latestOf = (trace) => [...trace].reverse().find((v) => v != null);
    card.querySelector(".now").textContent = config.header
      .map(
        (segment) =>
          (segment.prefix ? segment.prefix + " " : "") +
          fmt(latestOf(payload[segment.trace]), segment.digits) +
          " " + tempUnit
      )
      .join(" · ");
    card.querySelector(".cost").textContent = costNote(
      payload.energy,
      rangeLabel()
    );
  }


  async function load() {
    const [seriesRes, eventsRes, outdoorRes, bedroomRes, humidityRes, powerRes] =
      await Promise.all([
        fetch(`/api/series?range=${state.range}`),
        fetch(`/api/events?range=${state.range}`),
        fetch(`/api/outdoor-series?range=${state.range}`),
        fetch(`/api/bedroom-series?range=${state.range}`),
        // #161. In the same parallel batch as the other four, which is what
        // keeps its 7-day "hours below target" read off the page's critical
        // path -- see `web._hours_below_target`.
        fetch(`/api/humidity?range=${state.range}`),
        // #179. Combined mini split draw vs gross solar production (Option A).
        fetch(`/api/power?range=${state.range}`),
      ]);
    const seriesPayload = await seriesRes.json();
    state.events = (await eventsRes.json()).events;
    const outdoorPayload = await outdoorRes.json();
    const bedroomPayload = await bedroomRes.json();
    const humidityPayload = await humidityRes.json();
    const powerPayload = await powerRes.json();
    state.dailyEvents = outdoorPayload.daily_events || [];

    state.plots.forEach((p) => p.destroy());
    state.plots = [];
    for (const card of document.querySelectorAll(".card[data-metric]")) {
      const metric = card.dataset.metric;
      makePlot(
        card,
        metric,
        seriesPayload.metrics[metric],
        seriesPayload,
        seriesPayload.peaks[metric]
      );
      // Only the card the template gave a `.watch` element has one, so this
      // is a no-op on the other five without naming which card is which
      // twice (`web.WATCH_METRIC` is the one place that decides).
      renderWatch(card, seriesPayload.basement_watch, seriesPayload.temp_unit_symbol);
    }
    for (const card of document.querySelectorAll(".card[data-outdoor]")) {
      const metric = card.dataset.outdoor;
      makeOutdoorPlot(
        card,
        metric,
        outdoorPayload.metrics[metric],
        outdoorPayload.metrics
      );
    }
    // One loop for both room cards, each handed the payload its `ROOM_CARDS`
    // entry is written against. A `data-room` the JS has no entry for draws
    // nothing rather than throwing; `test_every_room_card_in_the_markup_has_a_
    // config_and_the_other_way_round` is what keeps that unreachable.
    const roomPayloads = {
      "great-room": greatRoomPayload(seriesPayload),
      bedroom: bedroomPayload,
    };
    for (const card of document.querySelectorAll(".card[data-room]")) {
      const config = ROOM_CARDS[card.dataset.room];
      if (config) makeRoomPlot(card, config, roomPayloads[card.dataset.room]);
    }
    for (const card of document.querySelectorAll(".card[data-power]")) {
      makePowerPlot(card, powerPayload);
    }
    // The humidity view's two cards (#161). Each queried separately rather
    // than looped together: they are two different charts off one payload,
    // and a shared loop would need a map from a marker attribute to a
    // factory -- which is the `ROOM_CARDS` shape, and worth it there because
    // those two cards really are one factory with different traces.
    for (const card of document.querySelectorAll('.card[data-zone="main"]')) {
      makeMainZonePlot(card, humidityPayload);
    }
    for (const card of document.querySelectorAll('.card[data-derived="dewpoint"]')) {
      makeDewPointPlot(card, humidityPayload);
    }
    renderEvents();
    document.getElementById("updated").textContent =
      "updated " + new Date().toLocaleTimeString();
  }

  document.querySelectorAll(".ranges button").forEach((button) => {
    button.addEventListener("click", () => {
      state.range = button.dataset.range;
      document
        .querySelectorAll(".ranges button")
        .forEach((b) => b.setAttribute("aria-pressed", String(b === button)));
      load();
    });
  });

  let resizeTimer;
  window.addEventListener("resize", () => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(load, 200);
  });
  window
    .matchMedia("(prefers-color-scheme: dark)")
    .addEventListener("change", load);

  load();
  setInterval(load, 5 * 60 * 1000); // refresh every 5 min
})();
