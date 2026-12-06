# Feature specification: `modeling.parquet`

Topic 10, Handoff 02 (Person 2 → Person 3). Built by `build_features.py` from `01_data/events.parquet` plus `book_features.parquet` (`book_features.q`). Split dates and sample rules are in `splits.json`. Every quantity fitted on data is in `feature_params.json` and is fitted on **train in-sample rows only**. Rolling features use strictly earlier same-day data and are not fitted.

## 1. Modeling frame

The topic's Kyle-type regression, with the impact coefficient depending on lagged state variables:

$$
\Delta m_i = \mu + \lambda_i\,x_i + e_i,\qquad \lambda_i = \lambda(z_{i^-}) = \lambda_0 + \textstyle\sum_k \lambda_k z_{k,i^-}
\;\Rightarrow\;
\Delta m_i = \mu + \lambda_0 x_i + \textstyle\sum_k \lambda_k\,(z_{k,i^-}\,x_i) + e_i .
$$

- $i$ indexes aggressive lit trade events. $t_i$ is the event's first print, and $t_i^-$ means "strictly before $t_i$".
- $z_{i^-}$ may only use information available strictly before $t_i$ (timing class **pre** below) or the clock.
- The study **conditions on the observed signed trade size** $x_i$. It estimates the price response that follows the trade, given the trade. It does not forecast whether a trade will happen.
- The baseline (this handoff) is $\lambda_i \equiv \lambda_s$, one constant per instrument $s$.
- Person 3 adds the $z$ terms, for example $\lambda(t,d) = \lambda_0 + \sum_b \beta_b\,\mathbb 1[\text{bucket}=b] + \gamma\,\mathbb 1[\text{low depth}]$. Each $z$ should also enter as a main effect, so that $z\,x$ is not proxying for a level effect of $z$.

## 2. Timing classes

| Class | Meaning | Allowed as a model input? |
|---|---|---|
| **clock** | Function of the timestamp only. | yes |
| **pre** | Uses quotes or trades observable strictly before $t_i$. Quotes: NBBO records with `time < t_i`. Earlier events: only those whose *last* print is before $t_i$ (`tlast_j < t_i`). | yes |
| **at** | Describes the conditioning trade itself (sign, size, ISO). Known once the trade prints. | yes. We condition on it, it is not forecast. |
| **post** | Needs the quote at $t_i + h$. | **outcome only** |

## 3. Keys, split and sample

| Column | Rule |
|---|---|
| `eid`, `date`, `sym`, `seq`, `time` | From `events.parquet` (Person 1). `time` is the first print, ns since midnight, America/New_York. |
| `split` | `train` 2020-02-03..02-14 (10 days), `validation` 02-18..02-21 (4 days), `test` 02-24..02-28 (5 days). Contiguous and chronological. Each date is in exactly one split (asserted in `build_features.py`). |
| `in_sample` | `prevalid & ok_60s & ~xs_60s & time >= 09:36:00`. Defines the common row set: every candidate model is fitted and scored on these rows. Feature columns contain no NaN on these rows (asserted). |

Rows kept in the sample but flagged for robustness: `stale` (`qage > 1 s`), `locked` (`ask = bid`), `tick_sign` (`smethod != "quote"`), `oddlot` (`size < 100`), `iso`, `mixed_ts` (`nside > 1`).

## 4. Outcome (post) and trade (at)

Prices on the server are 32-bit reals, so quotes are snapped to their exact grid before use: bid and ask to $0.01, and mids to $0.005.

| Column | Class | Unit | Equation |
|---|---|---|---|
| `y_h`, h ∈ {1s, 5s, 30s, 60s, 300s} | post | bps | $y_{h,i} = 10^4\,(m_{t_i+h}/m_{t_i^-} - 1)$, where $m_{t_i+h}$ is the NBBO mid in force at $t_i+h$ (last update with `qtime ≤ t_i + h`) and $m_{t_i^-}$ is the mid strictly before $t_i$. NaN if that outcome quote is invalid. |
| `y` | post | bps | `y_60s`, the **primary horizon** (`splits.json`). |
| `x` | at | thousand shares, signed | $x_i = \text{side}_i \cdot \text{size}_i / 1000$. `side` ∈ {+1, −1} is the Lee-Ready sign of the first print (Person 1). `size` is the event's total shares (prints within 100 µs merged). |
| `side`, `size` | at | ±1, shares | as above |
| `nprint` | at | count | Number of prints merged into the event (sweep length). |

Signed impact (used in Table 1) is $\text{side}_i\cdot y_i$.

## 5. Features

### 5.1 Intraday time (topic feature 1)

| Column | Class | Unit | Rule |
|---|---|---|---|
| `bucket` | clock | int 0–12 | $b_i = \max\{k : E_k \le t_i\}$, edges $E$ = 09:35, 10:00, 10:30, …, 15:30, 15:55. So 0 = 09:35–10:00 and 12 = 15:30–15:55 (the first and last buckets are 25 min). |
| `bucket_label` | clock | – | e.g. `"09:35-10:00"` |
| `tod_min` | clock | minutes | $(t_i - \text{09:30})$ in minutes, for smooth (spline) specifications |

The reference (omitted) bucket is Person 3's choice. A midday bucket (`bucket = 5`, 12:00–12:30) is the natural candidate.

### 5.2 Prior order-flow imbalance × sign of the current order (topic feature 2)

**Trade-based** (Kyle order flow, from the event table). For window $W$, use the earlier events $j$ that are fully observed before $t_i$:
$\mathcal J_i(W) = \{j : t_j \ge t_i - W,\ \text{tlast}_j < t_i\}$ (same sym and date).

| Column | Class | Unit | Equation |
|---|---|---|---|
| `tofi_W`, W ∈ {1s, 10s, 60s} | pre | [−1, 1] | $\text{TOFI}_i(W) = \dfrac{\sum_{j\in\mathcal J_i(W)} \text{side}_j\,\text{size}_j}{\sum_{j\in\mathcal J_i(W)} \text{size}_j}$, set to 0 if the window is empty |
| `tofi_side_W` | pre × at | [−1, 1] | $\text{side}_i \cdot \text{TOFI}_i(W)$. Positive means the trade continues the prior flow; negative means it goes against it. |
| `nmo_W` | pre | count | $\lvert\mathcal J_i(W)\rvert$, recent market-order intensity |

**Quote-based** (Cont, Kukanov & Stoikov 2014; `book_features.q`). For NBBO update $n$ with best bid $b$, best ask $a$ and sizes $q^b, q^a$ in lots:
$e_n = \mathbb 1[b_n \ge b_{n-1}]\,q^b_n - \mathbb 1[b_n \le b_{n-1}]\,q^b_{n-1} - \mathbb 1[a_n \le a_{n-1}]\,q^a_n + \mathbb 1[a_n \ge a_{n-1}]\,q^a_{n-1}$.

| Column | Class | Unit | Equation |
|---|---|---|---|
| `ofiq_W` | pre | round lots | $\text{OFI}_i(W) = \sum_{n:\ t_i - W \le \tau_n < t_i} e_n$ |
| `ofiq_side_W` | pre × at | multiples of median depth | $\text{side}_i\cdot\text{OFI}_i(W)/\bar D_s$, where $\bar D_s$ is the **train** median of `depth` for instrument $s$ (`feature_params.json`) |

### 5.3 Time since the last LO and the last MO (topic feature 3)

| Column | Class | Unit | Rule |
|---|---|---|---|
| `dt_lo_opp_ms` | pre | ms | Time since the last change (price or size) of the best quote **on the side the trade hits**: the ask for buys, the bid for sells. $t_i - \max\{\tau_n < t_i : (a_n, q^a_n) \ne (a_{n-1}, q^a_{n-1})\}$ for a buy, and the same on the bid side for a sell. This is the age of the most recent limit-order event at the queue being consumed. |
| `dt_lo_any_ms` | pre | ms | `qage` = time since the last NBBO update on either side. |
| `dt_mo_ms` | pre | ms | $t_i - \max_{j:\,\text{tlast}_j < t_i} \text{tlast}_j$: time since the previous market order (event) finished. If there is no earlier event since 09:35, it is $t_i - $ 09:35 and `mo_censored` = True. This never occurs in the sample. |
| `log_dt_lo_opp`, `log_dt_lo_any`, `log_dt_mo` | pre | log ms | $\ln(1 + \text{ms})$. The raw durations are heavily right-skewed. |

### 5.4 Prior limit-order churn (topic feature 4)

| Column | Class | Unit | Equation |
|---|---|---|---|
| `churn_1s` | pre | round lots | $\sum_{n:\ t_i - 1\text{s} \le \tau_n < t_i} (\lvert\Delta q^b_n\rvert + \lvert\Delta q^a_n\rvert)$ (Person 1). It does not separate adds from cancels. |
| `nquote_1s` | pre | count | Number of NBBO updates in $[t_i - 1\text{s}, t_i)$ (Person 1). |
| `churn_rel_1s` | pre | multiples of depth | `churn_1s / depth`, top-of-book turnover relative to the standing book. |

### 5.5 Depth (the Guide's main conditioning variable)

| Column | Class | Unit | Rule |
|---|---|---|---|
| `bsize`, `asize` | pre | round lots | NBBO sizes strictly before $t_i$ |
| `depth` | pre | round lots | $D_i = q^b_{i^-} + q^a_{i^-}$ (Guide definition) |
| `log_depth` | pre | log lots | $\ln D_i$ |
| `depth_opp` | pre × at | round lots | The queue the trade hits: $q^a$ for buys, $q^b$ for sells |
| `low_depth` | pre | bool | **Primary low-depth indicator (rolling).** $\mathbb 1[D_i \le Q_{0.25}(\mathcal R_i)]$, where $\mathcal R_i = \{D_j : \text{same sym and date},\ t_i - 30\text{ min} \le t_j < t_i\}$ is the pre-trade depth of earlier events in the previous 30 minutes. The quantile uses linear interpolation. Events with the same timestamp as $i$ are excluded. Before 10:05 the window expands from 09:35. Nothing is fitted, so no information crosses a split. |
| `depth_rel_roll` | pre | log ratio | $\ln\big(D_i / \text{median}(\mathcal R_i)\big)$, the continuous companion of `low_depth` |
| `nroll` | pre | count | $\lvert\mathcal R_i\rvert$, the number of reference observations (diagnostic) |
| `low_depth_roll10` | pre | bool | Same as `low_depth` with a 10-minute window (pre-registered robustness check) |
| `low_depth_static` | pre | bool | $\mathbb 1[D_i \le Q_{0.25}(D \mid s)]$, with the 25th percentile per instrument on **train** in-sample rows (robustness) |
| `low_depth_tod` | pre | bool | $\mathbb 1[D_i \le Q_{0.25}(D \mid s, b)]$, train percentile per instrument × bucket: "shallow for this time of day" (robustness) |
| `depth_rel_tod` | pre | log ratio | $\ln\big(D_i / \text{median}_{\text{train}}(D \mid s, b)\big)$, continuous, with the static intraday depth pattern removed |

**Why the primary indicator is rolling (team decision, 2026-12-05).**
- A fixed train threshold does not adapt to level shifts. The test week (COVID sell-off) has a different depth regime, so under a fixed threshold the indicator's meaning would drift exactly where the model is evaluated.
- A trader judges "shallow" relative to the recent book, not relative to a two-week-old percentile.
- The rolling indicator uses only earlier data from the same day, so it needs no fitting.
- It also absorbs most of the intraday depth pattern. On train in-sample rows, the static indicator falls from 52% of events in the first bucket to 21% in the last, while the rolling share stays within 26–33% across buckets (`table_1_sample.csv`, panel B). That makes the rolling indicator far less collinear with the bucket dummies, which is what the "depth beyond time of day" test needs.
- It is stable across splits. The share flagged by the static train threshold rises from 33.6% (train) to 39.6% (validation; 56% for MU) and 63.9% in the test week. That last figure is a covariate-only check: pre-trade depth, no outcomes. The rolling share is 29.7%, 30.6% and 30.1%.
- What it measures is *transient* shallowness relative to the last 30 minutes. A book that is persistently thin all afternoon is not flagged. `log_depth` and the static indicators cover that level effect.

**Discreteness.** For AMZN, NFLX and TSLA, $D$ takes only a few values (2–4 lots), so the ≤ rule flags 33–36% of their train rows rather than 25%. For the large-tick names it flags 19–24%. Table 1 reports the realized shares, and `depth_rel_roll` is the tie-free alternative.

### 5.6 Additional state variables

| Column | Class | Unit | Rule | Why |
|---|---|---|---|---|
| `spread_bps` | pre | bps | $10^4 (a-b)/m$ | Wider spreads mean less competitive liquidity provision and more adverse selection (Glosten-Milgrom). |
| `spread_ticks` | pre | ticks | $(a-b)/\$0.01$ | 1 tick = tick-constrained (large-tick) state. |
| `qimb_side` | pre × at | [−1, 1] | $\text{side}_i\,(q^b - q^a)/(q^b + q^a)$ | Queue imbalance predicts the next mid move (Cartea, Donnelly & Jaimungal; Gould & Bonart). Positive = thin opposite queue. |
| `size_to_opp` | at × pre | ratio | $\text{size}_i / (100\cdot\text{depth\_opp}_i)$ | Share of the displayed queue the order consumes; values > 1 walk the book. |
| `rv_W` | pre | bps | $10^4\sqrt{\sum_{n:\,t_i-W\le\tau_n<t_i} (\Delta m_n)^2}\,/\,m_{t_i^-}$, mid changes summed exactly in half-cents | Pre-trade volatility; impact scales with volatility in most empirical models. |
| `ret_W` / `ret_side_W` | pre (× at) | bps | $10^4(\ln m_{t_i^-} - \ln m_{(t_i-W)^-})$, and × side | Whether the trade chases (+) or fades (−) the recent price move. |
| `nupd_W` | pre | count | NBBO updates in $[t_i - W, t_i)$ | Quote activity. |

## 6. Look-ahead safeguards (audit trail)

1. **Quotes.** Every pre-trade quote is the last NBBO record with `time < t_i`: an as-of join at $t_i - 1$ ns in `build_events.q`, and `bin` at $t_i - 1$ ns in `book_features.q`. Verified independently against raw NBBO: `01_data/spot_check.py` (24 events) and `pull_book_features.py --check` (60 events × 14 features: 40 on 2020-02-03 and 20 across 11 dates).
2. **Trades.** Earlier events enter prior-flow features only if their last print is before $t_i$. Verified by brute force on 300 events (`tofi`, `nmo`, `dt_mo`; 0 mismatches).
3. **Outcomes.** `y_h` uses only the quote at $t_i + h$. It is never an input. Horizons stay within the session (events end by 15:55, max $h$ = 5 min), so they stay within the date and therefore within the split.
4. **Fitted quantities.** The static percentiles and medians (`feature_params.json`) and the baseline coefficients use train in-sample rows only. The primary `low_depth` uses a rolling window of strictly earlier same-day events, so nothing is fitted.
   Verified by brute force on 350 events, 50 of them sharing a timestamp with another event (0 mismatches).
5. **Holdout.** `table_1_sample.csv` reports only counts and coverage for the test split. `fit_baseline.py` never reads test rows.
