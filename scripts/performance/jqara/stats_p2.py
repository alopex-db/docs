#!/usr/bin/env python3
"""P2 latency aggregation from raw per-query times (four pre-specified comparisons, Holm).

Primary unit: block (round) p50, excluding warmup round 0.
Family D (4 comparisons, Holm):
  fulltext: alopex vs sqlite, alopex vs postgres
  vector:   alopex vs sqlite, alopex vs postgres
"""
from __future__ import annotations
import json, os, sys
from itertools import product
import numpy as np
import pandas as pd

SEED = 20261204
NBOOT = 10_000
NPERM = 10_000
ALPHA = 0.05
# smallest difference of interest is 10% of p50
REL_MIN = 0.10

RAW = sys.argv[1] if len(sys.argv) > 1 else "latency_raw.csv"
OUT = sys.argv[2] if len(sys.argv) > 2 else "stats_p2.json"

def percentile(x, q):
    return float(np.percentile(np.asarray(x, dtype=float), q))

def median(x):
    return float(np.median(np.asarray(x, dtype=float)))

def bootstrap_stat(vals, stat, rng, nboot=NBOOT):
    vals = np.asarray(vals, dtype=float)
    idx = rng.integers(0, vals.size, size=(nboot, vals.size))
    boots = np.apply_along_axis(stat, 1, vals[idx])
    lo, hi = np.percentile(boots, [2.5, 97.5])
    return float(lo), float(hi), boots

def perm_p_mean(d, rng, nperm=NPERM):
    d = np.asarray(d, dtype=float)
    obs = abs(d.mean())
    signs = rng.choice([-1.0, 1.0], size=(nperm, d.size))
    p = float(((np.abs((signs * d).mean(1)) >= obs - 1e-15).sum() + 1) / (nperm + 1))
    return p

def perm_p_median(d, rng, nperm=NPERM):
    d = np.asarray(d, dtype=float)
    obs = abs(median(d))
    signs = rng.choice([-1.0, 1.0], size=(nperm, d.size))
    meds = np.median(signs * d, axis=1)
    p = float(((np.abs(meds) >= obs - 1e-15).sum() + 1) / (nperm + 1))
    return p

def holm(rows, pkey="p_perm_mean", alpha=ALPHA):
    ok = [r for r in rows if pkey in r]
    order = sorted(range(len(ok)), key=lambda i: ok[i][pkey])
    m = len(ok)
    stop = False
    adj_prev = 0.0
    for rank, i in enumerate(order):
        adj = min(1.0, max(adj_prev, ok[i][pkey] * (m - rank)))
        adj_prev = adj
        ok[i]["p_holm"] = adj
        if not stop and ok[i][pkey] <= alpha / (m - rank):
            ok[i]["holm_reject_at_0.05"] = True
        else:
            stop = True
            ok[i]["holm_reject_at_0.05"] = False
    return rows

def tukey_mask(x):
    x = np.asarray(x, dtype=float)
    q1, q3 = np.percentile(x, [25, 75])
    iqr = q3 - q1
    lo, hi = q1 - 1.5 * iqr, q3 + 1.5 * iqr
    return (x >= lo) & (x <= hi), float(lo), float(hi)

def block_stats(seconds):
    s = np.asarray(seconds, dtype=float)
    ms = s * 1000.0
    mask, flo, fhi = tukey_mask(ms)
    return {
        "n": int(s.size),
        "n_tukey_kept": int(mask.sum()),
        "n_tukey_excluded": int((~mask).sum()),
        "tukey_fence_ms": [flo, fhi],
        "p50_ms": median(ms),
        "p95_ms": percentile(ms, 95),
        "p99_ms": percentile(ms, 99),
        "min_ms": float(ms.min()),
        "max_ms": float(ms.max()),
        "iqr_ms": float(np.percentile(ms, 75) - np.percentile(ms, 25)),
        "p50_ms_tukey": median(ms[mask]) if mask.any() else None,
        "p95_ms_tukey": percentile(ms[mask], 95) if mask.sum() >= 2 else None,
    }

df = pd.read_csv(RAW)
assert list(df.columns) == ["round", "system", "op", "pos", "q_id", "seconds", "n_results"]

systems = ["alopex", "postgres", "sqlite"]
ops = ["fulltext", "vector"]

# per-block from raw
blocks = []
for (rd, sys_, op), g in df.groupby(["round", "system", "op"], sort=True):
    st = block_stats(g["seconds"].to_numpy())
    st.update({
        "round": int(rd),
        "system": sys_,
        "op": op,
        "n_results_zero": int((g["n_results"] == 0).sum()),
        "n_results_lt_k": int((g["n_results"] < 100).sum()),
        "n_results_min": int(g["n_results"].min()),
        "n_results_max": int(g["n_results"].max()),
    })
    blocks.append(st)

scored = [b for b in blocks if b["round"] >= 1]
assert len(scored) == 60, len(scored)

def series(sys_, op, key="p50_ms", scored_only=True):
    src = scored if scored_only else blocks
    rows = sorted([b for b in src if b["system"] == sys_ and b["op"] == op], key=lambda b: b["round"])
    return np.array([b[key] for b in rows], dtype=float), [b["round"] for b in rows]

rng_master = np.random.default_rng(SEED)

summaries = {}
round_table = []
for sys_ in systems:
    for op in ops:
        p50, rounds = series(sys_, op, "p50_ms")
        p95, _ = series(sys_, op, "p95_ms")
        p99, _ = series(sys_, op, "p99_ms")
        p50_t, _ = series(sys_, op, "p50_ms_tukey")
        p50_all, rounds_all = series(sys_, op, "p50_ms", scored_only=False)
        # bootstrap CIs (independent streams derived from master via spawn-like hashes)
        rng = np.random.default_rng(SEED)
        lo50, hi50, _ = bootstrap_stat(p50, np.median, rng)
        rng = np.random.default_rng(SEED + 1)
        lo95, hi95, _ = bootstrap_stat(p95, np.median, rng)
        rng = np.random.default_rng(SEED + 2)
        lo99, hi99, _ = bootstrap_stat(p99, np.median, rng)
        rng = np.random.default_rng(SEED + 3)
        lo50t, hi50t, _ = bootstrap_stat(p50_t, np.median, rng)
        key = f"{sys_}:{op}"
        summaries[key] = {
            "system": sys_,
            "op": op,
            "n_rounds_scored": int(p50.size),
            "rounds_scored": [int(r) for r in rounds],
            "block_p50_ms": [float(x) for x in p50],
            "block_p95_ms": [float(x) for x in p95],
            "block_p99_ms": [float(x) for x in p99],
            "block_p50_ms_tukey": [float(x) for x in p50_t],
            "median_of_p50_ms": median(p50),
            "median_of_p50_ms_ci95": [lo50, hi50],
            "min_of_p50_ms": float(p50.min()),
            "max_of_p50_ms": float(p50.max()),
            "iqr_of_p50_ms": float(np.percentile(p50, 75) - np.percentile(p50, 25)),
            "median_of_p95_ms": median(p95),
            "median_of_p95_ms_ci95": [lo95, hi95],
            "min_of_p95_ms": float(p95.min()),
            "max_of_p95_ms": float(p95.max()),
            "median_of_p99_ms": median(p99),
            "median_of_p99_ms_ci95": [lo99, hi99],
            "min_of_p99_ms": float(p99.min()),
            "max_of_p99_ms": float(p99.max()),
            "median_of_p50_ms_tukey": median(p50_t),
            "median_of_p50_ms_tukey_ci95": [lo50t, hi50t],
            "warmup_round0_p50_ms": float(p50_all[0]),
            "n_queries_per_block": 50 if op == "fulltext" else 1667,
        }
        for b in sorted([b for b in blocks if b["system"] == sys_ and b["op"] == op], key=lambda b: b["round"]):
            round_table.append({
                "round": b["round"],
                "warmup": b["round"] == 0,
                "system": sys_,
                "op": op,
                "p50_ms": b["p50_ms"],
                "p95_ms": b["p95_ms"],
                "p99_ms": b["p99_ms"],
                "p50_ms_tukey": b["p50_ms_tukey"],
                "n_tukey_excluded": b["n_tukey_excluded"],
                "n_results_zero": b["n_results_zero"],
                "n_results_lt_k": b["n_results_lt_k"],
            })

# Family D comparisons (x - y): alopex vs sqlite, alopex vs postgres, per op
family_d = []
for op in ops:
    for x_sys, y_sys in [("alopex", "sqlite"), ("alopex", "postgres")]:
        x, _ = series(x_sys, op, "p50_ms")
        y, _ = series(y_sys, op, "p50_ms")
        d = x - y
        ratio = x / y
        rng = np.random.default_rng(SEED)
        mean_lo, mean_hi, _ = bootstrap_stat(d, np.mean, rng)
        rng = np.random.default_rng(SEED + 10)
        med_lo, med_hi, _ = bootstrap_stat(d, np.median, rng)
        # geometric mean of ratios: exp(mean(log ratio))
        log_r = np.log(ratio)
        rng = np.random.default_rng(SEED + 20)
        glo, ghi, _ = bootstrap_stat(log_r, np.mean, rng)
        gmean = float(np.exp(log_r.mean()))
        gci = [float(np.exp(glo)), float(np.exp(ghi))]
        rng = np.random.default_rng(SEED)
        p_mean = perm_p_mean(d, rng)
        rng = np.random.default_rng(SEED + 30)
        p_med = perm_p_median(d, rng)
        sd = float(d.std(ddof=1))
        med_x, med_y = median(x), median(y)
        band = REL_MIN * med_y  # 10% of y's median-of-p50
        if mean_lo > -band and mean_hi < band:
            verdict = f"mean-diff CI within ±{REL_MIN:.0%} of y median-of-p50 (practically equivalent within the pre-specified margin)"
        elif mean_lo <= 0 <= mean_hi:
            verdict = "mean-diff CI includes 0 (difference not detected)"
        else:
            verdict = "mean-diff CI excludes 0"
        family_d.append({
            "comparison": f"{op}: {x_sys} vs {y_sys}",
            "op": op,
            "x": x_sys,
            "y": y_sys,
            "n_rounds": int(d.size),
            "median_of_p50_x_ms": med_x,
            "median_of_p50_y_ms": med_y,
            "paired_diff_ms": [float(v) for v in d],
            "mean_diff_ms": float(d.mean()),
            "mean_diff_ci95_ms": [mean_lo, mean_hi],
            "median_diff_ms": median(d),
            "median_diff_ci95_ms": [med_lo, med_hi],
            "geomean_ratio_x_over_y": gmean,
            "geomean_ratio_ci95": gci,
            "effect_size_mean_over_sd": (float(d.mean() / sd) if sd > 0 else None),
            "p_perm_mean": p_mean,
            "p_perm_median": p_med,
            "wins_x": int((d > 0).sum()),
            "wins_y": int((d < 0).sum()),
            "ties": int((d == 0).sum()),
            "min_diff_ms_plan": band,
            "ci_reading": verdict,
        })

def exact_perm_p_mean(d):
    d = np.asarray(d, dtype=float)
    obs = abs(d.mean())
    n = d.size
    ext = 0
    for signs in product([-1.0, 1.0], repeat=n):
        if abs((d * np.array(signs)).mean()) >= obs - 1e-15:
            ext += 1
    return (ext + 1) / (2 ** n + 1), ext, 2 ** n

for r in family_d:
    p_ex, ext, tot = exact_perm_p_mean(r["paired_diff_ms"])
    r["p_perm_mean_exact"] = p_ex
    r["p_perm_mean_exact_extreme"] = ext
    r["p_perm_mean_exact_n"] = tot
    r["p_perm_mean"] = p_ex  # n=10: use exact enumeration for Holm

holm(family_d)

# Descriptive only (not tested): sqlite vs postgres
descriptive = []
for op in ops:
    for x_sys, y_sys in [("sqlite", "postgres")]:
        x, _ = series(x_sys, op, "p50_ms")
        y, _ = series(y_sys, op, "p50_ms")
        d = x - y
        ratio = x / y
        log_r = np.log(ratio)
        descriptive.append({
            "comparison": f"{op}: {x_sys} vs {y_sys}",
            "note": "not in family D; numbers only, no test",
            "n_rounds": int(d.size),
            "median_of_p50_x_ms": median(x),
            "median_of_p50_y_ms": median(y),
            "mean_diff_ms": float(d.mean()),
            "median_diff_ms": median(d),
            "geomean_ratio_x_over_y": float(np.exp(log_r.mean())),
        })

# n_results overall (scored rounds)
nr = {}
scored_df = df[df["round"] >= 1]
for (sys_, op), g in scored_df.groupby(["system", "op"]):
    nr[f"{sys_}:{op}"] = {
        "rows": int(len(g)),
        "n_results_zero": int((g["n_results"] == 0).sum()),
        "n_results_lt_k": int((g["n_results"] < 100).sum()),
        "n_results_eq_k": int((g["n_results"] == 100).sum()),
        "n_results_min": int(g["n_results"].min()),
        "n_results_max": int(g["n_results"].max()),
        "unique_q_ids": int(g["q_id"].nunique()),
    }

# tukey exclusion totals
tukey_tot = {}
for sys_ in systems:
    for op in ops:
        xs = [b["n_tukey_excluded"] for b in scored if b["system"] == sys_ and b["op"] == op]
        ns = [b["n"] for b in scored if b["system"] == sys_ and b["op"] == op]
        tukey_tot[f"{sys_}:{op}"] = {
            "blocks": len(xs),
            "queries_excluded_sum": int(sum(xs)),
            "queries_total": int(sum(ns)),
        }

out = {
    "meta": {
        "raw": os.path.abspath(RAW),
        "seed": SEED,
        "nboot": NBOOT,
        "nperm": NPERM,
        "warmup_round_excluded": 0,
        "scored_rounds": list(range(1, 11)),
        "primary_metric": "median of block p50 (per-query closed-loop latency), n=10 scored rounds",
        "family_D_comparisons": 4,
        "holm_alpha": ALPHA,
        "p_perm": "(# as extreme + 1) / (NPERM + 1), sign-flip of mean of paired block-p50 differences",
        "bootstrap": "resample the 10 block statistics with replacement, 10000 times",
        "tukey": "within-block, on per-query times in ms; fence = Q1-1.5IQR .. Q3+1.5IQR; side table only",
        "percentile": "numpy default (linear interpolation)",
        "clock": "time.perf_counter, closed loop (next query starts after previous returns)",
    },
    "summaries": summaries,
    "family_D": family_d,
    "descriptive_not_tested": descriptive,
    "round_table": round_table,
    "n_results_scored": nr,
    "tukey_totals_scored": tukey_tot,
}

# json-friendly floats
class Enc(json.JSONEncoder):
    def default(self, o):
        if isinstance(o, (np.floating,)):
            return float(o)
        if isinstance(o, (np.integer,)):
            return int(o)
        return super().default(o)

with open(OUT, "w") as f:
    json.dump(out, f, ensure_ascii=False, indent=2, cls=Enc)
print("wrote", OUT)

# pretty print main tables
def fms(x, nd=4):
    return f"{x:.{nd}f}"

print("\n=== median-of-p50 (scored n=10) ===")
print("system,op,median_p50,ci_lo,ci_hi,min,max,median_p95,p95_lo,p95_hi,median_p99,warmup_p50,tukey_median_p50")
for sys_ in systems:
    for op in ops:
        s = summaries[f"{sys_}:{op}"]
        print(",".join(map(str, [
            sys_, op,
            fms(s["median_of_p50_ms"]),
            fms(s["median_of_p50_ms_ci95"][0]),
            fms(s["median_of_p50_ms_ci95"][1]),
            fms(s["min_of_p50_ms"]),
            fms(s["max_of_p50_ms"]),
            fms(s["median_of_p95_ms"]),
            fms(s["median_of_p95_ms_ci95"][0]),
            fms(s["median_of_p95_ms_ci95"][1]),
            fms(s["median_of_p99_ms"]),
            fms(s["warmup_round0_p50_ms"]),
            fms(s["median_of_p50_ms_tukey"]),
        ])))

print("\n=== family D ===")
for r in family_d:
    print(r["comparison"],
          "mean_diff", fms(r["mean_diff_ms"]), r["mean_diff_ci95_ms"],
          "median_diff", fms(r["median_diff_ms"]), r["median_diff_ci95_ms"],
          "geomean", fms(r["geomean_ratio_x_over_y"], 4), r["geomean_ratio_ci95"],
          "p_mean", r["p_perm_mean"], "p_med", r["p_perm_median"],
          "p_holm", r.get("p_holm"), "reject", r.get("holm_reject_at_0.05"),
          r["ci_reading"])
