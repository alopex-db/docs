"""Load corpus text into the three systems (main + S2 pre-tokenized). Records wall times (machine busy: see logs)."""
import os, sys, time, json
import pandas as pd
from common import load_test, ROOT
from systems import Alopex, SQLiteVec, PG

corp, q, cands, qrels = load_test()
ids = (corp.id + 1).tolist()  # 1..N
docs = corp.doc.tolist()
s2p = os.path.join(ROOT, "data", "corpus_s2_wakati.parquet")
if not os.path.exists(s2p):
    from fugashi import Tagger
    tg = Tagger("-Owakati")
    t = time.time()
    w = [tg.parse(d).strip() for d in docs]
    pd.DataFrame({"id": ids, "wakati": w}).to_parquet(s2p)
    print("wakati s", round(time.time() - t, 1), flush=True)
s2 = pd.read_parquet(s2p).wakati.tolist()
which = sys.argv[1:] or ["alopex", "sqlite", "postgres"]
times = {}
def T(k, f, *a, **kw):
    t = time.time(); f(*a, **kw); times[k] = round(time.time() - t, 1); print(k, times[k], flush=True)
if "sqlite" in which:
    s = SQLiteVec()
    T("sqlite.fts_unicode61", s.ingest_text, "fts_u", ids, docs, "unicode61")
    T("sqlite.fts_trigram", s.ingest_text, "fts_t", ids, docs, "trigram")
    T("sqlite.fts_unicode61_s2", s.ingest_text, "fts_s2", ids, s2, "unicode61")
    s.close()
if "postgres" in which:
    p = PG()
    T("postgres.pgroonga", p.ingest_text, "docs_text", ids, docs)
    T("postgres.pgroonga_s2", p.ingest_text, "docs_text_s2", ids, s2)
    p.close()
if "alopex" in which:
    a2 = Alopex("dt_s2"); T("alopex.fts_simple_s2", a2.ingest_text, "dt_s2", ids, s2); a2.close()
    a = Alopex("dt")
    T("alopex.fts_simple", a.ingest_text, "dt", ids, docs)
    # row_id <-> id check on a sample
    for i in [1, 2, 777, 144372]:
        r = a.db.execute_sql("SELECT row_id, document FROM FTS_SEARCH('dt','body',?, 'simple')", [docs[i-1].split()[0].lower() if docs[i-1].split() else 'x'])
        hit = [x for x in r if int(x['row_id']) == i]
        print('rowid-check', i, bool(hit) and hit[0]['document'] == docs[i-1], flush=True)
    a.close()
json.dump(times, open(os.path.join(ROOT, "runs", f"ingest_text_times_{'_'.join(which)}.json"), "w"), indent=1)
