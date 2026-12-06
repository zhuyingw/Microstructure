"""Acceptance check for Handoff 01 (Person 1 -> Person 2), run by Person 2.

Guide criteria:
  (a) the q code reproduces the sample,
  (b) the sample has a unique event ID and a valid trade sign,
  (c) for a few trades, depth and spread come from quotes observable strictly
      before the trade, and the outcome uses the documented price and horizon.

(c) is spot_check.py in 01_data (re-derives quotes from raw NBBO on the server).
This script covers (a), (b) and the table-wide invariants behind (c):

  offline  : schema, sample == full file restricted to the sample date, unique eid,
             side in {-1,+1}, qtime < time, qt_h <= time + h, mid/sprd/depth/qage
             identities, event window, counts agree with data_qa.csv.
  --rebuild: re-runs build_events.q on the server for the sample date and
             compares the result to events_sample.parquet cell by cell (needs VPN).

Usage:  python accept_handoff01.py [--rebuild]
"""
import argparse
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "..", "01_data")
SAMPLE_DATE = pd.Timestamp("2020-02-03")
HORIZONS = {"1s": "1s", "5s": "5s", "30s": "30s", "60s": "60s", "300s": "300s"}
WIN = (pd.Timedelta("09:35:00"), pd.Timedelta("15:55:00"))

results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))


def invariants(ev, tag):
    n = len(ev)
    check(f"{tag}: eid unique", ev["eid"].is_unique, f"{n:,} rows")
    check(f"{tag}: eid == SYM|DATE|seq", (ev["eid"] == ev["sym"] + "|" + ev["date"].dt.strftime("%Y-%m-%d")
                                         + "|" + ev["seq"].astype(str).str.zfill(7)).all())
    check(f"{tag}: side in {{-1,+1}}", ev["side"].isin([-1, 1]).all(),
          f"{(~ev['side'].isin([-1, 1])).sum()} bad")
    check(f"{tag}: qtime < time (strict pre-trade quote)", (ev["qtime"] < ev["time"]).all())
    check(f"{tag}: qage == time - qtime", (ev["qage"] == ev["time"] - ev["qtime"]).all())
    check(f"{tag}: mid == (bid+ask)/2", np.allclose(ev["mid"], 0.5 * (ev["bid"] + ev["ask"])))
    check(f"{tag}: sprd == ask-bid", np.allclose(ev["sprd"], ev["ask"] - ev["bid"]))
    check(f"{tag}: depth == bsize+asize", (ev["depth"] == ev["bsize"] + ev["asize"]).all())
    check(f"{tag}: time in 09:35-15:55", ev["time"].between(*WIN).all())
    check(f"{tag}: time <= tlast", (ev["time"] <= ev["tlast"]).all())
    for h, td in HORIZONS.items():
        td = pd.Timedelta(td)
        ok = (ev[f"qt_{h}"] <= ev["time"] + td).all() & (~ev[f"xs_{h}"]).all()
        check(f"{tag}: qt_{h} <= time+{h}, no session crossing", ok)
    # seq is 0..n-1 in time order within sym x date
    g = ev.groupby(["date", "sym"], sort=False)
    check(f"{tag}: seq contiguous and time-ordered",
          (g["seq"].diff().fillna(1) == 1).all() and (g["time"].diff().dropna() >= pd.Timedelta(0)).all())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rebuild", action="store_true", help="re-run build_events.q for the sample date (needs VPN)")
    args = ap.parse_args()

    full = pd.read_parquet(os.path.join(DATA, "events.parquet"))
    samp = pd.read_parquet(os.path.join(DATA, "events_sample.parquet"))
    qa = pd.read_csv(os.path.join(DATA, "data_qa.csv"), parse_dates=["date"])

    check("schema: sample == full (names, order, dtypes)", list(samp.dtypes.items()) == list(full.dtypes.items()))
    sub = full[full["date"] == SAMPLE_DATE].reset_index(drop=True)
    try:
        pd.testing.assert_frame_equal(sub, samp.reset_index(drop=True))
        check("sample == full file restricted to 2020-02-03", True, f"{len(samp):,} rows")
    except AssertionError as e:
        check("sample == full file restricted to 2020-02-03", False, str(e)[:200])

    invariants(samp, "sample")
    invariants(full, "full")

    cnt = full.groupby(["date", "sym"]).size().rename("n").reset_index().merge(qa[["date", "sym", "events"]])
    check("event counts == data_qa.csv by date x sym", (cnt["n"] == cnt["events"]).all(),
          f"{full['date'].nunique()} dates x {full['sym'].nunique()} syms, {len(full):,} events")

    if args.rebuild:
        import pykx as kx
        sys.path.insert(0, DATA)
        from run_build import connect, load_q, to_pandas
        connect()
        load_q(os.path.join(DATA, "build_events.q"))
        kx.q(f"e:h(evt;{SAMPLE_DATE:%Y.%m.%d};syms;hz;hn;cs;win;gap)")
        reb = to_pandas(kx.q("e"))[samp.columns]
        reb = reb.astype(samp.dtypes.to_dict())
        try:
            pd.testing.assert_frame_equal(reb.reset_index(drop=True), samp.reset_index(drop=True))
            check("q rebuild of 2020-02-03 reproduces events_sample.parquet", True, f"{len(reb):,} rows")
        except AssertionError as e:
            check("q rebuild of 2020-02-03 reproduces events_sample.parquet", False, str(e)[:300])

    nfail = sum(not ok for _, ok, _ in results)
    print(f"\n{len(results) - nfail}/{len(results)} checks passed" + ("" if nfail else "  -> ALL PASS"))
    sys.exit(1 if nfail else 0)


if __name__ == "__main__":
    main()
