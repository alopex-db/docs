"""Compute embeddings once (shared by all three systems). Usage: embed.py MODEL OUTNAME [limit]"""
import os, sys, time, json, numpy as np, torch
from sentence_transformers import SentenceTransformer
from huggingface_hub import model_info
from common import load_test, ROOT, sha256
MODELS = {
 "cl-nagoya/ruri-v3-30m": ("検索クエリ: ", "検索文書: "),
 "cl-nagoya/ruri-v3-130m": ("検索クエリ: ", "検索文書: "),
 "cl-nagoya/ruri-v3-310m": ("検索クエリ: ", "検索文書: "),
 "intfloat/multilingual-e5-small": ("query: ", "passage: "),
 "intfloat/multilingual-e5-base": ("query: ", "passage: "),
}
name, out = sys.argv[1], sys.argv[2]
limit = int(sys.argv[3]) if len(sys.argv) > 3 else None
qp, dp = MODELS[name]
rev = model_info(name).sha
m = SentenceTransformer(name, device="cpu", revision=rev)
m.max_seq_length = 512
corp, q, cands, qrels = load_test()
docs = [dp + d for d in corp.doc.tolist()]
qs = [qp + x for x in q.question.tolist()]
if limit:
    docs = docs[:limit]
# sort by length for efficient batching, restore order after
order = np.argsort([len(d) for d in docs])
t0 = time.time()
E = m.encode([docs[i] for i in order], batch_size=64, normalize_embeddings=True, convert_to_numpy=True, show_progress_bar=False)
td = time.time() - t0
D = np.empty_like(E); D[order] = E
t1 = time.time()
Q = m.encode(qs, batch_size=64, normalize_embeddings=True, convert_to_numpy=True)
tq = time.time() - t1
os.makedirs(os.path.join(ROOT, "emb"), exist_ok=True)
meta = {"model": name, "revision": rev, "query_prefix": qp, "doc_prefix": dp, "max_seq_length": 512,
        "normalize": True, "dtype": "float32", "dim": int(D.shape[1]), "n_docs": len(docs), "n_queries": len(qs),
        "doc_input": "prefix + title + ' ' + text", "torch": torch.__version__, "threads": torch.get_num_threads(),
        "doc_seconds": round(td, 1), "query_seconds": round(tq, 1), "docs_per_sec": round(len(docs) / td, 1)}
if not limit:
    for k, arr in (("docs", D.astype(np.float32)), ("queries", Q.astype(np.float32))):
        p = os.path.join(ROOT, "emb", f"{out}.{k}.npy"); np.save(p, arr); meta[f"{k}_sha256"] = sha256(p)
json.dump(meta, open(os.path.join(ROOT, "emb", f"{out}{'.probe' if limit else ''}.meta.json"), "w"), ensure_ascii=False, indent=1)
print(json.dumps(meta, ensure_ascii=False))
