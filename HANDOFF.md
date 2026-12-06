# Topic 10 handoff log

| Step | From → To | Status |
|---|---|---|
| 01 Data & Kdb+/q (`01_data/`) | Person 1 → Person 2 | accepted 2026-12-05 |
| 02 Features & baseline (`02_baseline/`) | Person 2 → Person 3 | **delivered 2026-12-05, awaiting Person 3 acceptance** |

---

# HANDOFF 02: Person 2 → Person 3 (Features & baseline)

Status: delivered. Please confirm receipt and run the acceptance check below.

## Files (`02_baseline/`)

| File | What it is |
|---|---|
| `feature_spec.md` | **Read this first.** Equation, unit and timing class (clock / pre / at / post) for every column, plus the look-ahead audit trail. |
| `splits.json` | Split dates, primary horizon, sample rules, and pre-registered choices (primary metric, secondary horizon, low-depth definition). |
| `modeling.parquet` | **Not in git: regenerate with `python build_features.py` (offline, ~45 s).** 6,707,610 rows × 80 cols (915 MB), all splits. Filter `in_sample` for the common row set: 6,653,666 rows, with no missing feature on them. The content hash below confirms an exact rebuild. |
| `build_features.py` | Event table + q features → `modeling.parquet`, `feature_params.json`, `table_1_sample.csv`. Offline, about 45 s. |
| `fit_baseline.py` | Constant-impact OLS per instrument → `baseline_coefficients.csv`, `baseline_validation.csv`. Offline, about 20 s. Never reads test rows. |
| `book_features.q` | Person 2's q analytics on raw NBBO: side-specific LO age, Cont-Kukanov-Stoikov OFI, realized vol, prior return, update counts. Strictly pre-trade. |
| `pull_book_features.py` | Runs `book_features.q` for every date → `book_features.parquet`. `--check N` re-derives the features from raw NBBO in pandas. |
| `book_features.parquet/` | Output of the q step: a directory with one file per date (220 MB in total, largest file 26 MB), keyed by `eid`. Numeric columns are stored in 32 bits, as in `modeling.parquet`. `pull_log.txt` is its run log. |
| `feature_params.json` | Every quantity fitted on train in-sample rows (static depth percentiles and medians). |
| `table_1_sample.csv` | Table 1. Panel A: split × instrument. Panel B: split × time bucket. The test split shows counts and coverage only. |
| `baseline_coefficients.csv` | α, λ, HC1 and date-clustered SEs per instrument × horizon (train). |
| `baseline_validation.csv` | MAE, RMSE and R² vs intercept-only, per instrument, pooled (`ALL`) and equal-weight (`MEAN_OVER_SYMS`), for train and validation and all horizons. Benchmarks: `zero`, `intercept_only`. |
| `accept_handoff01.py` | Person 2's acceptance check of Handoff 01. |

## Run order

```bash
cd 02_baseline
python accept_handoff01.py --rebuild        # Handoff 01 acceptance (--rebuild needs VPN)
python pull_book_features.py                # q features from raw NBBO, ~18 min, needs VPN
python pull_book_features.py --check 20     # independent pandas re-derivation, needs VPN
python build_features.py                    # offline, ~45 s
python fit_baseline.py                      # offline, ~20 s
```

Environment: conda env `wrds` (numpy 2.x, pandas, pyarrow 25, pykx), as in Handoff 01. The last two steps need only pandas, numpy and pyarrow.

**Data location and versions.** Everything is in the GitHub repo except `modeling.parquet`, which is a deterministic build artifact (`.gitignore`).
- `01_data/events.parquet/` and `02_baseline/book_features.parquet/` are directories with one file per trading date, so every file stays under GitHub's 100 MB limit. `pd.read_parquet(<directory>)` reads all dates in order.
- Starting from a fresh clone, `python build_features.py && python fit_baseline.py` rebuilds every Handoff 02 output with no server access. Check the result against the fingerprints below.

## Decisions (team-confirmed 2026-12-05, frozen in `splits.json`)

| Item | Decision |
|---|---|
| Primary horizon | **60 s**. Secondary (robustness): **5 s**. |
| Splits | Train 02-03..02-14 (10 days), validation 02-18..02-21 (4 days), test 02-24..02-28 (5 days). By date, contiguous, chronological. The test week is a **regime-shift (COVID) holdout**. |
| Sample | `prevalid & ok_60s & ~xs_60s & time ≥ 09:36`. Stale, locked, tick-signed, odd-lot, ISO and mixed-timestamp events are **kept and flagged**. |
| Low depth (primary) | **Rolling**: depth ≤ 25th percentile of the same instrument's pre-trade depth over the previous 30 min of the same day. Robustness: 10-min window, and static train percentiles (per instrument, per instrument × bucket). Rationale in `feature_spec.md` §5.5. |
| Primary metric | Validation and test MAE/RMSE, **equal-weighted over the 7 instruments** (`MEAN_OVER_SYMS`). Pooled and per-instrument results are also reported. |
| Baseline | $y = \alpha_s + \lambda_s x + e$, fitted per instrument by OLS on train. $y$ is in bps and $x$ = side × size / 1,000 (signed thousand shares). The fit is per instrument because a share of AMZN and a share of BAC are not comparable order flow. |

## Topic features → columns

| Topic feature | Columns |
|---|---|
| Intraday time buckets | `bucket` (13 half-hour buckets, 0 = 09:35–10:00), `bucket_label`, `tod_min` |
| Prior order-flow imbalance × sign of current order | Trade-based `tofi_side_{1s,10s,60s}`; quote-based (CKS) `ofiq_side_{1s,10s,60s}` |
| Time since the last LO / last MO | `log_dt_lo_opp` (age of the queue being hit), `log_dt_lo_any`, `log_dt_mo`, plus raw `*_ms` |
| Volume of prior LO churn | `churn_1s`, `churn_rel_1s`, `nquote_1s` |
| Depth (Guide) | `depth`, `log_depth`, `low_depth` (primary), `depth_rel_roll`, robustness variants |
| Additional state | `spread_bps`, `qimb_side`, `size_to_opp`, `rv_{w}`, `ret_side_{w}`, `nmo_{w}`, `nupd_{w}` |

## Headline numbers

- **Baseline λ (60 s, train)** is positive for all 7 instruments, with date-clustered t = 4.1–14.4. Values in bps per 1,000 signed shares: AMZN 3.17, BAC 0.19, CSCO 0.43, MU 0.49, NFLX 1.75, ORCL 0.35, TSLA 6.85.
- **Validation, 60 s, `MEAN_OVER_SYMS` RMSE**: constant impact 9.928, zero 9.935, intercept-only 9.939 bps. Constant impact beats intercept-only for 7/7 instruments and zero for 6/7. TSLA is the exception: its train drift, α = −0.97 bps, does not carry over.
- The out-of-sample R² of signed volume alone is small at 60 s (0.06–0.5% per instrument) and larger at short horizons (1 s RMSE 2.004 vs 2.051). Most of the 60 s variance is unrelated price movement, and that is the bar the time- and depth-varying models must clear.
- **Coverage**: in-sample is 99.1% (train), 99.2% (validation) and 99.3% (test) of events.

## Person 3 accepts when

1. Running `python build_features.py && python fit_baseline.py` on a fresh clone gives byte-identical outputs:

   | Output | Fingerprint |
   |---|---|
   | `modeling.parquet` | `pd.util.hash_pandas_object(df, index=False)` → sha256 `144aba5ef155a0ff4de8b4e990a34b964149dc33239a736fae7ab70a4bd4b6f8` |
   | `baseline_coefficients.csv` | sha256 `2eb94cb8ebafd965086e6123a4cafbff95600485b2923c5fe467416d922ff08f` |
   | `baseline_validation.csv` | sha256 `c61d0d90f992952d2aa74c3dd80e2de8cc896a4bb493d16875a57b243c8fc1bc` |
   | `feature_params.json` | sha256 `bbec0f15b36c7a052faacc47d7718ef7b421f39ec7fa54263d5c1cc248592deb` |
   | `table_1_sample.csv` | sha256 `15d67c8df485772cc29164102e8998d387d912e96ec08ea53f865001e207f72b` |

2. Each date has exactly one split, and the order is train → validation → test (asserted in `build_features.py`).
3. All candidate models use `in_sample` rows. No feature is missing on them (asserted).
4. Test outcomes are not used for feature or model selection. Table 1 shows only counts and coverage for the test split.

## Look-ahead safeguards already verified

- **Quotes.** Pre-trade quotes come strictly before the first print. Verified against raw NBBO by Person 1's spot check (24 events) and `pull_book_features.py --check` (60 events × 14 q features: 40 on 2020-02-03 and 20 across 11 dates, including the COVID week; all pass).
- **Prior-flow features.** They use only events whose last print is before $t_i$. Brute-force checks: 1,200 values for `tofi`, `nmo` and `dt_mo`, and 350 events for rolling depth, including same-timestamp events. 0 mismatches.
- **Fitted quantities.** Static thresholds come from train only. The rolling `low_depth` is not fitted. Outcomes never cross 16:00, so each one stays inside its own date and split.

## Open issues for Person 3

1. **Intercept / drift.** α picks up train-period drift that does not generalize: TSLA at 60 s, and at 300 s the zero benchmark beats constant impact. Decide on train and validation only whether models keep a per-instrument α, use α = 0, or add main effects only.
2. **Window choice.** Several features come in 1 s / 10 s / 60 s versions. Choose on train and validation, and freeze the choice before scoring the test set.
3. **Main effects.** Every $z$ in $\lambda(z)$ should also enter as a main effect: $y = \alpha + \delta' z + x(\lambda_0 + \lambda' z) + e$. Then $z \cdot x$ is not standing in for a level effect of $z$.
4. **Uncertainty.** 60 s outcome windows of nearby events overlap, so errors are correlated within a day. Cluster by date, or use a day-block bootstrap. Only 10 train days means few clusters.
5. **Small-tick depth.** AMZN, NFLX and TSLA show 2–4 lots of displayed depth, because odd lots are invisible in the 2020 NBBO, and `low_depth` flags 33–36% of their rows. Consider reporting the depth effect separately for large-tick (BAC, CSCO, MU, ORCL) and small-tick names, and use `depth_rel_roll` as the tie-free check.
6. **Refit before test.** State in `evaluation_plan.md` whether frozen models are refitted on train + validation before scoring the test week.
7. **Heavy tails.** Raw `dt_*_ms`, `churn_1s` and `size_to_opp` are right-skewed. Prefer the log versions, or winsorize at train quantiles if they enter linearly.

---

# HANDOFF 01: Person 1 → Person 2 (Data & Kdb+/q)

Status: delivered by Person 1, **accepted by Person 2 on 2026-12-05**.

Acceptance record (Person 2):
- `02_baseline/accept_handoff01.py --rebuild`: 36/36 checks pass. The q rebuild of 2020-02-03 reproduces `events_sample.parquet` cell by cell. `eid` is unique, `side` ∈ {±1}, `qtime < time` holds for every row, the mid, spread, depth and qage identities hold, `qt_h ≤ time + h`, and counts match `data_qa.csv`.
- `spot_check.py 12` passes on the sample date. `spot_check.py 12 2027 events.parquet` passes on 12 events drawn from all dates, including the COVID week.
- Notes back to Person 1 (no rebuild needed):
  - Server prices are 32-bit reals (2006.32 is stored as 2006.3199). Person 2 snaps quotes to the $0.01 grid and mids to the $0.005 grid.
  - The parquet files need pyarrow ≥ ~20. pyarrow 19 (base anaconda) fails with "Repetition level histogram size mismatch". The `wrds` env (pyarrow 25.0.1) works.

## Files (`01_data/`)

| File | What it is |
|---|---|
| `build_events.q` | All q analytics: parameters, `evt` (event construction, server side), `rawqa` / `evtqa` (QA counts), `coverage` (30-minute coverage), `strictfx` (strict vs naive quote-match diagnostic), `rawq` (raw NBBO for spot checks). |
| `run_build.py` | Runner: connects, loads the q file, runs `evt` for every date, writes the outputs below. |
| `spot_check.py` | Acceptance check: re-derives the pre-trade quote and `mid_60s` from raw NBBO for random events. |
| `events.parquet/` | Full event table, one row per aggressive lit trade event, 19 days × 7 symbols. A directory with one file per date; read it with `pd.read_parquet("events.parquet")`. |
| `events_sample.parquet` | 2020-02-03, all symbols, same schema. |
| `data_dictionary.md` | Columns, units, timing (pre / at / post), rules, flags, limitations. **Read this first.** |
| `data_qa.csv` | Counts by date × sym: raw → regular session → window → off-exchange / bad-condition drops → eligible prints → events → flags. |
| `coverage_30min.csv` | Usable-event share, median depth, spread and quote age by sym × 30-minute bucket × date. |
| `build_log.txt` | Runtime log of the last full build. |

## Headline numbers (full build)

- 23.6M raw prints → 20.8M in the 09:35–15:55 window → 6.77M off-exchange dropped → 14.05M eligible lit prints → **6,707,610 events** (100 µs merge). `events.parquet/` has 49 columns and is a directory of 19 per-date files (388 MB in total, largest 41 MB; split by Person 2 on 2026-12-06 for GitHub, contents unchanged).
- 0 duplicate IDs, 0 missing pre-trade quotes, 0 unknown signs, and `qtime < time` for every row.
- `spot_check.py 12` passes all checks (pre-trade quote, depth, `mid_60s`, `nquote_1s` and `churn_1s` re-derived from raw NBBO).
- Sanity check: mean signed impact `side × 10,000 × (mid_h / mid − 1)` is positive for every symbol and horizon, and rises with the horizon. At 60 s it is about 0.7–1.3 bps for most symbols and 3.6 bps for TSLA.

## Environment

- CMU VPN on, with keyring configured as in `notes/00.Keyring_Configuration.ipynb` (service `tpr-mscf-kx.tepper.cmu.edu`).
- Python packages: `pykx`, `keyring`, `pandas`, `pyarrow`, `numpy`. On Mohan's Mac these are in the conda env `wrds`.
- Reading the parquet files needs only `pandas` + `pyarrow`, with no server access.

## Run order

```bash
cd 01_data
python run_build.py                     # full rebuild, ~20 min, needs VPN
python run_build.py --dates 2020.02.03  # quick single-day rebuild
python spot_check.py 10                 # acceptance check (needs VPN + events_sample.parquet)
```

Parameters are at the top of `build_events.q`: `syms`, `cs`, `win`, `hz`/`hn`, `gap`, `maxage`.

## Team decisions already applied

- Data: course TAQ server, all 19 days, all 7 symbols.
- Event = same-sign prints with gaps ≤ 100 µs merged into one aggressive order (a sweep counts once).
- Odd lots and ISO prints kept (`oddlot`, `iso` flags). Off-exchange (`ex="D"`) dropped.
- Stale and locked quotes are flagged, not dropped.
- Event window stays at 09:35–15:55 (no opening-minutes bucket).
- Added prior limit-order churn features `nquote_1s` and `churn_1s` (1 s window, strictly pre-trade) for the "LO churn" explanatory variable in the topic description.

## Open issues for Person 2 / team

1. **Primary horizon** (1s / 5s / 30s / 60s / 300s) must be fixed before anyone looks at holdout results.
2. **COVID week** (02-24 … 02-28) will fall in the test set under a chronological split. Decide whether to treat it as a stress test.
3. Modeling filters to decide: drop `locked`? drop `stale`? drop `oddlot` (robustness)? drop `smethod != quote`?
4. **Size skew:** TSLA is the largest share of events. Consider per-symbol weighting or reporting per-symbol results.
