# Data dictionary: `events.parquet` / `events_sample.parquet`

Topic 10, Handoff 01 (Person 1 → Person 2). Built by `build_events.q` + `run_build.py`.

## Source and scope

| Item | Value |
|---|---|
| Source | Course NYSE Daily TAQ kdb+ database, `tcps://tpr-mscf-kx.tepper.cmu.edu:5000`. Tables `trade` (prints) and `nbbo` (national best bid/offer updates). |
| Dates | All 19 trading days on the server: 2020-02-03 … 2020-02-28 (2020-02-17 is a holiday). |
| Instruments | BAC, CSCO, ORCL, MU, NFLX, TSLA, AMZN. BAC and ORCL are NYSE-listed (CTA tape); the others are Nasdaq-listed (UTP tape). |
| Sample file | `events_sample.parquet` = 2020-02-03, all 7 instruments, same schema. |
| File layout | `events.parquet/` is a directory with one file per date (`YYYY-MM-DD.parquet`, each < 100 MB). `pd.read_parquet("events.parquet")` returns the full table in date order. |
| Time zone | All times are **America/New_York** local time, stored as a duration since midnight (TAQ `time`, nanosecond resolution, SIP timestamp). |
| Market hours | Regular session 09:30–16:00. Events are kept only if the first print is in **09:35:00–15:55:00**, which excludes the opening and closing auctions and the most unstable minutes. |
| Units | Trade `size` in **shares**. NBBO `bsize`/`asize`/`depth` in **round lots (1 lot = 100 shares)**. Prices in USD. |

## Event construction (rules, in order)

1. **Eligible prints.** A print is kept if all of these hold:
   - It is in the regular session (09:30–16:00).
   - It is not off-exchange (`ex <> "D"`). FINRA TRF prints are reported with a delay and are mostly internalized, so they are not lit aggressive trades.
   - Its sale condition is in `" @FI"`: regular (blank / `@`), Intermarket Sweep Order (`F`), or odd lot (`I`).
   - All other condition codes are excluded and counted in `data_qa.csv`.
2. **Tick test** on the eligible print sequence of each symbol from 09:30: `tick = +1` after an uptick, `-1` after a downtick, and the previous value after a zero tick (0 before the first non-zero tick).
3. **Strict pre-trade NBBO.** For each print, take the latest `nbbo` record with `qtime < time`. This is implemented as an as-of join probed 1 ns before the print, so an NBBO update stamped at the same nanosecond as the trade is never used.
   - Every NBBO update is kept for the join, so the result is the quote actually in force. Validity is flagged afterwards rather than filtered beforehand.
4. **Trade sign (Lee-Ready).** Relative to the pre-trade mid `m = (bid+ask)/2`:
   - `+1` if `price > m`
   - `-1` if `price < m`
   - the tick test if `price = m` or if there is no pre-trade quote
5. **Event = reconstructed aggressive (parent) order.** Consecutive eligible prints of the same symbol with **the same sign** and an inter-print gap **≤ 100 µs** form one event, following the course convention that a sweep through several levels counts once.
   - A print of the opposite sign starts a new event.
   - Event time, sign and pre-trade quote come from the **first** print, so book measures describe the book **before** the order touched it.
   - Size is the sum over the event's prints.
   - The gap is the `gap` parameter in `build_events.q`. Re-run with 10 µs or 1 ms for robustness.
6. **Outcome quotes.** For each horizon h ∈ {1 s, 5 s, 30 s, 60 s, 300 s}, take the NBBO record in force at `time + h`, i.e. the latest update with `qtime ≤ time + h`.
7. **Prior churn.** Using the same NBBO stream, count the updates and sum the absolute top-of-book size changes in the 1-second window that ends strictly before the event's first print (`nquote_1s`, `churn_1s`). Both are computed with `bin` on the per-symbol NBBO times plus a cumulative sum of size changes, so they cost O(log n) per event.
8. **Session boundary.** No horizon can cross 16:00 because the last event starts at 15:55 and the longest horizon is 5 min. The `xs_*` flags are kept as an explicit check (all false by construction).

## Columns

"Known" says when the value becomes observable: **pre** = strictly before the event's first print, **at** = at the event (the trade itself), **post(h)** = only at time + h. Features must use **pre** columns only. **at** columns describe the conditioning trade, and **post** columns are outcomes only.

| Column | Type | Unit | Known | Definition |
|---|---|---|---|---|
| `eid` | str | – | – | Unique event ID `SYM\|YYYY-MM-DD\|seq` (seq zero-padded to 7 digits). |
| `date` | datetime64 | – | – | Trading date. |
| `sym` | str | – | – | Ticker. |
| `seq` | int64 | – | – | Event index within sym and date, in time order (0-based). |
| `time` | timedelta | ns since midnight ET | at | Timestamp of the event's first print. |
| `tlast` | timedelta | ns since midnight ET | at | Timestamp of the event's last print. `tlast - time` is the sweep duration (< a few ms). |
| `side` | int64 | ±1 (0 = unknown) | at | Lee-Ready sign of the aggressor: +1 buyer-initiated, −1 seller-initiated. |
| `smethod` | str | – | at | How `side` was set: `quote` (quote rule), `tick` (price at mid, so tick test), `tick_noquote` (no pre-trade quote, so tick test). |
| `price` | float | USD | at | Size-weighted average price of the event's prints. |
| `worst` | float | USD | at | Furthest print price in the trade direction (max for buys, min for sells). It shows how far the sweep walked. |
| `size` | int32 | shares | at | Total shares in the event. |
| `nprint` | int64 | count | at | Number of prints merged into the event. |
| `nvenue` | int64 | count | at | Number of distinct exchanges among the prints. |
| `iso` | bool | – | at | Any print is an Intermarket Sweep Order (cond `F`). |
| `oddlot` | bool | – | at | Event total `size < 100` shares. |
| `bid`, `ask` | float | USD | pre | NBBO best bid / offer in force strictly before the first print. |
| `bsize`, `asize` | int32 | round lots | pre | NBBO size at the best bid / offer (×100 for shares). It excludes odd-lot orders, which are not part of the 2020 NBBO. |
| `qtime` | timedelta | ns since midnight ET | pre | Timestamp of that NBBO record (`qtime < time` always). |
| `qage` | timedelta | ns | pre | `time - qtime`. The NBBO table records changes only, so a large age means "unchanged", not "invalid". |
| `mid` | float | USD | pre | `(bid + ask) / 2`. |
| `sprd` | float | USD | pre | `ask - bid`. |
| `depth` | int32 | round lots | pre | `bsize + asize` (top-of-book depth, Guide definition). |
| `prevalid` | bool | – | pre | `bid>0 & ask≥bid & bsize>0 & asize>0`. |
| `locked` | bool | – | pre | `ask = bid` (locked NBBO). The spread is 0 and the sign comes from the tick test. Flag only. |
| `nquote_1s` | int64 | count | pre | Number of NBBO updates with timestamp in **[time − 1 s, time)** (strictly before the event). It measures prior quote activity. |
| `churn_1s` | float | round lots | pre | Prior limit-order churn: Σ (\|Δbsize\| + \|Δasize\|) over the NBBO updates in [time − 1 s, time), where Δ is the change from the previous NBBO record. It captures orders added/cancelled/executed at the top of the book. It does not separate adds from cancels, and it includes size jumps caused by price-level changes. |
| `nside` | int64 | count | at | Number of events (of either sign) sharing the same first-print timestamp; >1 means a buy and a sell event share a timestamp. |
| `mid_{h}` | float | USD | post(h) | NBBO mid in force at `time + h`, for h ∈ {1s, 5s, 30s, 60s, 300s}. |
| `qt_{h}` | timedelta | ns since midnight ET | post(h) | Timestamp of the NBBO record used for `mid_{h}` (`≤ time + h`). |
| `ok_{h}` | bool | – | post(h) | That outcome quote passes the same validity rule as `prevalid`. |
| `xs_{h}` | bool | – | post(h) | `time + h` is after 16:00 (session crossing). Always false given the 15:55 cutoff. |

**Example outcome (Guide, Person 2):** `y = 10,000 × (mid_{h} / mid − 1)` bps and `x = side × size / 1,000` (thousand shares). Signed impact is `side × y`.

## Flags vs exclusions

Nothing below is dropped from `events.parquet`. Each item is a flag, and `data_qa.csv` counts it. Person 2 decides the modeling filters.

| Flag | Rule | Note |
|---|---|---|
Counts are for the full 19-day build (6,707,610 events).

| Flag | Rule | Full-sample incidence |
|---|---|---|
| no pre-trade quote | `bid` null | 0 |
| invalid pre-trade quote | `not prevalid` | 4,692 (0.07%) |
| stale | `qage > 1 s` | 62,639 (0.9%). Mostly AMZN (2.5%), NFLX (3.3%) and TSLA (1.1%). It is still the valid NBBO in force, so it is not excluded. |
| locked | `locked` | 7–10% of BAC/CSCO/MU/ORCL events, ≈0% for AMZN/NFLX/TSLA |
| sign from tick test | `smethod != "quote"` | 1,032,320 (15%), mostly at locked quotes or midpoint prints |
| unknown sign | `side = 0` | 0 |
| shared timestamp, opposite signs | `nside > 1` | 18,239 (0.3%), BAC and ORCL only |
| outcome invalid | `not ok_60s` | 6 |
| `usable_60s` (QA only) | `prevalid & side≠0 & qage≤1s & ok_60s & not xs_60s` | 6,640,273 (99.0%). A convenience count, not a rule. |

**Strict-match diagnostic (`strictfx` in `build_events.q`, 2020-02-03).** An NBBO update stamped at exactly the same nanosecond as a print occurs for < 0.015% of prints. The strict `<` rule therefore changes the matched quote only for those prints. It is a correct look-ahead safeguard but not a material driver of the results. The material timing issue is fragmented sweeps, where later fragments see a book already depleted by earlier ones; this is handled by the 100 µs event merge.

## Tie-breaking

- Prints with identical timestamps and the same sign fall into the same event, because the gap is 0 ≤ 100 µs.
- Prints with identical timestamps but opposite signs become separate events, and `nside > 1` marks them.
- Within the TAQ table, prints keep the database order (SIP sequence).

## Known limitations

- **Signs are inferred** (Lee-Ready), not observed. Misclassification is highest at the mid and for locked quotes; `smethod` and `locked` identify those cases.
- **SIP timestamps.** Trade and quote times are SIP processing times, not matching-engine times. Event reconstruction and the strict `<` match are exact with respect to SIP time only.
- **Odd-lot depth is invisible.** For high-priced names (AMZN, TSLA, NFLX), displayed NBBO depth understates true liquidity.
- **Regime.** 2020-02-24 … 02-28 is the start of the COVID-19 sell-off. Trade counts roughly double and spreads widen, so a chronological split places this week in the test set.
