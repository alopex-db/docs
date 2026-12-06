"""Shared data loading for the JQaRA search harness."""
import os, re, json, hashlib
import numpy as np
import pandas as pd
from ranx import Qrels, Run, evaluate

ROOT = os.environ.get("SR_ROOT", os.path.join(os.path.dirname(os.path.abspath(__file__)), "work"))
DATA = os.path.join(ROOT, "data")
JQARA_REV = "e8016f8cf40f2fd51145be618ebc5a0963831d42"
METRICS = ["ndcg@10", "mrr@10", "ndcg@100", "mrr@100"]


def load_test():
    df = pd.read_parquet(os.path.join(DATA, "jqara-test.parquet"))
    df["pid"] = df["passage_row_id"].astype(str)
    # Corpus: unique passage_row_id. Official evaluator feeds f"{title} {text}".
    corp = df.drop_duplicates("pid")[["pid", "title", "text"]].copy()
    corp["doc"] = corp["title"] + " " + corp["text"]
    # consistency: same pid -> same title/text everywhere
    chk = df.groupby("pid").agg(n_t=("title", "nunique"), n_x=("text", "nunique"))
    assert (chk.n_t == 1).all() and (chk.n_x == 1).all(), "pid with differing text"
    corp = corp.sort_values("pid", key=lambda s: s.astype(np.int64)).reset_index(drop=True)
    corp["id"] = np.arange(len(corp), dtype=np.int64)  # dense integer id used in all DBs
    pid2id = dict(zip(corp.pid, corp.id))
    q = df.drop_duplicates("q_id")[["q_id", "question"]].sort_values("q_id").reset_index(drop=True)
    cands = {qid: [pid2id[p] for p in g.pid] for qid, g in df.groupby("q_id", sort=True)}
    qrels = {qid: {p: 1 for p, l in zip(g.pid, g.label) if l == 1} for qid, g in df.groupby("q_id", sort=True)}
    return corp, q, cands, qrels


def qrels_obj(qrels):
    return Qrels(qrels)


def run_from_ids(run_ids, corp_pids, name):
    """run_ids: {qid: [(int_id, score), ...]} -> ranx Run keyed by passage_row_id.
    Queries with no results get an empty dict (ranx scores them 0)."""
    d = {}
    for qid, lst in run_ids.items():
        d[qid] = {corp_pids[i]: float(s) for i, s in lst}
    return d


def eval_run(qrels, run_dict, name):
    # ranx needs every query present; queries with empty results -> dummy doc with score 0 not relevant
    rd = {}
    for qid in qrels:
        r = run_dict.get(qid) or {}
        rd[qid] = r if r else {"__none__": 0.0}
    run = Run(rd, name=name)
    agg = evaluate(Qrels(qrels), run, METRICS)
    # per-query values keyed by q_id (ranx stores them on the Run; return_mean=False gives an unkeyed array)
    per_q = {qid: float(v) for qid, v in run.scores["ndcg@10"].items()}
    assert len(per_q) == len(qrels)
    return {k: float(v) for k, v in agg.items()}, per_q


def bootstrap_ci(per_q, n=10000, seed=20261204):
    rng = np.random.default_rng(seed)
    x = np.asarray(per_q, dtype=float)
    idx = rng.integers(0, len(x), size=(n, len(x)))
    m = x[idx].mean(axis=1)
    return float(np.percentile(m, 2.5)), float(np.percentile(m, 97.5))


def tie_sorted(scores):
    """[(id, score)] -> sorted by score desc, id asc (deterministic tie-break)."""
    return sorted(scores, key=lambda t: (-t[1], t[0]))


def rrf(lists, k=60, depth=100):
    """Reciprocal Rank Fusion, identical for all systems. lists: ranked [(id, score)] (already sorted)."""
    acc = {}
    for lst in lists:
        for rank, (i, _s) in enumerate(lst[:depth], start=1):
            acc[i] = acc.get(i, 0.0) + 1.0 / (k + rank)
    return tie_sorted(list(acc.items()))


TERM_RE = re.compile(r"\w+")


def query_terms(question):
    """Full-text query terms: runs of Unicode word chars (no Japanese segmentation), de-duplicated in order."""
    seen, out = set(), []
    for t in TERM_RE.findall(question):
        t = t.lower()
        if t not in seen:
            seen.add(t); out.append(t)
    return out


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()
