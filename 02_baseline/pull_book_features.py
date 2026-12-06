"""Run book_features.q on the course TAQ server for every event in events.parquet.

Usage (CMU VPN on, keyring configured as in notes/00.Keyring_Configuration):
    python pull_book_features.py                     # all dates  -> book_features.parquet/ (one file per date)
    python pull_book_features.py --dates 2020.02.03  # subset     -> book_features_partial.parquet
    python pull_book_features.py --check 10          # re-derive features of 10 random events from raw NBBO
                                                     # (add --file book_features_partial.parquet after a partial run)

Output columns (key: eid): age_bid, age_ask (timedelta), and for w in {1s, 10s, 60s}:
ofiq_w (round lots), rv_w (bps), ret_w (bps), nupd_w (count). Definitions in feature_spec.md.
"""
import argparse
import os
import shutil
import sys
import time

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pykx as kx

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "..", "01_data")
sys.path.insert(0, DATA)
from run_build import connect, load_q  # noqa: E402  (Person 1's connection + q loader)

WINS = {"1s": pd.Timedelta("1s"), "10s": pd.Timedelta("10s"), "60s": pd.Timedelta("60s")}
NS = pd.Timedelta(1, "ns")


def pull_date(ev_d, d):
    """ev_d: events of one date (sym, seq, time, eid). Returns q features keyed by eid."""
    kx.q["e"] = kx.toq(ev_d[["sym", "seq", "time"]].reset_index(drop=True))  # str -> symbol, timedelta -> timespan
    r = kx.q(f"h(bookfx;{d};syms;e;wins;wn)").pd()
    r["sym"] = r["sym"].astype(str)
    out = ev_d[["sym", "seq", "eid"]].merge(r, on=["sym", "seq"], how="left", validate="1:1")
    assert len(out) == len(ev_d) and out["age_bid"].notna().all(), f"{d}: unmatched events"
    out = out.drop(columns=["sym", "seq"])
    # 32-bit storage: modeling.parquet keeps these features in 32 bits anyway (ofiq is integer-valued)
    return out.astype({c: ("float32" if out[c].dtype == "float64" else "int32")
                       for c in out.columns if out[c].dtype in ("float64", "int64")})


def check(n, seed, fname):
    """Independent pandas re-derivation of the q features for n random events."""
    bf = pd.read_parquet(os.path.join(HERE, fname))
    ev = pd.read_parquet(os.path.join(DATA, "events.parquet"), columns=["eid", "date", "sym", "time"])
    pick = ev.merge(bf, on="eid").sample(n, random_state=seed)
    rows = []
    for _, e in pick.iterrows():
        d = e["date"].strftime("%Y.%m.%d")
        t0 = e["time"] - pd.Timedelta("30min")
        raw = kx.q(f"h(rawq;{d};`{e['sym']};{q_span(t0)};{q_span(e['time'])})").pd()
        raw = raw[raw["time"] < e["time"]].reset_index(drop=True)  # strictly pre-trade
        b, a, bs, as_ = raw["bid"], raw["ask"], raw["bsize"].astype(float), raw["asize"].astype(float)
        pb, pa_, pbs, pas = b.shift(), a.shift(), bs.shift(), as_.shift()
        ofi = (bs * (b >= pb) - pbs * (b <= pb) - as_ * (a <= pa_) + pas * (a >= pa_)).iloc[1:]
        valid = (b > 0) & (a >= b)
        lm = np.log(0.5 * (b + a)).where(valid).ffill()
        # server prices are 32-bit reals (2006.32 -> 2006.3199): snap to the half-cent grid
        mid = (np.round(100 * (b + a)) / 200).where(valid).ffill()
        chg_b = (b != pb) | (bs != pbs)
        chg_a = (a != pa_) | (as_ != pas)
        r = {"eid": e["eid"],
             "age_bid_ok": e["time"] - raw["time"][chg_b].iloc[-1] == e["age_bid"],
             "age_ask_ok": e["time"] - raw["time"][chg_a].iloc[-1] == e["age_ask"]}
        for w, td in WINS.items():
            m = raw["time"] >= e["time"] - td
            ofi_w = ofi[m.iloc[1:].values].sum()
            dm = mid.diff()[m]
            before = lm[~m]
            r[f"ofiq_{w}_ok"] = np.isclose(ofi_w, e[f"ofiq_{w}"])
            r[f"rv_{w}_ok"] = np.isclose(1e4 * np.sqrt((dm ** 2).sum()) / mid.iloc[-1], e[f"rv_{w}"], rtol=1e-9, atol=1e-9)
            r[f"ret_{w}_ok"] = np.isclose(1e4 * (lm.iloc[-1] - before.iloc[-1]), e[f"ret_{w}"], atol=1e-6)
            r[f"nupd_{w}_ok"] = m.sum() == e[f"nupd_{w}"]
        rows.append(r)
    out = pd.DataFrame(rows).set_index("eid")
    pd.set_option("display.width", 250)
    print(out.to_string())
    print("\nALL PASS" if out.all().all() else "\nFAILURES PRESENT")


def q_span(td):
    ns = int(td.value)
    return f"0D{ns // 3_600_000_000_000:02d}:{ns // 60_000_000_000 % 60:02d}:{ns // 1_000_000_000 % 60:02d}.{ns % 1_000_000_000:09d}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dates", default="all")
    ap.add_argument("--check", type=int, default=0)
    ap.add_argument("--seed", type=int, default=46982)
    ap.add_argument("--file", default="book_features.parquet", help="feature file to check")
    args = ap.parse_args()

    connect()
    load_q(os.path.join(DATA, "build_events.q"))   # rawq (for --check)
    load_q(os.path.join(HERE, "book_features.q"))  # bookfx, syms, wins, wn
    if args.check:
        return check(args.check, args.seed, args.file)

    ev = pd.read_parquet(os.path.join(DATA, "events.parquet"), columns=["eid", "date", "sym", "seq", "time"])
    dates = sorted(ev["date"].unique())
    if args.dates != "all":
        keep = {pd.Timestamp(d.replace(".", "-")) for d in args.dates.split(",")}
        dates = [d for d in dates if d in keep]
    sfx = "" if args.dates == "all" else "_partial"
    path = os.path.join(HERE, f"book_features{sfx}.parquet")   # directory, one file per date
    shutil.rmtree(path + ".tmp", ignore_errors=True)
    os.makedirs(path + ".tmp")
    for d in dates:
        t0 = time.time()
        out = pull_date(ev[ev["date"] == d], pd.Timestamp(d).strftime("%Y.%m.%d"))
        pq.write_table(pa.Table.from_pandas(out, preserve_index=False),
                       os.path.join(path + ".tmp", f"{pd.Timestamp(d):%Y-%m-%d}.parquet"), compression="zstd")
        print(f"{pd.Timestamp(d):%Y-%m-%d}: {len(out):>9,} events  {time.time() - t0:5.1f}s", flush=True)
    shutil.rmtree(path, ignore_errors=True)
    os.replace(path + ".tmp", path)


if __name__ == "__main__":
    main()
