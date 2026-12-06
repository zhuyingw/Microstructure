"""Run build_events.q against the course TAQ server and write parquet outputs.

Usage (CMU VPN on, keyring configured as in notes/00.Keyring_Configuration):
    python run_build.py                      # all 19 dates
    python run_build.py --dates 2020.02.03   # subset (comma separated)

Outputs (next to this script):
    events.parquet/         one row per aggressive lit trade event; a directory with one file per
                            date (each < 100 MB, so it fits GitHub). Read it with pd.read_parquet(dir).
    events_sample.parquet   all instruments, sample date only (same schema)
    data_qa.csv             raw / eligible / matched / excluded counts by date x sym
    coverage_30min.csv      usable-event coverage by sym x 30-minute bucket
"""
import argparse
import os
import shutil
import time

import keyring
import pyarrow as pa
import pyarrow.parquet as pq
import pykx as kx

HERE = os.path.dirname(os.path.abspath(__file__))
HOST = "tpr-mscf-kx.tepper.cmu.edu"
SAMPLE_DATE = "2020.02.03"


def load_q(path):
    """Load a q script statement by statement (q's \\l cannot handle paths with spaces)."""
    stmts, cur = [], []
    for line in open(path):
        line = line.rstrip("\n")
        if not line.strip() or line.lstrip().startswith("/"):
            continue  # blank line or full-line comment
        if line[0] in " \t" and cur:
            cur.append(line)  # continuation of the previous statement
        else:
            if cur:
                stmts.append("\n".join(cur))
            cur = [line]
    if cur:
        stmts.append("\n".join(cur))
    for s in stmts:
        kx.q(s)


def connect():
    u = keyring.get_password(HOST, "__andrewid__")
    p = keyring.get_password(HOST, u)
    kx.q('{h::`$":tcps://' + HOST + ':5000:",x}', (u + ":" + p).encode())


def to_pandas(tbl):
    df = tbl.pd()
    df["eid"] = df["sym"].astype(str) + "|" + df["date"].dt.strftime("%Y-%m-%d") + "|" + df["seq"].astype(str).str.zfill(7)
    return df


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dates", default="all")
    args = ap.parse_args()

    connect()
    load_q(os.path.join(HERE, "build_events.q"))
    dates = kx.q("h\"date\"").py() if args.dates == "all" else None
    dates = [d.strftime("%Y.%m.%d") for d in dates] if dates else args.dates.split(",")

    # a partial run (--dates) never overwrites the full-sample deliverables
    sfx = "" if args.dates == "all" else "_partial"
    out = lambda name, ext: os.path.join(HERE, f"{name}{sfx}.{ext}")
    ev_dir = out("events", "parquet")
    tmp = ev_dir + ".tmp"
    shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(tmp)

    qa, cov = [], []
    for d in dates:
        t0 = time.time()
        kx.q(f"e:h(evt;{d};syms;hz;hn;cs;win;gap)")
        kx.q(f"qa:(h(rawqa;{d};syms;cs;win)) lj `date`sym xkey evtqa[e;maxage]")
        qa.append(kx.q("qa").pd())
        cov.append(kx.q("update date:first e`date from coverage[e;maxage]").pd())
        df = to_pandas(kx.q("e"))
        tbl = pa.Table.from_pandas(df, preserve_index=False)
        pq.write_table(tbl, os.path.join(tmp, f"{d.replace('.', '-')}.parquet"), compression="zstd")
        if d == SAMPLE_DATE:
            pq.write_table(tbl, out("events_sample", "parquet"), compression="zstd")
        print(f"{d}: {len(df):>9,} events  {time.time()-t0:5.1f}s", flush=True)
    shutil.rmtree(ev_dir, ignore_errors=True)
    os.replace(tmp, ev_dir)  # only replace the deliverable after a complete run

    import pandas as pd
    pd.concat(qa).to_csv(out("data_qa", "csv"), index=False)
    pd.concat(cov).to_csv(out("coverage_30min", "csv"), index=False)


if __name__ == "__main__":
    main()
