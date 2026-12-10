"""G1: reproduce published JQaRA nDCG@10 from the official cached runs with our qrels + ranx."""
import os, json
from ranx import Run, Qrels, evaluate
from common import load_test, ROOT
corp, q, cands, qrels = load_test()
print("queries", len(q), "corpus", len(corp), "positives", sum(len(v) for v in qrels.values()))
runs_dir = os.path.join(ROOT, "data/jqara-gh/evaluator/data/eval_results/runs")
published = {"ruri-small": 0.5359, "bm25": 0.458, "multilingual-e5-small": 0.4917, "random": None, "japanese-reranker-cross-encoder-xsmall-v1": 0.6136}
qr = Qrels({k: v for k, v in qrels.items()})
out = {}
for name, pub in published.items():
    run = Run.from_file(os.path.join(runs_dir, name + ".lz4"), name=name)
    r = evaluate(qr, run, ["ndcg@10", "mrr@10"])
    out[name] = {"ours": {k: round(float(v), 4) for k, v in r.items()}, "published_ndcg@10": pub}
    print(name, out[name])
json.dump(out, open(os.path.join(ROOT, "runs/g1.json"), "w"), indent=1)
