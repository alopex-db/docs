"""P2 (auxiliary, NOT the JQaRA official protocol): retrieval from the whole test pool (144,372 passages).
Labels exist only for each query's own 100 candidates -> unlabeled passages count as non-relevant.
Steps: build HNSW (Alopex, pgvector; m=16, ef_construction=200), recall@10 vs numpy exact,
nDCG on pool (fulltext from fts_cache.py), latency in randomized rounds. Usage: p2.py MODEL [build|eval|latency|sizes]..."""
import os, sys, time, json, subprocess, numpy as np, pandas as pd
from common import load_test, ROOT, eval_run, bootstrap_ci, tie_sorted, rrf, query_terms
from systems import AlopexSet, SQLiteVec, PG, fts_or_alopex, fts_or_fts5, fts_or_pgroonga

model = sys.argv[1]; steps = sys.argv[2:]
corp, q, cands, qrels = load_test()
pids = corp.pid.tolist(); qids = q.q_id.tolist(); qtext = q.question.tolist()
X = np.load(os.path.join(ROOT, "emb", f"{model}.docs.npy")); Q = np.load(os.path.join(ROOT, "emb", f"{model}.queries.npy"))
tv = "dv_" + model.replace("-", "_").replace(".", "_")
out = os.path.join(ROOT, "runs", "p2", model); os.makedirs(out, exist_ok=True)
EFS = [32, 100, 200]; K = 100

def load_info():
    up = open("/proc/loadavg").read().split()[:3]
    try:
        ds = subprocess.run(["docker", "stats", "--no-stream", "--format", "{{.Name}} {{.CPUPerc}}"], capture_output=True, text=True, timeout=30).stdout.strip().splitlines()
    except Exception as e:
        ds = [str(e)]
    return {"loadavg": up, "docker_cpu": ds, "time": time.strftime("%Y-%m-%d %H:%M:%S %Z")}

def to_pid_run(per_q):
    return {qid: {pids[i - 1]: s for i, s in lst} for qid, lst in per_q.items()}

# exact reference top-K over pool
def exact_ref():
    p = os.path.join(out, "exact_top100.npy")
    if os.path.exists(p): return np.load(p)
    S = Q @ X.T
    top = np.argsort(-S, axis=1, kind="stable")[:, :K] + 1
    np.save(p, top); return top

def fts_topk(sysobj, w, terms, k=K):
    if not terms: return []
    if w == "alopex":
        r = sysobj.get("dt").db.execute_sql(f"SELECT row_id, rank FROM FTS_SEARCH('dt', 'body', ?, 'simple') ORDER BY rank DESC LIMIT {k}", [fts_or_alopex(terms)])
        return [(int(x["row_id"]), float(x["rank"])) for x in r]
    if w == "sqlite":
        r = sysobj.c.execute(f"SELECT rowid, bm25(fts_u) AS b FROM fts_u WHERE fts_u MATCH ? ORDER BY b LIMIT {k}", (fts_or_fts5(terms),)).fetchall()
        return [(int(i), -float(b)) for i, b in r]
    r = sysobj.c.execute(f"SELECT id, pgroonga_score(tableoid, ctid) AS s FROM docs_text WHERE body &@~ %s ORDER BY s DESC LIMIT {k}", (fts_or_pgroonga(terms),)).fetchall()
    return [(int(i), float(s)) for i, s in r]

MAIN_TBL = {"alopex": "dt", "sqlite": "fts_u", "postgres": "docs_text"}
def load_fts_cache(system, table):
    d = os.path.join(ROOT, "runs", "fts_cache", f"{system}__{table}"); c = {}
    for fn in sorted(os.listdir(d)):
        for line in open(os.path.join(d, fn)):
            r = json.loads(line); c[r["q_id"]] = r
    assert all(x in c for x in qids), f"fts cache {system}/{table} incomplete"
    return c

SYS = {"alopex": AlopexSet, "sqlite": SQLiteVec, "postgres": PG}
res = {}

if "build" in steps:
    # resumable: each index is built once; partial results are kept in build.json.
    # The pgvector build session sets maintenance_work_mem=PG_MWM (default 768MB): the container's shared memory
    # (/dev/shm) is 1 GB, and the container-wide maintenance_work_mem=2GB would ask for a 2 GB segment.
    bp = os.path.join(out, "build.json")
    b = json.load(open(bp)) if os.path.exists(bp) else {"load_before": load_info()}
    if "alopex_hnsw_s" not in b:
        a = AlopexSet(); t = time.time(); a.build_hnsw(tv); b["alopex_hnsw_s"] = round(time.time() - t, 1)
        b["alopex_explain_ef100"] = str(a.explain_knn(tv, Q[0], K, 100)); a.close(); print(b, flush=True)
        json.dump(b, open(bp, "w"), ensure_ascii=False, indent=1)
    if "pgvector_hnsw_s" not in b:
        mwm = os.environ.get("PG_MWM", "768MB")
        p = PG(); p.c.execute(f"SET maintenance_work_mem = '{mwm}'"); b["pg_session_maintenance_work_mem"] = mwm
        b["pg_load_before"] = load_info(); t = time.time(); p.build_hnsw(tv); b["pgvector_hnsw_s"] = round(time.time() - t, 1)
        b["pg_explain_ef100"] = str(p.explain_knn(tv, Q[0], K, 100)); b["pg_explain_fts"] = str(p.explain_fts("docs_text", query_terms(qtext[0]))); p.close()
    b["load_after"] = load_info(); print(b, flush=True)
    json.dump(b, open(bp, "w"), ensure_ascii=False, indent=1)

if "eval" in steps:
    top = exact_ref(); summary = []
    def rec(system, method, cond, per_q, extra={}):
        agg, perq = eval_run(qrels, to_pid_run(per_q), "x")
        lo, hi = bootstrap_ci([perq[k] for k in qids])
        row = {"system": system, "method": method, "condition": cond, **{k: round(v, 4) for k, v in agg.items()}, "ndcg@10_ci95": [round(lo, 4), round(hi, 4)], **extra}
        summary.append(row); print(json.dumps(row, ensure_ascii=False), flush=True)
    rec("numpy-reference", "vector", "exact", {qid: [(int(i), float(Q[j] @ X[i - 1])) for i in top[j]] for j, qid in enumerate(qids)})
    for w in ["alopex", "sqlite", "postgres"]:
        s = SYS[w](); c = load_fts_cache(w, MAIN_TBL[w])  # top-100 of all matches (tie-sorted), from fts_cache.py
        fts = {qid: [(int(i), float(v)) for i, v in c[qid]["top100"]] for qid in qids}
        rec(w, "fulltext", "main", fts, {"queries_zero_hits": sum(1 for v in fts.values() if not v)})
        efs = [None] if w == "sqlite" else EFS
        for ef in efs:
            vec = {}; rc = []; short = 0
            for j, qid in enumerate(qids):
                r = s.knn(tv, Q[j], K, ef); vec[qid] = tie_sorted(r)
                short += len(r) < K
                rc.append(len(set(i for i, _ in vec[qid][:10]) & set(top[j][:10].tolist())) / 10)
            cond = "brute-force" if w == "sqlite" else f"hnsw m16 efc200 ef{ef}"
            rec(w, "vector", cond, vec, {"recall@10_vs_exact": round(float(np.mean(rc)), 4), "queries_fewer_than_k": short})
            if ef in (None, 100):
                rec(w, "hybrid-rrf60", f"fts-main + {cond}", {qid: rrf([fts[qid], vec[qid]], 60, K) for qid in qids})
        s.close()
    json.dump(summary, open(os.path.join(out, "eval_summary.json"), "w"), ensure_ascii=False, indent=1)

if "latency" in steps:
    # Rounds; per round the system order and the query order are shuffled (seeded),
    # same query order for all systems in a round (blocking). Round 0 = warm-up (recorded, excluded in analysis).
    # fulltext: common random subset of 50 queries (seed 20261204); vector: all 1,667 queries, HNSW ef=100 / sqlite-vec brute force.
    # Raw per-query times appended to latency_raw.csv; completed rounds are skipped on restart.
    rounds = int(os.environ.get("SR_ROUNDS", "11")); seed = 20261204
    order = ["alopex", "sqlite", "postgres"]
    sub = sorted(np.random.default_rng(seed).choice(len(qids), 50, replace=False).tolist())
    json.dump({"fulltext_subset_q_ids": [qids[j] for j in sub], "seed": seed}, open(os.path.join(out, "latency_subset.json"), "w"))
    rawp = os.path.join(out, "latency_raw.csv"); blkp = os.path.join(out, "latency_blocks.jsonl")
    done_rounds = set()
    if os.path.exists(blkp):
        bl = [json.loads(l) for l in open(blkp)]
        from collections import Counter
        cnt = Counter(b["round"] for b in bl); done_rounds = {r for r, n in cnt.items() if n == 6}
        keep = [b for b in bl if b["round"] in done_rounds]
        open(blkp, "w").write("".join(json.dumps(b, ensure_ascii=False) + "\n" for b in keep))
        if os.path.exists(rawp):
            df = pd.read_csv(rawp); df[df["round"].isin(done_rounds)].to_csv(rawp, index=False)
    if not os.path.exists(rawp): open(rawp, "w").write("round,system,op,pos,q_id,seconds,n_results\n")
    objs = {w: SYS[w]() for w in order}
    objs["postgres"].c.execute("SET hnsw.ef_search = 100")
    alx = objs["alopex"].get("dt"); alv = objs["alopex"].get(tv)
    terms = [query_terms(t) for t in qtext]
    def run_fts(w, j):
        if w == "alopex":
            return alx.db.execute_sql(f"SELECT row_id, rank FROM FTS_SEARCH('dt', 'body', ?, 'simple') ORDER BY rank DESC LIMIT {K}", [fts_or_alopex(terms[j])]) if terms[j] else []
        return fts_topk(objs[w], w, terms[j])
    def run_vec(w, j):
        if w == "alopex": return alv.knn(tv, Q[j], K, 100)
        if w == "sqlite": return objs[w].knn(tv, Q[j], K)
        return objs[w].c.execute(f"SELECT id, 1 - (emb <=> %s::vector) AS s FROM {tv} ORDER BY emb <=> %s::vector LIMIT {K}", (PG.vlit(Q[j]), PG.vlit(Q[j]))).fetchall()
    rng = np.random.default_rng(seed + 1)
    plans = [([str(x) for x in rng.permutation(order)], rng.permutation(len(qids)).tolist(), rng.permutation(sub).tolist()) for _ in range(rounds)]
    json.dump([[p_[0], None, p_[2]] for p_ in plans], open(os.path.join(out, "latency_plan.json"), "w"))
    for rd, (sorder, qorder, sorder_fts) in enumerate(plans):
        if rd in done_rounds: print("skip round", rd, flush=True); continue
        for w in sorder:
            for op in ["fulltext", "vector"]:
                li = load_info(); ts = []; rows = []
                seq = sorder_fts if op == "fulltext" else qorder
                for pos, j in enumerate(seq):
                    t = time.perf_counter(); r = run_fts(w, j) if op == "fulltext" else run_vec(w, j); dt_ = time.perf_counter() - t
                    ts.append(dt_); rows.append(f"{rd},{w},{op},{pos},{qids[j]},{dt_:.6f},{len(r)}\n")
                open(rawp, "a").write("".join(rows))
                ts = np.array(ts)
                b = {"round": rd, "system": w, "op": op, "n": len(ts), "p50_ms": round(float(np.median(ts)) * 1000, 3),
                     "p95_ms": round(float(np.percentile(ts, 95)) * 1000, 3), "load_start": li, "load_end": load_info()}
                open(blkp, "a").write(json.dumps(b, ensure_ascii=False) + "\n"); print(json.dumps(b, ensure_ascii=False), flush=True)

if "sizes" in steps:
    sz = {}
    for t_ in ["dt", "dt_s2", tv]:
        d_ = os.path.join(ROOT, "db", f"alopex_{t_}")
        if os.path.exists(d_): sz[f"alopex_{t_}_dir_bytes"] = int(subprocess.run(["du", "-sb", d_], capture_output=True, text=True).stdout.split()[0])
    sz["sqlite_file_bytes"] = os.path.getsize(os.path.join(ROOT, "db", "sqlite.db"))
    p = PG()
    sz["pg_relations"] = {r[0]: int(r[1]) for r in p.c.execute("SELECT relname, pg_total_relation_size(oid) FROM pg_class WHERE relname IN ('docs_text','docs_text_s2',%s) ", (tv,)).fetchall()}
    sz["pg_indexes"] = {r[0]: int(r[1]) for r in p.c.execute("SELECT indexrelname, pg_relation_size(indexrelid) FROM pg_stat_user_indexes").fetchall()}
    sz["pg_database_bytes"] = int(p.c.execute("SELECT pg_database_size('jqara')").fetchone()[0])
    p.close(); print(sz)
    json.dump(sz, open(os.path.join(out, "sizes.json"), "w"), indent=1)
