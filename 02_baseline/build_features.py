"""Turn the event table into the modeling sample (Topic 10, Handoff 02, Person 2).

Inputs   ../01_data/events.parquet/      (Person 1, one row per aggressive lit trade event; one file per date)
         book_features.parquet/          (pull_book_features.py, q features from raw NBBO; one file per date)
         splits.json                     (split dates, primary horizon, sample rules)
Outputs  modeling.parquet                one row per event, all splits, with `split` and `in_sample`
                                         (build artifact, not in git: rebuilt in ~45 s; content hash in HANDOFF.md)
         feature_params.json             every quantity fitted on train in-sample rows
         table_1_sample.csv              Table 1 (holdout: counts and coverage only)

Usage    python build_features.py

Timing convention (see feature_spec.md): every feature uses information strictly before the
event's first print ("pre"), the conditioning trade itself ("at"), or the clock. Outcomes
("post") are only the y_* columns.
"""
import json
import os

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "..", "01_data")

SPLITS = json.load(open(os.path.join(HERE, "splits.json")))
HORIZONS = SPLITS["horizons"]
PRIMARY = SPLITS["primary_horizon"]
SESSION_OPEN = pd.Timedelta("09:30:00")
EVENT_START = pd.Timedelta("09:35:00")            # first event time in events.parquet
WARMUP_END = pd.Timedelta("09:36:00")             # longest look-back window is 60 s
BUCKET_EDGES = pd.to_timedelta(["09:35:00"] + [f"{h:02d}:{m:02d}:00" for h in range(10, 16) for m in (0, 30)]
                               + ["15:55:00"])    # 13 buckets: 09:35-10:00, 10:00-10:30, ..., 15:30-15:55
TRADE_WINDOWS = {"1s": pd.Timedelta("1s"), "10s": pd.Timedelta("10s"), "60s": pd.Timedelta("60s")}
Q_WINDOWS = ["1s", "10s", "60s"]
LOW_DEPTH_Q = 0.25                                # low depth = at or below the 25th percentile
ROLL_PRIMARY = "30min"                            # rolling depth reference window (pre-registered)
ROLL_ROBUST = "10min"                             # robustness window
STALE = pd.Timedelta("1s")

EVENT_COLS = ["eid", "date", "sym", "seq", "time", "tlast", "side", "smethod", "size", "nprint", "iso", "oddlot",
              "bid", "ask", "bsize", "asize", "qage", "mid", "prevalid", "locked", "nside", "nquote_1s", "churn_1s"] \
             + [f"{p}_{h}" for h in HORIZONS for p in ("mid", "ok", "xs")]


def half_cent(p):
    """Snap a price that is a multiple of $0.005 to that grid (server prices are 32-bit reals)."""
    return np.round(p * 200.0) / 200.0


def assign_split(dates):
    split = pd.Series(pd.NA, index=dates.index, dtype="object")
    for name, s in SPLITS["splits"].items():
        split[dates.between(pd.Timestamp(s["start"]), pd.Timestamp(s["end"]))] = name
    return split


def check_splits(df):
    """Each date in exactly one split; splits ordered train < validation < test; day counts as declared."""
    by_date = df.groupby("date")["split"].agg(["nunique", "first"])
    assert (by_date["nunique"] == 1).all() and by_date["first"].notna().all(), "a date is in zero or two splits"
    order = by_date["first"].map({"train": 0, "validation": 1, "test": 2})
    assert order.is_monotonic_increasing, "splits are not chronological"
    for name, s in SPLITS["splits"].items():
        assert (by_date["first"] == name).sum() == s["n_days"], f"{name}: day count differs from splits.json"


def trade_flow_features(g):
    """Prior market-order (event) flow for one sym x date, strictly before each event's first print.

    An earlier event j counts as observed at event i only if its LAST print is strictly before i's first
    print (tlast_j < time_i). Window W covers prior events with time_j >= time_i - W.
    """
    t = g["time"].to_numpy().astype("int64")
    tl = np.maximum.accumulate(g["tlast"].to_numpy().astype("int64"))  # latest end among events 0..j
    hi = np.searchsorted(tl, t, side="left")          # events [0, hi) ended strictly before time_i
    sv = np.concatenate([[0.0], np.cumsum(g["side"].to_numpy() * g["size"].to_numpy(dtype=float))])
    vv = np.concatenate([[0.0], np.cumsum(g["size"].to_numpy(dtype=float))])
    out = {}
    for w, td in TRADE_WINDOWS.items():
        lo = np.minimum(np.searchsorted(t, t - td.value, side="left"), hi)
        vol = vv[hi] - vv[lo]
        out[f"tofi_{w}"] = np.divide(sv[hi] - sv[lo], vol, out=np.zeros_like(vol), where=vol > 0)
        out[f"nmo_{w}"] = hi - lo
    last_end = np.where(hi > 0, tl[np.maximum(hi - 1, 0)], EVENT_START.value)
    out["dt_mo_ms"] = (t - last_end) / 1e6
    out["mo_censored"] = hi == 0                        # no prior event since 09:35: dt_mo is a lower bound
    return pd.DataFrame(out, index=g.index)


def rolling_depth(g, window):
    """Rolling reference for depth, one sym x date: pre-trade depth of earlier events of the same day with
    time in [t - window, t). closed='left' excludes the event itself and any event with the same timestamp.
    Before 09:35 + window the window is expanding from 09:35 (first event of the day)."""
    s = pd.Series(g["depth"].to_numpy(dtype=float), index=g["date"].iloc[0] + g["time"])
    r = s.rolling(window, closed="left")
    return pd.DataFrame({"q25": r.quantile(LOW_DEPTH_Q, interpolation="linear").to_numpy(),
                         "med": r.median().to_numpy(), "n": r.count().fillna(0).to_numpy()}, index=g.index)


def main():
    ev = pd.read_parquet(os.path.join(DATA, "events.parquet"), columns=EVENT_COLS)
    bf = pd.read_parquet(os.path.join(HERE, "book_features.parquet"))
    n_raw = len(ev)
    ev = ev.merge(bf, on="eid", how="left", validate="1:1")
    assert len(ev) == n_raw and ev["age_ask"].notna().all(), "book_features.parquet does not cover every event"
    ev = ev.sort_values(["date", "sym", "seq"], ignore_index=True)

    # ---------------- keys, split, sample ----------------
    ev["split"] = assign_split(ev["date"])
    check_splits(ev)
    ev["in_sample"] = (ev["prevalid"] & ev[f"ok_{PRIMARY}"] & ~ev[f"xs_{PRIMARY}"] & (ev["time"] >= WARMUP_END))

    # ---------------- outcomes (post) ----------------
    mid = half_cent(ev["mid"])
    assert (np.abs(ev["mid"] * 200 - np.round(ev["mid"] * 200)) < 0.05).all(), "mid is off the half-cent grid"
    for h in HORIZONS:
        y = 1e4 * (half_cent(ev[f"mid_{h}"]) / mid - 1.0)
        ev[f"y_{h}"] = y.where(ev[f"ok_{h}"] & ~ev[f"xs_{h}"] & ev["prevalid"])
    ev["y"] = ev[f"y_{PRIMARY}"]

    # ---------------- conditioning trade (at) ----------------
    ev["x"] = ev["side"] * ev["size"] / 1e3                      # signed thousand shares
    ev["tick_sign"] = ev["smethod"] != "quote"
    ev["mixed_ts"] = ev["nside"] > 1
    ev["stale"] = ev["qage"] > STALE

    # ---------------- clock ----------------
    ev["tod_min"] = (ev["time"] - SESSION_OPEN) / pd.Timedelta("1min")
    ev["bucket"] = np.searchsorted(BUCKET_EDGES.values, ev["time"].values, side="right") - 1
    ev["bucket"] = ev["bucket"].clip(0, len(BUCKET_EDGES) - 2).astype("int8")   # 15:55:00 exactly -> last bucket
    labels = [f"{a.components.hours:02d}:{a.components.minutes:02d}-{b.components.hours:02d}:{b.components.minutes:02d}"
              for a, b in zip(BUCKET_EDGES[:-1], BUCKET_EDGES[1:])]
    ev["bucket_label"] = pd.Categorical.from_codes(ev["bucket"], labels)

    # ---------------- top of book (pre) ----------------
    bid, ask = np.round(ev["bid"] * 100) / 100, np.round(ev["ask"] * 100) / 100   # penny grid
    ev["mid"] = mid
    ev["spread_bps"] = 1e4 * (ask - bid) / mid
    ev["spread_ticks"] = np.round((ask - bid) * 100).astype("int32")
    ev["depth"] = (ev["bsize"] + ev["asize"]).astype("int32")             # round lots (Guide definition)
    ev["log_depth"] = np.log(ev["depth"].clip(lower=1))
    ev["depth_opp"] = np.where(ev["side"] > 0, ev["asize"], ev["bsize"]).astype("int32")   # queue the trade hits
    ev["qimb_side"] = ev["side"] * (ev["bsize"] - ev["asize"]) / ev["depth"].clip(lower=1)
    ev["size_to_opp"] = ev["size"] / (100.0 * ev["depth_opp"].clip(lower=1))  # at x pre: share of displayed queue

    # ---------------- time since the last LO / MO (pre) ----------------
    ms = pd.Timedelta("1ms")
    ev["dt_lo_opp_ms"] = np.where(ev["side"] > 0, ev["age_ask"] / ms, ev["age_bid"] / ms)
    ev["dt_lo_any_ms"] = ev["qage"] / ms
    flow = ev.groupby(["date", "sym"], sort=False, group_keys=False)[["time", "tlast", "side", "size"]] \
             .apply(trade_flow_features)
    ev = ev.join(flow)
    for c in ("dt_lo_opp", "dt_lo_any", "dt_mo"):
        ev[f"log_{c}"] = np.log1p(ev[f"{c}_ms"])

    # ---------------- prior order flow (pre), signed by the current trade ----------------
    for w in TRADE_WINDOWS:
        ev[f"tofi_side_{w}"] = ev["side"] * ev[f"tofi_{w}"]

    # ---------------- train-only fitted quantities ----------------
    tr = ev[(ev["split"] == "train") & ev["in_sample"]]
    params = {
        "fitted_on": {"split": "train", "rows": int(len(tr)),
                      "dates": [str(tr["date"].min().date()), str(tr["date"].max().date())]},
        "low_depth_q": LOW_DEPTH_Q,
        "depth_q25_by_sym": tr.groupby("sym")["depth"].quantile(LOW_DEPTH_Q).to_dict(),
        "depth_median_by_sym": tr.groupby("sym")["depth"].median().to_dict(),
        "depth_q25_by_sym_bucket": {f"{s}|{b}": v for (s, b), v in
                                    tr.groupby(["sym", "bucket"])["depth"].quantile(LOW_DEPTH_Q).items()},
        "depth_median_by_sym_bucket": {f"{s}|{b}": v for (s, b), v in
                                       tr.groupby(["sym", "bucket"])["depth"].median().items()},
    }
    # primary low-depth indicator: rolling, same sym and day, strictly earlier events (no fitting)
    by = ev.groupby(["date", "sym"], sort=False, group_keys=False)[["date", "time", "depth"]]
    roll = by.apply(rolling_depth, ROLL_PRIMARY)
    ev["low_depth"] = ev["depth"] <= roll["q25"]
    ev["depth_rel_roll"] = np.log(ev["depth"].clip(lower=1) / roll["med"])
    ev["nroll"] = roll["n"].astype("int64")
    ev["low_depth_roll10"] = ev["depth"] <= by.apply(rolling_depth, ROLL_ROBUST)["q25"]
    # robustness: static thresholds fitted on train in-sample rows
    key = ev["sym"] + "|" + ev["bucket"].astype(str)
    ev["low_depth_static"] = ev["depth"] <= ev["sym"].map(params["depth_q25_by_sym"])
    ev["low_depth_tod"] = ev["depth"] <= key.map(params["depth_q25_by_sym_bucket"])
    ev["depth_rel_tod"] = np.log(ev["depth"].clip(lower=1) / key.map(params["depth_median_by_sym_bucket"]))
    dbar = ev["sym"].map(params["depth_median_by_sym"])
    for w in Q_WINDOWS:
        ev[f"ofiq_side_{w}"] = ev["side"] * ev[f"ofiq_{w}"] / dbar        # CKS OFI in units of median depth
        ev[f"ret_side_{w}"] = ev["side"] * ev[f"ret_{w}"]
    ev["churn_rel_1s"] = ev["churn_1s"] / ev["depth"].clip(lower=1)

    # ---------------- write ----------------
    cols = (["eid", "date", "sym", "seq", "time", "split", "in_sample", "y", "x"]
            + [f"y_{h}" for h in HORIZONS]
            + ["side", "size", "tod_min", "bucket", "bucket_label",
               "mid", "spread_bps", "spread_ticks", "bsize", "asize", "depth", "log_depth", "depth_opp",
               "low_depth", "depth_rel_roll", "nroll", "low_depth_roll10",
               "low_depth_static", "low_depth_tod", "depth_rel_tod", "qimb_side", "size_to_opp",
               "dt_lo_opp_ms", "dt_lo_any_ms", "dt_mo_ms", "log_dt_lo_opp", "log_dt_lo_any", "log_dt_mo", "mo_censored",
               "nquote_1s", "churn_1s", "churn_rel_1s"]
            + [f"{p}_{w}" for w in TRADE_WINDOWS for p in ("tofi", "tofi_side", "nmo")]
            + [f"{p}_{w}" for w in Q_WINDOWS for p in ("ofiq", "ofiq_side", "rv", "ret", "ret_side", "nupd")]
            + ["stale", "locked", "tick_sign", "oddlot", "iso", "nprint", "mixed_ts"])
    out = ev[cols]
    # every candidate model must be able to use the same rows: no missing feature in the sample
    feat = [c for c in cols if not c.startswith("y")]
    nan = out.loc[out["in_sample"], feat].isna().sum()
    assert (nan == 0).all(), f"missing features in sample rows: {nan[nan > 0].to_dict()}"
    # storage: features in 32-bit (ample precision); keys, outcomes, x and mid stay 64-bit
    keep64 = {"seq", "y", "x", "mid"} | {f"y_{h}" for h in HORIZONS}
    small = {c: ("float32" if out[c].dtype == "float64" else "int32") for c in cols
             if c not in keep64 and out[c].dtype in ("float64", "int64")}
    out = out.astype(small)
    out.to_parquet(os.path.join(HERE, "modeling.parquet"), index=False, compression="zstd")
    json.dump(params, open(os.path.join(HERE, "feature_params.json"), "w"), indent=1, default=float)
    table_1(ev).to_csv(os.path.join(HERE, "table_1_sample.csv"), index=False)
    print(f"modeling.parquet: {len(out):,} rows x {out.shape[1]} cols, in_sample {out['in_sample'].sum():,}")
    print(out.groupby("split", sort=False)["in_sample"].agg(["size", "sum"]).to_string())


def table_1(ev):
    """Table 1. Panel A: split x sym. Panel B: split x time bucket.
    Validation and train report distributions; the test split reports counts and coverage only."""
    rows = []
    for panel, by in (("A: by instrument", "sym"), ("B: by time bucket", "bucket_label")):
        for split, d in ev.groupby("split", sort=False):
            groups = list(d.groupby(by, observed=True)) + [("ALL", d)]
            for k, g in groups:
                s = g[g["in_sample"]]
                r = {"panel": panel, "split": split, "group": k,
                     "dates": f"{g['date'].min():%Y-%m-%d}..{g['date'].max():%Y-%m-%d}",
                     "n_days": g["date"].nunique(), "events": len(g), "in_sample": len(s),
                     "coverage_pct": round(100 * len(s) / len(g), 2)}
                if split != "test":
                    r.update({
                        "y_mean_bps": s["y"].mean(), "y_sd_bps": s["y"].std(),
                        "y_p01_bps": s["y"].quantile(.01), "y_p99_bps": s["y"].quantile(.99),
                        "signed_y_mean_bps": (s["side"] * s["y"]).mean(),
                        "buy_share": (s["side"] > 0).mean(),
                        "size_median_sh": s["size"].median(), "size_p99_sh": s["size"].quantile(.99),
                        "depth_median_lots": s["depth"].median(), "spread_median_bps": s["spread_bps"].median(),
                        "low_depth_share": s["low_depth"].mean(),
                        "low_depth_static_share": s["low_depth_static"].mean(),
                        "dt_lo_opp_median_ms": s["dt_lo_opp_ms"].median(), "dt_mo_median_ms": s["dt_mo_ms"].median(),
                        "churn_1s_median_lots": s["churn_1s"].median(),
                    })
                rows.append(r)
    t = pd.DataFrame(rows)
    num = t.select_dtypes("float").columns
    t[num] = t[num].round(4)
    return t


if __name__ == "__main__":
    main()
