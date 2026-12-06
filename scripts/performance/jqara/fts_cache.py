"""Full-text results cache (model independent). Resumable, shardable.
Usage: fts_cache.py SYSTEM TABLE TERMS(main|s2) SHARD NSHARDS [ALOPEX_DIR]
Writes runs/fts_cache/<system>__<table>/shard_<SHARD>of<NSHARDS>.jsonl, one line per query:
 {q_id, n_pool, cand:[[id,score]..] (hits inside the 100 candidates), top100:[[id,score]..] (pool, tie-sorted), sec, err}
Queries already present in the shard file are skipped (resume). `sec` is wall time of this accuracy run, NOT a latency measurement."""
import os, sys, json, time
from common import load_test, ROOT, tie_sorted, query_terms
from systems import Alopex, SQLiteVec, PG
system, table, tmode, shard, nsh = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4]), int(sys.argv[5])
corp, q, cands, qrels = load_test()
if tmode == "s2":
    from fugashi import Tagger
    _tg = Tagger("-Owakati"); tf = lambda s: query_terms(_tg.parse(s))
else:
    tf = query_terms
outdir = os.path.join(ROOT, "runs", "fts_cache", f"{system}__{table}"); os.makedirs(outdir, exist_ok=True)
out = os.path.join(outdir, f"shard_{shard}of{nsh}.jsonl")
done = set()
if os.path.exists(out):
    for line in open(out):
        try: done.add(json.loads(line)["q_id"])
        except Exception: pass
if system == "alopex":
    import alopex
    s = Alopex.__new__(Alopex); s.alopex = alopex
    s.path = sys.argv[6] if len(sys.argv) > 6 else os.path.join(ROOT, "db", f"alopex_{table}")
    s.db = alopex.Database.open(s.path)
else:
    s = {"sqlite": SQLiteVec, "postgres": PG}[system]()
todo = [(j, qid) for j, qid in enumerate(q.q_id.tolist()) if j % nsh == shard and qid not in done]
print(f"{time.strftime('%H:%M:%S')} start {system} {table} shard {shard}/{nsh}: todo {len(todo)} done {len(done)}", flush=True)
with open(out, "a") as f:
    for n, (j, qid) in enumerate(todo):
        terms = tf(q.question[j]); t = time.time(); err = None
        try: r = s.fts(table, terms)
        except Exception as e: r = []; err = str(e)[:300]
        sec = time.time() - t
        cset = set(i + 1 for i in cands[qid])
        rec = {"q_id": qid, "terms": terms, "n_pool": len(r), "cand": tie_sorted([(i, v) for i, v in r if i in cset]),
               "top100": tie_sorted(r)[:100], "sec": round(sec, 3), "err": err}
        f.write(json.dumps(rec, ensure_ascii=False) + "\n"); f.flush()
        if n % 10 == 0: print(f"{time.strftime('%H:%M:%S')} {n+1}/{len(todo)} last {sec:.1f}s", flush=True)
print(f"{time.strftime('%H:%M:%S')} finished shard {shard}", flush=True)
s.close()
