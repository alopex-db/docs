"""Load the shared embedding file into the three systems (no ANN index here; HNSW built in p2.py)."""
import os, sys, time, json, numpy as np
from common import load_test, ROOT
from systems import Alopex, SQLiteVec, PG
model = sys.argv[1]  # e.g. ruri-v3-30m
which = sys.argv[2:] or ["sqlite", "postgres", "alopex"]
corp, q, cands, qrels = load_test()
ids = (corp.id + 1).tolist()
X = np.load(os.path.join(ROOT, "emb", f"{model}.docs.npy"))
assert X.shape[0] == len(ids)
tbl = "dv_" + model.replace("-", "_").replace(".", "_")
times = {}
for w in which:
    s = Alopex(tbl) if w == "alopex" else {"sqlite": SQLiteVec, "postgres": PG}[w]()
    t = time.time(); s.ingest_vec(tbl, ids, X); times[w] = round(time.time() - t, 1); print(w, tbl, times[w], flush=True)
    s.close()
json.dump(times, open(os.path.join(ROOT, "runs", f"ingest_vec_times_{model}_{'_'.join(which)}.json"), "w"), indent=1)
