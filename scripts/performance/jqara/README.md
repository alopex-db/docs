# JQaRA 全文書ベクトル検索の再現スクリプト / JQaRA whole-corpus vector search harness

JQaRA の test 全 1,667 問・全文書 144,372 件で、Alopex DB 0.8.16・pgvector 0.8.7・sqlite-vec 0.1.9 のベクトル検索を同じ埋め込み（ruri-v3-30m）で比べたスクリプトである。結果は [reports/alopex-v0.8.16-jqara-vector-search.md](../../../reports/alopex-v0.8.16-jqara-vector-search.md) に置く。

This directory holds the scripts that compared vector search of Alopex DB 0.8.16, pgvector 0.8.7 and sqlite-vec 0.1.9 on the whole JQaRA test corpus (1,667 queries, 144,372 passages) with one shared embedding (ruri-v3-30m). Results: [reports/alopex-v0.8.16-jqara-vector-search.md](../../../reports/alopex-v0.8.16-jqara-vector-search.md).

## データとライセンス / Data and licenses

データはこのリポジトリに含めない。取得手順だけを書く。/ The data is not stored here; only the fetch steps are given.

- JQaRA（[hotchpotch/JQaRA](https://huggingface.co/datasets/hotchpotch/JQaRA)、リビジョン `e8016f8cf40f2fd51145be618ebc5a0963831d42`）: データカードの `license` は `cc`。質問は JAQKET の CC-BY-SA 4.0 の部分、検索対象文は Wikipedia。利用前にデータカードで条件を確認すること。/ The card says `license: cc`; questions come from the CC-BY-SA 4.0 part of JAQKET and passages from Wikipedia. Check the card before use.
- 埋め込みモデル [cl-nagoya/ruri-v3-30m](https://huggingface.co/cl-nagoya/ruri-v3-30m): Apache-2.0（モデルカードの表記）。/ Apache-2.0 per the model card.

## 手順 / Steps

このディレクトリで実行する。作業ファイルは既定で `work/`（`SR_ROOT` で変更可）に作られ、Git には入らない。/ Run from this directory. Working files go to `work/` by default (override with `SR_ROOT`) and are git-ignored.

```bash
# 1) 環境 / environment (Python 3.10; PostgreSQL 側は Docker が必要 / Docker is needed for PostgreSQL)
python3 -m venv venv && . venv/bin/activate
pip install alopex==0.8.16 sqlite-vec==0.1.9 ranx==0.3.21 "psycopg[binary]==3.3.9" pandas pyarrow scipy numpy \
  fugashi==1.5.2 unidic-lite==1.0.8 sentence-transformers huggingface_hub

# 2) データ / data (リビジョン固定 / pinned revision)
mkdir -p work/data
curl -L -o work/data/jqara-test.parquet \
  https://huggingface.co/datasets/hotchpotch/JQaRA/resolve/e8016f8cf40f2fd51145be618ebc5a0963831d42/data/test-00000-of-00001.parquet
# 任意 / optional: g1_check.py だけが使う公式評価コード / official evaluator used only by g1_check.py
git clone https://github.com/hotchpotch/JQaRA work/data/jqara-gh

# 3) PostgreSQL 17 + pgvector + PGroonga
export SR_PG_PASSWORD=$(openssl rand -hex 16)   # 任意の値 / any value; systems.py reads it
docker build -t jqara-pg17-pgvector:v1 -f Dockerfile.pg .
docker run -d --name jqara-pg -p 127.0.0.1:55432:5432 -e POSTGRES_PASSWORD=$SR_PG_PASSWORD -e POSTGRES_DB=jqara \
  -v jqara-pgdata:/var/lib/postgresql/data jqara-pg17-pgvector:v1 \
  -c shared_buffers=2GB -c maintenance_work_mem=2GB -c work_mem=64MB -c max_parallel_maintenance_workers=4
# 起動後に拡張を有効にする / enable the extensions after startup
for e in vector pgroonga; do docker exec jqara-pg psql -U postgres -d jqara -c "CREATE EXTENSION IF NOT EXISTS $e"; done

# 4) 指標の確認（任意）/ metric check (optional)
python g1_check.py

# 5) 埋め込み（1 回だけ）/ embeddings (once). 出力 / output: work/emb/ruri-v3-30m.{docs,queries}.npy
python embed.py cl-nagoya/ruri-v3-30m ruri-v3-30m

# 6) 取り込み / ingest
python ingest_text.py
python ingest_vec.py ruri-v3-30m

# 7) 評価と計測 / evaluation and latency
bash launch_fts.sh        # p2.py の eval 工程が読む全文結果のキャッシュ。完了まで待つ（work/logs/fts_cache/*.log）
PG_MWM=768MB bash p2_run.sh ruri-v3-30m   # build -> eval -> latency -> sizes
python stats_p2.py work/runs/p2/ruri-v3-30m/latency_raw.csv work/runs/p2/ruri-v3-30m/stats_p2.json
```

`p2.py` の `eval` 工程は 3 構成の全文キャッシュも読むため、`launch_fts.sh` を先に完了させる。`build`・`latency`・`sizes` の工程はこのキャッシュを読まない。/ The `eval` step of `p2.py` also reads the full-text cache, so finish `launch_fts.sh` first. The `build`, `latency` and `sizes` steps do not read it.

## 環境変数 / Environment variables

| 変数 | 既定 | 意味 |
|---|---|---|
| `SR_ROOT` | `./work` | データ・DB・結果・ログの置き場 / data, DBs, results, logs |
| `SR_PG_PASSWORD` | （必須）| PostgreSQL のパスワード / PostgreSQL password |
| `SR_PG_DSN` | `host=127.0.0.1 port=55432 dbname=jqara user=postgres password=$SR_PG_PASSWORD` | 接続文字列の上書き / connection string override |
| `SR_VENV` | `./venv` | シェルスクリプトが有効にする venv / venv activated by the shell scripts |
| `PG_MWM` | `768MB` | pgvector 構築のセッションの `maintenance_work_mem` |
