"""Acceptance spot check (Person 2): re-derive pre-trade quote and 60s outcome from raw NBBO.

For N random events in events_sample.parquet, pull the raw nbbo rows around the event
from the server and check, independently of build_events.q's as-of joins, that
  (1) the stored pre-trade quote is the LAST nbbo record with time STRICTLY before the event,
  (2) mid_60s is the mid of the LAST nbbo record with time <= event time + 60s,
  (3) nquote_1s / churn_1s equal the count / sum(|d bsize|+|d asize|) of nbbo updates
      with time in [event time - 1s, event time).

Usage:  python spot_check.py [N] [seed] [parquet file, default events_sample.parquet]
"""
import os
import sys

import numpy as np
import pandas as pd
import pykx as kx

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from run_build import HERE, connect, load_q  # noqa: E402

N = int(sys.argv[1]) if len(sys.argv) > 1 else 10
SEED = int(sys.argv[2]) if len(sys.argv) > 2 else 46982


def q_span(td):
    """pandas Timedelta -> q timespan literal."""
    ns = int(td.value)
    return f"0D{ns // 3_600_000_000_000:02d}:{ns // 60_000_000_000 % 60:02d}:{ns // 1_000_000_000 % 60:02d}.{ns % 1_000_000_000:09d}"


def main():
    connect()
    load_q(os.path.join(HERE, "build_events.q"))
    ev = pd.read_parquet(os.path.join(HERE, sys.argv[3] if len(sys.argv) > 3 else "events_sample.parquet"))
    pick = ev.sample(N, random_state=SEED)
    rows = []
    for _, e in pick.iterrows():
        d = e["date"].strftime("%Y.%m.%d")
        t0, t1 = q_span(e["time"] - pd.Timedelta("5min")), q_span(e["time"] + pd.Timedelta("61s"))
        raw = kx.q(f"h(rawq;{d};`{e['sym']};{t0};{t1})").pd()
        raw["dsz"] = raw["bsize"].diff().abs() + raw["asize"].diff().abs()
        win = raw[(raw["time"] >= e["time"] - pd.Timedelta("1s")) & (raw["time"] < e["time"])]
        pre = raw[raw["time"] < e["time"]].iloc[-1]
        post = raw[raw["time"] <= e["time"] + pd.Timedelta("60s")].iloc[-1]
        rows.append({
            "eid": e["eid"], "time": e["time"], "side": e["side"], "size": e["size"],
            "pre_qtime_ok": pre["time"] == e["qtime"] and pre["time"] < e["time"],
            "pre_bidask_ok": np.isclose(pre["bid"], e["bid"]) and np.isclose(pre["ask"], e["ask"]),
            "pre_depth_ok": pre["bsize"] + pre["asize"] == e["depth"],
            "mid60_ok": np.isclose(0.5 * (post["bid"] + post["ask"]), e["mid_60s"]),
            "nquote_ok": len(win) == e["nquote_1s"],
            "churn_ok": np.isclose(win["dsz"].sum(), e["churn_1s"]),
            "same_ns_quote_skipped": bool((raw["time"] == e["time"]).any()),
        })
    out = pd.DataFrame(rows)
    pd.set_option("display.width", 200)
    print(out.to_string(index=False))
    checks = ["pre_qtime_ok", "pre_bidask_ok", "pre_depth_ok", "mid60_ok", "nquote_ok", "churn_ok"]
    print("\nALL PASS" if out[checks].all().all() else "\nFAILURES PRESENT")


if __name__ == "__main__":
    main()
