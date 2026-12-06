"""Constant-impact baseline (Topic 10, Handoff 02, Person 2).

Model (one regression per instrument s, fitted on train in-sample rows only):

    y_i = alpha_s + lambda_s * x_i + e_i
    y_i = 10,000 * (mid_{t_i + h} / mid_{t_i^-} - 1)    bps, h = primary horizon (60 s)
    x_i = side_i * size_i / 1,000                       signed thousand shares

Loss: squared error (OLS), no weights, no winsorization, no other preprocessing.
lambda_s is in bps per 1,000 signed shares. It is per instrument because a share of AMZN
($2,000) and a share of BAC ($35) are not the same quantity of order flow.

Benchmarks scored on the same rows: `zero` (y_hat = 0) and `intercept_only` (y_hat = train mean of y
for the instrument).

Standard errors: HC1 (heteroskedasticity-robust) and CR1 clustered by trading date. Outcome windows of
nearby events overlap, so errors are correlated within a day; the date-clustered SE is the honest one,
but with 10 training days it is itself noisy.

Usage:   python fit_baseline.py
Outputs: baseline_coefficients.csv, baseline_validation.csv (train and validation metrics; the test
         split is never read by this script beyond its row filter).
"""
import json
import os

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
SPLITS = json.load(open(os.path.join(HERE, "splits.json")))
PRIMARY = SPLITS["primary_horizon"]
HORIZONS = SPLITS["horizons"]


def ols(X, y, clusters):
    """OLS with HC1 and cluster-robust (CR1) covariance. X includes the constant."""
    n, k = X.shape
    XtX_inv = np.linalg.inv(X.T @ X)
    beta = XtX_inv @ X.T @ y
    u = y - X @ beta
    meat = (X * u[:, None] ** 2).T @ X
    v_hc1 = n / (n - k) * XtX_inv @ meat @ XtX_inv
    codes, _ = pd.factorize(clusters)
    G = codes.max() + 1
    S = np.zeros((G, k))
    np.add.at(S, codes, X * u[:, None])
    if G < 2:
        return beta, np.sqrt(np.diag(v_hc1)), np.full(k, np.nan), G
    v_cr1 = G / (G - 1) * (n - 1) / (n - k) * XtX_inv @ (S.T @ S) @ XtX_inv
    return beta, np.sqrt(np.diag(v_hc1)), np.sqrt(np.diag(v_cr1)), G


def metrics(y, yhat):
    e = y - yhat
    return {"n": len(y), "mae_bps": np.mean(np.abs(e)), "rmse_bps": np.sqrt(np.mean(e ** 2))}


def main():
    cols = ["date", "sym", "split", "in_sample", "x"] + [f"y_{h}" for h in HORIZONS]
    df = pd.read_parquet(os.path.join(HERE, "modeling.parquet"), columns=cols)
    df = df[df["in_sample"] & df["split"].isin(["train", "validation"])]   # holdout rows are not loaded

    coefs, evals = [], []
    for h in HORIZONS:
        yc = f"y_{h}"
        d = df[df[yc].notna()]
        preds = {m: pd.Series(np.nan, index=d.index) for m in ("zero", "intercept_only", "constant_impact")}
        for s, g in d.groupby("sym"):
            tr = g[g["split"] == "train"]
            X = np.column_stack([np.ones(len(tr)), tr["x"].to_numpy()])
            beta, se_hc1, se_cl, G = ols(X, tr[yc].to_numpy(), tr["date"].to_numpy())
            coefs.append({"horizon": h, "primary": h == PRIMARY, "sym": s, "n_train": len(tr), "n_days": G,
                          "train_dates": f"{tr['date'].min():%Y-%m-%d}..{tr['date'].max():%Y-%m-%d}",
                          "alpha_bps": beta[0], "alpha_se_hc1": se_hc1[0], "alpha_se_cluster_date": se_cl[0],
                          "lambda_bps_per_1k_sh": beta[1], "lambda_se_hc1": se_hc1[1],
                          "lambda_se_cluster_date": se_cl[1], "lambda_t_cluster_date": beta[1] / se_cl[1]})
            preds["zero"][g.index] = 0.0
            preds["intercept_only"][g.index] = tr[yc].mean()
            preds["constant_impact"][g.index] = beta[0] + beta[1] * g["x"].to_numpy()

        for split in ("train", "validation"):
            m_split = d["split"] == split
            for model, p in preds.items():
                groups = [(s, d.index[m_split & (d["sym"] == s)]) for s in sorted(d["sym"].unique())]
                groups.append(("ALL", d.index[m_split]))
                per_sym = []
                for s, idx in groups:
                    r = metrics(d.loc[idx, yc].to_numpy(), p[idx].to_numpy())
                    if s != "ALL":
                        per_sym.append(r)
                    evals.append({"horizon": h, "primary": h == PRIMARY, "split": split, "model": model, "sym": s,
                                  "dates": f"{d.loc[idx, 'date'].min():%Y-%m-%d}..{d.loc[idx, 'date'].max():%Y-%m-%d}",
                                  **r})
                # equal weight across instruments, so TSLA's row count does not dominate
                evals.append({"horizon": h, "primary": h == PRIMARY, "split": split, "model": model,
                              "sym": "MEAN_OVER_SYMS", "dates": evals[-1]["dates"],
                              "n": sum(r["n"] for r in per_sym),
                              "mae_bps": np.mean([r["mae_bps"] for r in per_sym]),
                              "rmse_bps": np.mean([r["rmse_bps"] for r in per_sym])})

    co = pd.DataFrame(coefs)
    ev = pd.DataFrame(evals)
    # out-of-sample R^2 of each model against the intercept-only benchmark on the same rows
    ref = ev[ev["model"] == "intercept_only"].set_index(["horizon", "split", "sym"])["rmse_bps"]
    ev["r2_vs_intercept"] = 1 - (ev["rmse_bps"] / ev.set_index(["horizon", "split", "sym"]).index.map(ref)) ** 2
    ev.loc[ev["sym"] == "MEAN_OVER_SYMS", "r2_vs_intercept"] = np.nan   # not defined for averaged RMSE
    ev["sample"] = ("in_sample rows (splits.json), y_h not NaN; per-instrument OLS fitted on train; "
                    "ALL = pooled rows; MEAN_OVER_SYMS = equal-weight average of per-instrument metrics")
    co.round(6).to_csv(os.path.join(HERE, "baseline_coefficients.csv"), index=False)
    ev.round(6).to_csv(os.path.join(HERE, "baseline_validation.csv"), index=False)

    pd.set_option("display.width", 200)
    print(co[co["primary"]][["sym", "n_train", "alpha_bps", "lambda_bps_per_1k_sh", "lambda_se_hc1",
                             "lambda_se_cluster_date", "lambda_t_cluster_date"]].round(4).to_string(index=False))
    v = ev[ev["primary"] & (ev["split"] == "validation")]
    print(v.pivot(index="sym", columns="model", values="rmse_bps").round(4).to_string())
    print(v[v["model"] == "constant_impact"][["sym", "n", "mae_bps", "rmse_bps", "r2_vs_intercept"]]
          .round(5).to_string(index=False))


if __name__ == "__main__":
    main()
