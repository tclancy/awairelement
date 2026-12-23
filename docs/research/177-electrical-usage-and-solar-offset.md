# Electrical usage, Eversource NH net metering, and solar visualization (Research — #177)

*Written 2026-12-23 for [#177](https://github.com/tclancy/awairelement/issues/177).
Answers three questions before we write dashboard code: (1) how Eversource NH
actually charges and credits solar/line charges, (2) what our house telemetry
can and cannot honestly claim about a "wash", and (3) how to visualize
electrical usage so the graphs communicate something useful on a phone.*

---

## Bottom line

1. **Today's room-card footers understate real marginal grid cost by ~45%.**
   `awair/energy.py` prices mini split energy at **`$0.1401/kWh`** (supply
   only — matching Eversource NH's Aug 2026–Jan 2027 Default Energy Service
   rate of `14.009 ¢/kWh`). Eversource NH Rate R adds roughly **11.8 ¢/kWh**
   in volumetric delivery charges (`~$0.258/kWh` all-in marginal, plus a
   **$19.81/month** fixed customer charge). Fixing the rate model alone is the
   highest-ROI change and needs no new data feed.
2. **"Is the mini split draw a wash against solar?" has three different answers
   under Eversource NH Net Metering 2.0 (NEM 2.0) — plus one potential trap:**
   - **Behind-the-meter self-consumption** (solar covers the load in real
     time): **100% wash** (`~$0.258/kWh` avoided).
   - **Same-month export → import in a net-import month** (typical Oct–Mar
     heating season): **~95–98% wash** — Supply, Transmission, and Distribution
     net monthly; you only lose **Non-Bypassable Charges** (System Benefits +
     Stranded Cost Recovery, `~0.5–1.2 ¢/kWh`) on gross grid imports.
   - **Cross-month surplus banked from a net-export month** (typical May–Sep,
     e.g., May −255 kWh): converted to dollar credit at **100% Default Supply
     + 100% Transmission + 25% Distribution + 0% Non-Bypassables**. On
     Eversource Default Service, Eversource keeps **75% of Distribution
     (`~5.05 ¢/kWh`)** plus non-bypassables → **~77% wash** (`~5.8 ¢/kWh`
     haircut).
   - **The Arbor / competitive supplier trap:** Under Eversource NH's NEM 2.0
     tariff, customers taking supply from a third-party competitive supplier
     are **ineligible for Eversource's Default Energy Service credit on net
     exports**. Unless the competitive supplier independently credits exports
     (most in NH do not), summer net exports earn **only Transmission + 25%
     Distribution (`~6.0 ¢/kWh`)** — forfeiting the entire `~11–14 ¢/kWh`
     supply component and turning a summer surplus into a **~23% wash**.
     *(Check this on one summer bill before anything else.)*
   - *(Legacy NEM 1.0 caveat: if the panels were interconnected **before
     September 1, 2017**, surplus rolls over as full kWh credits rather than
     degraded dollar credits. Confirm on one summer bill.)*
3. **We cannot truthfully plot "net mini split grid cost after self-consumption"
   at 15-minute resolution.** The SolarEdge site has no consumption CT meter
   (`parsons-pulse` #114) and Eversource Opower only reports monthly
   billing-cycle net kWh (`BILLING` resolution). Without whole-house load, we
   do not know whether 3 kW of midday solar fed the mini split or the well
   pump, water heater, or dryer. We **can** honestly show:
   - **Mini split kWh vs gross solar kWh** over the same range (true physical
     ratio),
   - **Diverging power/energy charts** (`+solar` above zero, `−dining / −bedroom`
     stacked below zero) on one shared ruler, with **daily kWh bars** on 7d/30d
     instead of spiky 5-minute watt fur, and
   - **Gross marginal mini split cost** at all-in Rate R alongside **solar
     value** under the confirmed NEM regime.

---

## 1. How Eversource NH bills residential solar (Rate R + NEM)

Eversource New Hampshire (Public Service Company of New Hampshire, NHPUC
No. 10 / No. 11, Residential **Rate R**) splits every bill into a fixed
monthly fee, volumetric delivery charges, and supply.

### Rate R component structure (2026 NHPUC benchmark figures)

Exact per-kWh riders adjust on **February 1** and **August 1**; copy the live
values off one recent bill before hardcoding them into `awair/energy.py`.

| Component | Approx. Rate R (late 2026) | Billed on (NEM 2.0) | Credited on monthly net export (NEM 2.0, ≤100 kW) |
|---|---|---|---|
| **Customer Charge** | **$19.81 / month** | Flat monthly | **0%** (unavoidable; credits can reduce total balance) |
| **Default Energy Service (Supply)** | **14.009 ¢/kWh** *(Aug 2026 – Jan 2027)* | Monthly net kWh `(Imports − Exports)` if positive | **100%** *if on Eversource Default Service*; **0% from Eversource** if on a competitive supplier |
| **Distribution** | **~6.727 ¢/kWh** | Monthly net kWh `(Imports − Exports)` if positive | **25%** (`~1.68 ¢/kWh`; Eversource keeps **75% ≈ 5.05 ¢/kWh**) |
| **Transmission** | **~4.265 ¢/kWh** | Monthly net kWh `(Imports − Exports)` if positive | **100%** |
| **System Benefits Charge (SBC)** | **~0.618 ¢/kWh** | **Gross grid imports** (non-bypassable) | **0%** |
| **Stranded Cost Recovery (SCRC)** | **~−0.148 to +0.553 ¢/kWh** *(fluctuates)* | **Gross grid imports** (non-bypassable) | **0%** |
| **Minor delivery riders** *(RRA / Storm / Pole Plant)* | **~0.291 ¢/kWh** | Delivery / non-bypassable per rider | **0%** |
| **All-in marginal grid kWh** | **~25.8 ¢/kWh** *(matches Dec 2025 bill: $258 / 1,018 kWh ≈ $0.25/kWh)* | — | — |

Regulatory anchors: New Hampshire's Alternative Net Metering Tariff (**NEM
2.0**) was established by NHPUC Order No. 26,029 (Docket DE 16-576, effective
September 1, 2017) and retained unchanged through **December 31, 2040** by
Order No. 27,074 (Docket DE 22-060, November 18, 2024). Legacy **Standard Net
Metering (NEM 1.0)** applies only to systems granted a capacity allocation
before September 1, 2017 (also grandfathered through December 31, 2040).

### What 1 kWh of solar is actually worth against 1 kWh of mini split draw

Because Eversource NH uses **monthly netting** with a bi-directional
dual-register meter (tracking gross `kWh Delivered` and gross `kWh Received`),
the "haircut" depends on *whether the kWh crosses the meter* and *whether the
month ends net-import or net-export*:

| Pathway | When it happens | Value of 1 solar kWh | Retail cost of 1 mini split kWh | Haircut lost to Eversource | Effective "wash" |
|---|---|---|---|---|---|
| **1. Behind-the-meter self-consumption** | Mini split draws while panels produce excess over rest of house | **~25.8 ¢** (never crosses meter) | ~25.8 ¢ | **0.0 ¢** | **100%** |
| **2. Same-month export → import (net-import month)** | Typical **Oct–Mar**: sunny afternoon export offsets nighttime draw in the *same* bill (`Imports > Exports`) | **~24.6–25.3 ¢** (nets 1:1 on Supply, Trans, Dist) | ~25.8 ¢ | **~0.5–1.2 ¢** *(SBC + SCRC on gross import)* | **~95–98%** |
| **3. Banked export → winter import (NEM 2.0, Default Service)** | Typical **May–Sep** surplus (`Exports > Imports`) banked as dollar credit and spent in winter | **~20.0 ¢** *(100% Supply + 100% Trans + 25% Dist)* | ~25.8 ¢ | **~5.8 ¢** *(75% Dist ≈ 5.05¢ + NBCs)* | **~77%** |
| **4. Banked export → winter import (NEM 2.0, Arbor / competitive supplier without export credit)** | Same **May–Sep** surplus while enrolled with a competitive supplier that does not credit exports | **~6.0 ¢** *(0% Supply + 100% Trans + 25% Dist)* | ~25.8 ¢ | **~19.8 ¢** *(100% Supply + 75% Dist + NBCs)* | **~23%** |
| **5. Legacy NEM 1.0** *(if installed before Sept 1, 2017)* | Monthly surplus rolls over as kWh credits | **~25.8 ¢** *(verify competitive supplier handling)* | ~25.8 ¢ | **~0 ¢** *(fixed Customer Charge still owed)* | **~100%** |

### Practical operational consequences for the house

- **In winter (net-import months), shifting mini split runtime to sunny hours
  saves almost nothing on Eversource line charges** — only the non-bypassable
  charges (`~0.6–1.2 ¢/kWh`), because Supply, Transmission, and Distribution
  net over the whole billing cycle anyway. (Running during warmer afternoon
  outdoor temperatures *does* still improve heat-pump COP, which is a physics
  win, not a tariff win.)
- **Even on straight grid power with zero solar, the mini splits still beat
  heating oil.** At `~$0.258/kWh` all-in, a mini split at COP 2.5–3.5 delivers
  heat for **~$22–$30 / MMBTU**, versus heating oil at $5.40–$6.00/gal
  (83% boiler efficiency) at **~$47–$52 / MMBTU**.
- **In shoulder/summer net-export months, avoiding grid exports matters:**
  every kWh you self-consume instead of exporting saves `~5.8 ¢/kWh` on
  Default Service — and potentially **`~20 ¢/kWh`** if a competitive supplier
  via Arbor is not crediting net exports.

---

## 2. Three 60-second checks on one Eversource bill (unblocks implementation)

Three account-specific facts are not recorded in any repo or transcript and
change the math materially. Grab **one recent winter bill** and **one summer
net-export bill (e.g., May or August)**:

1. **NEM 1.0 vs NEM 2.0:** On the summer bill, does net surplus roll forward
   as a **kWh bank** (NEM 1.0, pre-Sept 1, 2017) or as a **dollar credit**
   with a "25% Distribution" / "Non-Bypassable Charges" breakdown (NEM 2.0)?
   *(We know the panels predate 2023; we do not know whether they predate
   September 1, 2017.)*
2. **Arbor / competitive supplier export credit:** On that same summer
   net-export bill, who is listed under Supplier, and does the Net Metering
   Credit include the Supply rate (`~11–14 ¢/kWh`) or only Transmission + 25%
   Distribution (`~6 ¢/kWh`)? Also confirm whether Dec 2026's `$0.1401/kWh`
   is Eversource Default Service (`14.009 ¢/kWh`) or an Arbor supplier.
3. **Exact Rate R delivery charges:** Copy the current ¢/kWh for Distribution,
   Transmission, SBC, SCRC, any minor riders, and the fixed Customer Charge
   from the latest bill.

---

## 3. Data inventory & the hard measurement boundary

| Data | Exists today? | Owner & location | Resolution & caveats |
|---|---|---|---|
| **Mini split metered energy (`delta_wh`) & mean draw (`W`)** | Yes | `awairelement` (`minisplit_readings`, `dining` + `bedroom`) | Polled every 5 min from `parsons-pulse` climate bridge (`127.0.0.1:8100/status`). Device report windows vary 220–800 s; `awair.energy.metered` already deduplicates repeated windows. |
| **Electrical supply rate** | Yes (supply only) | `awairelement` (`awair/energy.py`, `RATE_USD_PER_KWH = 0.1401`) | Missing delivery charges (`~11.8 ¢/kWh`) and NEM export credit split. |
| **Gross solar production (`watts`)** | Yes — in another repo | `parsons-pulse` (`solar/models.py`, `producer/solaredge.py`, every 15 min) | **Two gaps:** (1) `parsons-pulse` has only an ingest endpoint (`POST /api/solar/readings`), no read/series API yet; (2) `producer/solaredge.py` fetches 3 days of quarter-hours (`/services/dashboard/power/sites/3064126?chart-time-unit=quarter-hours`) but currently POSTs only the *single newest* sample per tick (built for array liveness, so a skipped poll drops a quarter-hour). `awair/solar.py` in *this* repo is sunrise/sunset markers only. |
| **Whole-house load / grid import vs export** | **No (real-time)** | SolarEdge probe (`parsons-pulse` #114) confirmed **no consumption CT**. Eversource Opower (`energydashboard`) returns **`BILLING` resolution only** (monthly net kWh). | **Cannot separate behind-the-meter self-consumption from grid export at 15-min or daily granularity.** |

### What this boundary forbids — and what it allows

Suppose at 1:00 PM SolarEdge reports **3,200 W** and both mini splits draw
**900 W**. Calling that 900 W "100% solar self-consumption" is false whenever
the rest of the house (well pump, water heater, dryer, stove, homelab) draws
more than 2,300 W. Conversely, calling 900 W at 10:00 PM "0% solar" is also
misleading in a winter net-import month where 8 kWh exported at noon netted
against 8 kWh imported that night on Supply, Transmission, and Distribution.

An instantaneous `minisplit_W − solar_W` net-cost trace **lies in both
directions**. Three honest quantities do not lie:

1. **Same-window energy comparison (kWh vs kWh):** *"Over the last 7 days, the
   mini splits used 64.2 kWh and the roof made 41.5 kWh (mini splits = 155% of
   solar output; solar covers up to 65% of mini split energy)."* Pure physics;
   no unmeasured assumption about which circuit got which electron.
2. **Coincident daylight share (explicitly labeled as an upper bound):** *"Of
   64.2 kWh drawn, 24.8 kWh happened while the array produced at least as much
   power as the mini splits (upper bound on behind-the-meter self-consumption)."*
3. **Two-sided dollar framing:** Show **gross marginal mini split cost** at
   all-in Rate R (`kwh × all_in_rate`) alongside **solar production value**
   at the verified NEM credit rate, with a one-line explanation in
   `docs/reading-the-dashboard.md` that solar offsets the whole house first.

---

## 4. Critique of the current electrical graphs & visualization options

### Why the current electrical view under-communicates

1. **Two unshared, autoscaled secondary axes (Tufte Lie Factor violation).**
   Dining draw sits on the Great room card's right-hand axis; bedroom draw
   sits on the Bedroom card's right-hand axis (`overlayScaleRange`). Because
   each axis scales independently to its own max, a 120 W bedroom draw and a
   1,400 W great-room draw render at the **exact same visual height**. And
   nowhere on the page can you read **combined** mini split draw.
2. **Wrong dollar number in both footers.** Supply-only (`$0.1401/kWh`) makes
   a `$16.56` week read as `$8.99`.
3. **No denominator ("compared to what?").** A bare `81.4 kWh` answers nothing
   about whether solar covered it, how much was standby idle vs active
   heating, or whether Dining or Bedroom drove the bill.
4. **30-day watt curves turn into unreadable fur on a phone.** Plotting 30 days
   of 5-minute power cycling compresses dozens of daily spikes into a solid
   scribble where you cannot tell which days actually cost money.

### Design options

#### Option A (Recommended): Dedicated **Power & Solar** card — diverging watts on `Today`, diverging daily kWh bars on `7d` / `30d`

Keep the room cards focused on room comfort + per-head watts (with their
footers fixed to all-in Rate R), and add one dedicated **Power & Solar** card
where every electrical series shares **one linear ruler**:

- **`Today` view (15-min / 5-min diverging watts):**
  - **Above zero (`+W`):** Solar production (warm gold fill + line).
  - **Below zero (`−W`):** Combined mini split draw, **stacked** — Dining
    (`--series-dining-head` green) closest to zero, Bedroom
    (`--series-bedroom-head` violet) stacked beneath it, reusing the exact
    per-room colours already established across the dashboard.
  - **Why diverging beats overlapping:** Zero is a crisp visual horizon; solar
    and HVAC curves never tangle; the areas above and below zero are visually
    proportional to kWh (Lie Factor = 1.0); and you immediately see which
    heating runs sit *under* the solar dome vs overnight.
  - *Palette check required at build time:* Choose `--series-solar` via the
    same CIELAB ΔE76 trichromat + Vienot deuteranopia sweep used in
    `templates/dashboard.html` against `--series-dining-head`,
    `--series-bedroom-head`, and `--event-relative` in both light and dark.
- **`7 days` and `30 days` views (diverging daily energy bars, kWh/day):**
  - One column per calendar day: `+solar kWh` above zero, `−dining kWh` and
    `−bedroom kWh` stacked below zero, with a small net-balance dot or hover
    readout (`Solar − Mini splits`).
  - Answers *"which days were expensive, and was it cold weather or cloudy
    skies?"* in one glance on a 390 px phone screen — impossible with a 30-day
    watt line chart.
- **Phone-first two-line footer (integrated words + numbers):**
  - Line 1 (physical truth): `7 days: Mini splits 64.2 kWh (Great room 48.1 · Bedroom 16.1) · Solar 41.5 kWh (up to 65% offset)`
  - Line 2 (Eversource math): `Gross ≈ $16.56 at $0.258/kWh all-in · Solar credit ≈ $10.17–$10.71 (winter net-import)` *(wording adapts once NEM 1.0/2.0 and Arbor are confirmed)*.
- **Honest gap handling (`AGENTS.md` rule):** Missing solar quarter-hours or
  missing mini split report windows are `null`, never `0`; on daily bars, a
  day with incomplete coverage carries a muted/hatched partial indicator or is
  excluded from the ratio rather than silently pretending the sun did not
  shine.

#### Option B (Simpler alternative): Shared positive-axis overlay

Draw solar production as a pale filled background curve (`0 → max W`) and
combined mini split draw as lines on the same positive axis (`0 → max W`),
with optional light shading on `min(solar_W, minisplit_W)`.

- **Pros:** No negative-axis ticks to read; trivial in uPlot (no custom bar
  renderer).
- **Cons:** On sunny summer days, a 6,000 W solar peak compresses a 400 W mini
  split draw into the bottom 6% of the 150 px canvas; overlap shading visually
  implies behind-the-meter self-consumption even though whole-house load is
  unmeasured; and 30-day line plots remain spiky fur.

#### Option C (Smallest slice, zero cross-repo work): All-in rate fix + combined mini split cost summary only

Update `awair/energy.py` to Eversource all-in Rate R and add no solar feed to
`awairelement`. Leave solar + bill reconciliation in `energydashboard`.

- **Pros:** Zero new processes, tables, or cross-repo APIs; ships in one small
  PR right after checking one bill.
- **Cons:** Does not answer Tom's solar-vs-mini-split question on the live
  dashboard. Best treated as **Phase 1**, not the final stop.

---

## 5. Architecture & repo boundaries

Keep each repo doing the one job it already owns:

- **`parsons-pulse`** owns the SolarEdge Cognito SRP credentials and polling
  (exact same pattern as the climate bridge owning the single SmartThings
  grant, `ADR-022`). To support `awairelement`, `parsons-pulse` should:
  1. Persist every quarter-hour sample returned by SolarEdge's
     `quarter-hours` endpoint (idempotent on `measurementTime`) instead of
     only the newest single sample, so missed timer ticks backfill cleanly
     and `watts × 0.25 h` integrates without silent holes.
  2. Expose a read-only loopback/LAN endpoint (e.g., `GET /api/solar/series?since=...`)
     returning `(ts, watts, status)` rows.
- **`awairelement`** polls that local endpoint from its own independent
  systemd unit (`awairelement-solar.service`), writes to `solar_readings`,
  registers it as a `/health` feed, and renders the **Today / 7d / 30d**
  operational **Power & Solar** card. If `parsons-pulse` or SolarEdge goes
  down, every other feed keeps recording and the solar half draws as a gap.
- **`energydashboard` (`22parsons/energyuse`)** stays the home for **monthly
  Eversource bill reconciliation** (where Opower `BILLING`-resolution net kWh
  actually lives), annual NEM credit bank tracking, and seasonal oil-vs-wood-vs-electric
  cost-per-MMBTU comparisons.

### Optional hardware note: closing the whole-house blind spot

If Tom ever wants true behind-the-meter self-consumption (and live visibility
into phantom loads like the 2026 ice-maker / well-pump hunt), software cannot
derive it without mains CTs. Two clean paths exist:

- **Emporia Vue 3 flashed with ESPHome** (~$150–$200, mains + up to 16 branch
  CTs, 100% local LAN HTTP/API — matches the Apollo ESPHome basement sensor
  already polled by `awairelement`).
- **SolarEdge Modbus Revenue-Grade Consumption Meter** (~$250–$400 +
  electrician install — unlocks the `consumption` / `purchased` / `feedIn`
  series on the existing SolarEdge portal).

Neither is required for Phases 1–3; they only become necessary if we want
real-time whole-house net export rather than gross-solar-vs-mini-split
comparison.

---

## 6. Recommended phased plan

Each phase is independently useful and small enough to ship as its own PR:

| Phase | Repo | Deliverable | Blocked on |
|---|---|---|---|
| **0** | *(Tom, 5 min)* | Check one winter + one summer Eversource bill for: (1) NEM 1.0 vs 2.0, (2) Arbor supplier export credit, (3) exact Rate R delivery ¢/kWh. | Nothing |
| **1** | `awairelement` | Expand `awair/energy.py` from supply-only (`0.1401`) to explicit Supply + Delivery (Distribution, Transmission, Non-Bypassable) constants; update both room-card footers to show honest all-in marginal cost and document the breakdown in `docs/reading-the-dashboard.md`. | Phase 0 |
| **2** | `parsons-pulse` | Store full quarter-hour SolarEdge production samples (keyed on `measurementTime`) and serve a read-only local `GET /api/solar/series?since=...` endpoint. | Nothing |
| **3** | `awairelement` | Add `awair/solar_production.py` poller + `solar_readings` table + `awairelement-solar.service` + `/health` feed + **Power & Solar** card (Option A: diverging watts on `Today`, diverging daily kWh bars on `7d`/`30d`, honest two-line cost/solar footer). | Phases 0, 1, 2 |
