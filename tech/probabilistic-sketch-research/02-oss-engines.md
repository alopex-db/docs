# OSS 系 DB における確率的データ構造（HLL など）の扱い

取得日: 2026-12-20。対象は PostgreSQL 系、Redis、ClickHouse、DuckDB、Polars、DataFusion、Elasticsearch/OpenSearch、MySQL/CockroachDB/TiDB。
方針: 一次資料だけ（ソースは下の固定コミット、ドキュメントは同じリポジトリ内のファイルか公式サイト）。確かめられなかったことは「未確認」と書いた。

## 出典の略記（リポジトリ@コミット）

| 略記 | リポジトリ@SHA |
|---|---|
| pghll | citusdata/postgresql-hll@f5472411d6d715e438eb2a36453614f1c7c5fd68（hll.control default_version 2.21） |
| hllspec | aggregateknowledge/hll-storage-spec@9105a38191746d0246771934629b2532dae4fd78（STORAGE.md v1.0.0） |
| pg | postgres/postgres@5c6276d533ed519c615c5d60692c95888f171340（master、2026-12-20） |
| dspg | apache/datasketches-postgresql@1c1e9ed3b6791536e7bcc7e148072199ca18d279（1.8.0-SNAPSHOT） |
| dscpp | apache/datasketches-cpp@1f0e352d9c3a538b7a603cb91761af083c8efff4 |
| tstk | timescale/timescaledb-toolkit@07c78666ffcef5e2a9c7e3de832bdb545791ae88（extension 1.31.0-dev） |
| redis | redis/redis@41eb2cb372fb7b90b72004f4fe455a0195823f59（unstable、2026-12-18） |
| rbloom | RedisBloom/RedisBloom@531440d612f93da7fda8f9441a0f96e7e209a50d |
| ch | ClickHouse/ClickHouse@32cb9dd4735567b20083576eecb129498e75910f |
| duck | duckdb/duckdb@7a68f047540d2ffe0d48695daedbecb4da108a69（main、2026-12-18。リリース版ではない） |
| duckce | duckdb/community-extensions@1578d4b846190f3b5182db664b146f93696e0e32 |
| qfds | query-farm/datasketches@d758a5a4e8dc40119ced5e74660ee841960f1788（duckce が DuckDB 1.4 系向けに固定するコミット） |
| polars | pola-rs/polars@4d5208aa6e71725ce542d64366d66b5ba4a79b12（workspace 0.55.1、2026-12-18） |
| df | apache/datafusion@f2f84e546087243cfdf8517e75af6b9a299f0a10（57.0.0-dev） |
| es | elastic/elasticsearch@9e870476616b39d61963f624ca77070ce1db1835（version.properties: 9.7.0） |
| os | opensearch-project/OpenSearch@29c3e717afd9eaa223166543bf828d23a1b7d065 |
| crdb | cockroachdb/cockroach@11147ab57483aac4cbd8bf18193ff0492f409db6 |
| tidb | pingcap/tidb@41476dd45104d5557c29c4fec6299b9ff1059bef |

ソースは上の固定コミットを浅く clone して読んだ。

---

## 全体の比較表

| 製品 | 手法 | 列の型として保存 | 中間状態を値として取り出す | マージ | 直列化・互換 |
|---|---|---|---|---|---|
| PostgreSQL 本体 | HLL（内部用のみ） | なし | なし | なし | なし |
| postgresql-hll | HLL（EMPTY/EXPLICIT/SPARSE/FULL の4段階） | `hll` 型（typmod 付き） | 型そのものが状態 | `hll_union`・`hll_union_agg`。パラメータ違いはエラー | 公開仕様「hll storage spec v1.0.0」。java-hll・js-hll・go-hll と互換 |
| datasketches-postgresql | HLL, CPC, Theta, AOD(Tuple), KLL, Quantiles, REQ, Frequent strings | `hll_sketch` など 9 型（中身は bytea） | 型そのものが状態 | `*_union`・`*_merge` 集約、Theta は intersection と a_not_b も | DataSketches の直列化形式。公式は「言語・システムをまたいでバイナリ互換」と説明 |
| TimescaleDB Toolkit | HLL++, UddSketch, t-digest, SpaceSaving (freq/mcv), Count-Min（実験的） | `HyperLogLog`・`UddSketch`・`TDigest` など独自型 | 型そのものが状態 | `rollup()` 集約。precision 違いは assert で停止 | 独自形式（flat_serialize、テキストは RON 形式）。他システムとの互換はない |
| Redis | HLL（P=14、6bit、dense/sparse） | 文字列型として保存（新しい型は作らない） | `GET` すれば HLL のバイト列が取れる | `PFMERGE`、複数キーの `PFCOUNT` | ヘッダ "HYLL" 付きの独自形式。`SET` で書き戻せる |
| Redis 8（旧 RedisBloom） | Bloom（スケーラブル）、Cuckoo、Count-Min、Top-K(HeavyKeeper)、t-digest | モジュール独自型（MBbloom-- など） | `BF.SCANDUMP`/`CF.SCANDUMP` で取り出し、`LOADCHUNK` で書き戻し | `CMS.MERGE`・`TDIGEST.MERGE`。Bloom・Top-K のマージコマンドは見当たらない | RDB 用の版番号（例: CMS_ENC_VER 1） |
| ClickHouse | uniq（適応サンプリング）、HLL（uniqCombined/uniqHLL12）、Theta（DataSketches）、t-digest、DDSketch、GK、Filtered Space-Saving、Bloom skip index ほか | `AggregateFunction(f, T…)` 型（どの集約の状態でも保存できる）／`SimpleAggregateFunction` | `-State` コンビネータ | `-Merge`・`-MergeState`・`merge`、AggregatingMergeTree がパートのマージ時に状態をまとめる | 「実装依存のバイナリ表現」。状態の版番号（versioning）の仕組みあり |
| DuckDB | HLL（P=10）、t-digest、リザーバサンプリング、Filtered Space-Saving | `AGGREGATE_STATE` 型（main ブランチでは構造化された論理型） | `EXPORT_STATE`、`to_aggregate_state` | `combine`・`combine_aggr`・`finalize` | HLL は `STRUCT(precision UTINYINT, registers UTINYINT[])`。ハッシュは DuckDB 内部のもの |
| DuckDB datasketches 拡張 | HLL, CPC, t-digest, Quantiles, KLL, REQ, Theta, Frequent items | `sketch_hll` などの型（実体は BLOB） | 型そのものが状態 | `datasketch_hll_union` など | DataSketches 形式 |
| Polars | HLL++（P=14）、簡易 HLL（m=256）、KLL、REQ | なし（スケッチ用の dtype はない） | 内部用の state reduction（`Array(UInt8,256)`）はある。利用者向けの API は見当たらない | 内部だけ | なし |
| DataFusion | HLL（P=14）、t-digest | なし | 部分集約の状態フィールド（Binary 16384B、t-digest はスカラー列） | 分散の部分集約で merge_batch | Arrow の値として受け渡す。形式の互換は約束していない |
| Elasticsearch | HLL++（cardinality）、t-digest、HDR、指数ヒストグラム | `histogram`、`tdigest`（preview 9.3）、`exponential_histogram`（ga 9.4）、`aggregate_metric_double`。HLL のフィールド型はない | なし（HLL）。分布は保存できる | シャード間で内部の HLL++ 状態を transport で受け渡す | HLL++ は内部形式のみ。指数ヒストグラムは OpenTelemetry 互換 |
| OpenSearch | HLL++（ES からの fork） | 未確認 | なし | シャード間 | 内部のみ |
| MySQL | なし（統計用のヒストグラムだけ） | なし | なし | なし | — |
| CockroachDB | HLL（統計収集の内部だけ、axiomhq/hyperloglog） | なし | なし | 分散収集の内部で MarshalBinary→マージ | 内部のみ |
| TiDB | BJKST（APPROX_COUNT_DISTINCT）。統計では FM sketch・CM sketch・TopN | なし | なし（部分集約で Serialize するだけ） | 部分集約（Partial1/2/Final） | 内部のみ |

---

## 1. PostgreSQL 系

### 1.0 PostgreSQL 本体

| 項目 | 内容 | 出典 |
|---|---|---|
| SQL 関数・型 | なし。集約関数の文書（func-aggregate.sgml）に approx・hyperloglog・sketch は出てこない | pg:doc/src/sgml/func/func-aggregate.sgml（grep で 0 件） |
| 内部の HLL | `src/backend/lib/hyperloglog.c`。Ohno の C++ 実装が元で、「巨大集合向けには最適化していない」「HLL++ 論文の改良はしていない」とコメントにある | pg:src/backend/lib/hyperloglog.c:1-15 |
| 内部での用途 | HashAgg がディスクに溢れたときの件数推定 | pg:src/backend/executor/nodeAgg.c:312,3030,3087,3230 |
| 内部での用途 | 略式キー（abbreviated key）ソートを打ち切るかどうかの判断 | pg:src/backend/utils/adt/varlena.c:31,99（uuid.c・numeric.c・network.c も hyperloglog.h を include） |

### 1.1 citusdata/postgresql-hll

| 項目 | 内容 | 出典 |
|---|---|---|
| 手法 | EMPTY → EXPLICIT（64bit 整数のソート済みリスト）→ SPARSE（0 でないレジスタだけ）→ FULL（全レジスタを bit-pack）の順に昇格する HLL | pghll:README.md:12-29,42-44 |
| 型 | `hll`（typmod は最大 4 つ）、`hll_hashval`（int8 相当） | pghll:README.md:370-374; REFERENCE.md:15-18 |
| パラメータと既定値 | `hll(log2m=11, regwidth=5, expthresh=-1, sparseon=1)`。log2m は 4〜31、相対誤差 ±1.04/√(2^log2m)。regwidth は 1〜8。expthresh: -1=自動、0=EXPLICIT なし、1〜18 は 2^(expthresh-1) 件で昇格。sparseon は 0/1 | pghll:README.md:324-372; src/hll.c:99-102 |
| 既定値の変更 | `hll_set_defaults(log2m, regwidth, expthresh, sparseon)` | pghll:REFERENCE.md:25 |
| SQL | `hll_add_agg(hll_hash_integer(user_id))`、`hll_union_agg(users)`、`hll_cardinality(h)`（前置演算子 `#`）、`hll_union(a,b)`（`\|\|`）、`hll_add(h, hv)`、`hll_empty(...)` | pghll:README.md:105-145; REFERENCE.md:32-46 |
| ハッシュ | 入力は `hll_hashval` に限る（ハッシュ済みが前提）。`hll_hash_*` は MurmurHash3 128bit x64。seed 0 なら Guava の Murmur3_128 と同じ値になる | pghll:REFERENCE.md:79-95 |
| マージ | `hll_union` / `hll_union_agg`。register width・register 数・expthresh・sparseon のどれかが違えば ERROR（自動変換はしない） | pghll:src/hll.c:921-958, 2355-2360 |
| 並列集約 | v2.15 から COMBINEFUNC=`hll_union_internal`、SERIALFUNC/DESERIALFUNC、PARALLEL SAFE | pghll:CHANGELOG.md:38-41; update/hll--2.14--2.15.sql:79-95 |
| 直列化 | 「hll storage spec v1.0.0」に従うバイト列。先頭バイトの上位ニブルが schema version、下位ニブルが型（0=undefined, 1=EMPTY, 2=EXPLICIT, 3=SPARSE, 4=FULL）。続く P バイトに regwidth-1（3bit）と log2m（5bit）、C バイトに sparseEnabled と explicitCutoff。データ部は big-endian で bit-pack | hllspec:STORAGE.md:4,30-41,48-96,107-151 |
| 版の扱い | `hll_schema_version(h)` で読み出せる。出力時の版は `hll_set_output_version(int)` で指定（接続ごと）。g_output_version の既定は 1 | pghll:REFERENCE.md:56,71; src/hll.c:80 |
| 他システムとの互換 | java-hll・js-hll・go-hll が同じ仕様を実装している | pghll:README.md:515-524 |
| 積集合 | 包除原理で推定はできるが、誤差は和集合の大きさに比例するので不正確になりうる、と明記 | pghll:README.md:509-513 |

### 1.2 apache/datasketches-postgresql

| 項目 | 内容 | 出典 |
|---|---|---|
| 手法 | CPC、HLL、Theta（union/intersection/a-not-b）、AOD（Tuple の一種）、KLL（float/double）、Quantiles、REQ、Frequent strings | dspg:README.md:25-35 |
| 型 | `hll_sketch`, `cpc_sketch`, `theta_sketch`, `aod_sketch`, `kll_float_sketch`, `kll_double_sketch`, `quantiles_double_sketch`, `req_float_sketch`, `frequent_strings_sketch`。STORAGE=EXTERNAL。bytea と相互に CAST できる | dspg:sql/datasketches_hll_sketch.sql:18-46（他の型も同じ構成） |
| テキスト形式 | 入出力は base64（`pg_sketch_in`/`pg_sketch_out`）。バイナリの送受信は bytea と同じ | dspg:src/common.c:44-66; sql/datasketches_hll_sketch.sql:28-35 |
| 集約関数 | `hll_sketch_distinct(x[,lg_k])`, `hll_sketch_build(x[,lg_k[,tgt_type]])`, `hll_sketch_union(s[,lg_k[,tgt_type]])`。cpc_/theta_ も同様。`theta_sketch_intersection`、`kll_*_sketch_build/merge`、`frequent_strings_sketch_build/merge`、`aod_sketch_build/union/intersection`、`req_float_sketch_build/merge` | dspg:sql/datasketches_hll_sketch.sql:92-170; sql/datasketches_cpc_sketch.sql:84-134; sql/datasketches_theta_sketch.sql:96-166; sql/datasketches_kll_double_sketch.sql:80-110 |
| スカラー関数の例 | `*_get_estimate`, `*_get_estimate_and_bounds`, `*_union(a,b)`, `theta_sketch_intersection(a,b)`, `theta_sketch_a_not_b`, `kll_*_get_quantile/rank/pmf/cdf`, `kll_*_ks_test`, `aod_sketch_students_t_test` | dspg:sql/datasketches_*.sql（CREATE FUNCTION 一覧） |
| 並列集約 | COMBINEFUNC・SERIALFUNC・DESERIALFUNC がある | dspg:sql/datasketches_hll_sketch.sql:84-97 |
| 既定値 | HLL lg_k=12、tgt_type 0（ライブラリ既定の HLL_4。4/6/8 を指定できる）、CPC lg_k=11、Theta lg_k=12（ライブラリ既定）、KLL k=200、Quantiles k=128 | dspg:src/hll_sketch_pg_functions.c:38,93-99; src/cpc_sketch_pg_functions.c:30; src/theta_sketch_pg_functions.c:92-95; src/kll_double_sketch_c_adapter.h:29; src/quantiles_double_sketch_c_adapter.h:29; dscpp:theta/include/theta_constants.hpp:44; dscpp:hll/include/hll.hpp:132 |
| 直列化・互換 | datasketches-cpp の serialize を使う。DataSketches はリトルエンディアン専用。公式サイトは「Binary compatible across systems and languages」（例: C++ で作ったスケッチを Java に送ってマージできる）と書いている。ライブラリの版をまたぐ互換については同じページに記載なし | dscpp:README.md:20; dscpp:theta/include/theta_sketch.hpp:313; https://datasketches.apache.org/docs/Architecture/KeyFeatures.html（取得 2026-12-20） |

### 1.3 TimescaleDB Toolkit

| 項目 | 内容 | 出典 |
|---|---|---|
| 手法 | HLL++（独自 crate）、UddSketch、t-digest、SpaceSaving（`mcv_agg`、実験的な `freq_agg`）、Count-Min（`toolkit_experimental`） | tstk:extension/src/lib.rs:20-40; extension/src/frequency.rs:53-74,778; extension/src/countminsketch.rs:15,85-94 |
| 型 | `HyperLogLog`（Sparse=1 / Dense=2 の enum。element_type・collation・precision を持つ）、`UddSketch`、`TDigest` など | tstk:extension/src/hyperloglog.rs:170-204 |
| SQL | `hyperloglog(buckets, value)`、`approx_count_distinct(value)`、`rollup(hll)`、`distinct_count(hll)`、`stderror(hll)`。矢印演算子 `->` の形でも呼べる | tstk:docs/hyperloglog.md:21-160; extension/src/hyperloglog.rs:233-263,320,350,380 |
| 精度 | buckets は 16〜2^18（2 の冪に切り上げ）。`approx_count_distinct` の既定は 32768（precision 15）。誤差 1.04/√m の表あり | tstk:docs/hyperloglog.md:35,140-160; extension/src/hyperloglog.rs:58; crates/hyperloglogplusplus/src/lib.rs:195-196 |
| ハッシュ | PostgreSQL の型ごとの extended hash 関数（DatumHashBuilder）を使う。extended hash を持たない型は使えない | tstk:docs/hyperloglog.md:13; extension/src/hyperloglog.rs:111 |
| マージ | `rollup()` 集約。型が違えば `mismatched types` エラー。precision 違いは dense マージの assert で停止 | tstk:extension/src/hyperloglog.rs:277-320; crates/hyperloglogplusplus/src/dense.rs:208-214 |
| 部分集約 | combinefunc・serialfunc・deserialfunc あり。「partializable で continuous aggregate に向く」と文書にある | tstk:docs/hyperloglog.md:13; extension/src/hyperloglog.rs:233-263 |
| 直列化 | 独自形式（flat_serialize）。テキストは RON 形式で `(version:1,log:Dense(element_type:FLOAT8,…,precision:5,registers:[…]))` | tstk:extension/src/hyperloglog.rs:179-206,502-513 |
| UddSketch | `uddsketch(size, max_error, value)`、`percentile_agg(value)`（=size 200, max_error 0.001）、`rollup`、`approx_percentile`、`error` | tstk:docs/uddsketch.md:205-222; extension/src/uddsketch.rs:55-56,472,496,545 |
| t-digest | `tdigest(size, value)`、`rollup` | tstk:docs/tdigest.md:190-260; extension/src/tdigest.rs:201,313 |
| 他システムとの互換 | なし（形式を公開仕様として出していない）。ほかの実装との互換を書いた文書は見当たらない | — |

---

## 2. Redis

### 2.1 HyperLogLog（core）

| 項目 | 内容 | 出典 |
|---|---|---|
| 手法 | HLL。P=14（16384 レジスタ）、6bit レジスタ、64bit ハッシュ。基数の推定には Ertl（arXiv:1702.01284）の推定式を使う | redis:src/hyperloglog.c:37-55,194-200,1044-1119 |
| 形 | 新しい型は作らず String に格納する。ヘッダ 16 バイト: magic "HYLL"、encoding（HLL_DENSE/HLL_SPARSE）、未使用 3 バイト、キャッシュした基数（LE 64bit。最上位ビットが無効フラグ） | redis:src/hyperloglog.c:43,65-86,183-192 |
| dense/sparse | dense は 12288 バイト。sparse は ZERO/XZERO/VAL の 3 種類のオペコードによる RLE。`hll-sparse-max-bytes`（既定 3000）を超えると dense に変わる | redis:src/hyperloglog.c:88-174,692-716; redis.conf:2441 |
| ハッシュ | MurmurHash64A、seed 0xadc83b19 | redis:src/hyperloglog.c:480 |
| コマンド | `PFADD`、`PFCOUNT key [key…]`（複数キーなら和集合の基数）、`PFMERGE dest src…` | redis:src/hyperloglog.c:1642,1696-1711,1791 |
| 取り出し・書き戻し | 公式文書: 「String として格納されるので、GET で直列化し SET で戻せる」。読み込み時は magic と dense の長さを検査し、壊れていれば `-INVALIDOBJ` | https://redis.io/docs/latest/develop/data-types/probabilistic/hyperloglogs/（取得 2026-12-20）; redis:src/hyperloglog.c:208,1611-1640 |
| 精度 | 最大 12KB、標準誤差 0.81%、最大 2^64 要素 | 同上の公式文書 |
| 互換 | 他 DB との互換を約束した文書はない。DuckDB の旧統計形式（HLL_V1）が Redis 由来のコードを使っている（§4 参照） | — |

### 2.2 確率的データ型（旧 RedisBloom、Redis 8 から本体に統合）

| 項目 | 内容 | 出典 |
|---|---|---|
| 位置付け | 「Redis 8 から RedisBloom のデータ構造はすべて Redis に組み込まれ、単体リリースはもう行わない」 | rbloom:README.md（冒頭の NOTE） |
| 手法 | Bloom（スケーラブル、SBChain）、Cuckoo、Count-Min、Top-K（HeavyKeeper）、t-digest | rbloom:README.md（Overview）; https://redis.io/docs/latest/develop/data-types/probabilistic/top-k/（取得 2026-12-20） |
| 型 | モジュールのデータ型として登録: "MBbloom--"、"MBbloomCF"、"CMSk-TYPE"、"TopK-TYPE"、"TDIS-TYPE" | rbloom:src/rebloom.c:1703,1717; src/rm_cms.c:421; src/rm_topk.c:476; src/rm_tdigest.c:1007 |
| コマンド | BF.RESERVE/ADD/MADD/EXISTS/INSERT/CARD/SCANDUMP/LOADCHUNK、CF.*（DEL・COUNT・COMPACT・SCANDUMP・LOADCHUNK など）、CMS.INITBYDIM/INITBYPROB/INCRBY/QUERY/MERGE、TOPK.RESERVE/ADD/INCRBY/QUERY/COUNT/LIST、TDIGEST.CREATE/ADD/MERGE/QUANTILE/CDF/RANK/TRIMMED_MEAN など | rbloom:src/*.c（コマンド名を grep で抽出） |
| マージ | `CMS.MERGE`、`TDIGEST.MERGE` はある。Bloom・Cuckoo・Top-K のマージコマンドは見当たらない | 同上 |
| 取り出し | Bloom・Cuckoo は `SCANDUMP` で（反復子, データ）の組を返し、`LOADCHUNK` で戻す（1 チャンク最大 16MB） | rbloom:src/rebloom.c:472-509 |
| 直列化の版 | BF_ENCODING_VERSION 3、CF_MIN_EXPANSION_VERSION 4、CMS_ENC_VER 1、TOPK_ENC_VER 0、TDIGEST_ENC_VER 0 | rbloom:src/rebloom.c:1189-1192; src/rm_cms.h:19; src/rm_topk.h:14; src/rm_tdigest.h:14 |
| 既定値 | bf_error_rate 0.01、bf_initial_size 100、bf_expansion 2、cf_bucket_size 2、cf_initial_size 1024、cf_max_iterations 20、cf_expansion 1、t-digest compression 100、Top-K decay 0.9 | rbloom:src/config.c:14-63; src/rm_tdigest.c:35; src/rm_topk.c:22-24 |
| 食い違い | Top-K の既定値が、ソースでは width=8・depth=7、公式文書では width 7・depth 8 となっている | rbloom:src/rm_topk.c:22-23 と上記 top-k 文書 |

---

## 3. ClickHouse

| 項目 | 内容 | 出典 |
|---|---|---|
| 手法（基数） | `uniq`（適応サンプリング。ハッシュ標本は最大 65536。26.8 から 64bit 標本を追加し、数千億規模でも誤差約 1%）、`uniqCombined(HLL_precision)`（配列→ハッシュ表→HLL。既定 17、範囲 12〜20。非 String は 32bit ハッシュ）、`uniqCombined64`、`uniqHLL12`（2^12 個の 5bit セル。非推奨）、`uniqTheta`（DataSketches Theta、2^12、相対誤差 3.125%（95%）） | ch:docs/reference/functions/aggregate-functions/uniq.mdx:15-30; uniqCombined.mdx:14-44; uniqHLL12.mdx:14-31; uniqthetasketch.mdx:14-23 |
| Theta の集合演算 | `uniqThetaUnion`・`uniqThetaIntersect`・`uniqThetaNot`（状態どうしを演算するスカラー関数） | ch:docs/reference/functions/regular-functions/uniqtheta-functions.mdx:16,42,68 |
| 手法（分位） | `quantileTDigest(level)`（非決定的）、`quantileDD(relative_accuracy, level)`（24.1〜、相対誤差を保証）、`quantileGK(accuracy, level)`（23.4〜） | ch:docs/reference/functions/aggregate-functions/quantileTDigest.mdx:14-29; quantileddsketch.mdx:27; quantileGK.mdx:35 |
| 手法（頻度） | `topK(N[,load_factor[,'counts']])`（Filtered Space-Saving + Parallel Space Saving の reduce-and-combine。既定 N=10, load_factor=3）、`approx_top_k(N[,reserved])` | ch:docs/reference/functions/aggregate-functions/topK.mdx:17-28; approxtopk.mdx |
| Bloom | MergeTree の skip index `bloom_filter([false_positive_rate])`（既定 0.025、グラニュール単位） | ch:docs/reference/engines/table-engines/mergetree-family/mergetree.mdx:426-434 |
| 型 | `AggregateFunction(name[(params)], types…)`。すべての集約関数の中間状態を列に保存できる。例: `AggregateFunction(uniq, UInt64)`、`AggregateFunction(quantiles(0.5, 0.9), UInt64)` | ch:docs/reference/data-types/aggregatefunction.mdx:12-45 |
| 型（軽量） | `SimpleAggregateFunction`: f(S1∪S2)=f(f(S1)∪f(S2)) が成り立つ関数（min/max/any など）だけ。HLL 系は対象外 | ch:docs/reference/data-types/simpleaggregatefunction.mdx:13-40 |
| 状態の取り出し | `-State` コンビネータ（例: `uniqState(UserID)`）。`aggregate_function_input_format` 設定で、入力値から状態を組み立てて取り込むこともできる | ch:docs/reference/data-types/aggregatefunction.mdx:48-90; combinators.mdx:100 |
| マージ | `-Merge`、`-MergeState`、`merge(state)`、暗黙のマージ（`uniq(state)`） | ch:docs/reference/data-types/aggregatefunction.mdx:88-114; combinators.mdx:116-126 |
| 保存時のマージ | AggregatingMergeTree はパートのマージ時に、同じソートキーの行を 1 行にまとめて状態を合成する | ch:docs/reference/engines/table-engines/mergetree-family/aggregatingmergetree.mdx:13-15 |
| 分散 | uniqCombined の文書に「集約状態を大量にネットワーク転送する分散クエリ」という記述がある（状態をノード間で送る） | ch:docs/reference/functions/aggregate-functions/uniqCombined.mdx（比較の箇条書き） |
| 直列化 | 「出力形式によらず実装依存のバイナリ表現」 | ch:docs/reference/data-types/aggregatefunction.mdx:72-74 |
| 状態の版 | DataTypeAggregateFunction が状態直列化の版を持てる。版 0 は「版なし」。ATTACH 時は AST から版を読む。新しい列には現在のサーバ revision に対応する版を固定する。版が違う状態は別の型として扱う | ch:src/DataTypes/DataTypeAggregateFunction.h:14-17,85-107; src/DataTypes/DataTypeAggregateFunction.cpp:71-76,110-118,174-176; src/AggregateFunctions/IAggregateFunction.h:100-104,327-343 |
| 版の実例 | `uniq` は isVersioned（UniquesHashSet）。版 1 未満では 64bit 標本を書かない形式 | ch:src/AggregateFunctions/AggregateFunctionUniq.h:809-830,994-1002 |
| Theta 状態の中身 | DataSketches の compact theta sketch を serialize したバイト列を、長さ付きで書く | ch:src/AggregateFunctions/ThetaSketchData.h:238-255 |
| 他システムとの互換 | 一般の AggregateFunction 状態は互換を約束していない（実装依存）。uniqTheta の状態の中身は DataSketches 形式だが、外部へ持ち出せることを文書は保証していない（未確認） | — |

---

## 4. DuckDB

| 項目 | 内容 | 出典 |
|---|---|---|
| 関数（公式文書 2.0） | `approx_count_distinct(x)`（HyperLogLog）、`approx_quantile(x,pos)`（T-Digest）、`approx_top_k(arg,k)`（Filtered Space-Saving）、`reservoir_quantile(x,q,sample_size=8192)`（リザーバサンプリング） | https://duckdb.org/docs/2.0/sql/functions/aggregates.html（取得 2026-12-20） |
| HLL の精度 | approx_count_distinct は `HyperLogLogP<10>`（1024 個の 1 バイトレジスタ）。推定式は Ertl。精度パラメータは指定できない | duck:extension/core_functions/aggregate/distributive/approx_count.cpp:10-15 |
| ハッシュ | DuckDB 内部の `VectorOperations::Hash`。外部との互換は約束していない | duck:extension/core_functions/aggregate/distributive/approx_count.cpp:47-58 |
| 状態の取り出し | `approx_count_distinct(i) EXPORT_STATE` → `finalize(s)`、`combine_aggr(s)`（集約）、`to_aggregate_state(値, 'approx_count_distinct', ['BIGINT'])` | duck:test/sql/aggregate/aggregate_state_export/approx_count_distinct_export_state.test; src/function/scalar/system/aggregate_export.cpp:131-231,667-670 |
| HLL を出力したときの形 | `STRUCT(precision UTINYINT, registers UTINYINT[])`。取り込むときは precision=10、レジスタ数 1024、値の上限、NULL を検査 | duck:extension/core_functions/aggregate/distributive/approx_count.cpp:65-77,109-139,156 |
| t-digest を出力したときの形 | `STRUCT(count, min, max, centroids LIST(STRUCT(mean, weight)))`。compression 100 で固定 | duck:extension/core_functions/aggregate/holistic/approximate_quantile.cpp:235,249,285-328 |
| Top-K | capacity = k×3。k が違う状態を combine するとエラー | duck:extension/core_functions/aggregate/holistic/approx_top_k.cpp:25-27,59-67; aggregate_export.cpp:212 |
| 保存 | Parquet に書き出し、`to_aggregate_state` で読み戻すテストがある。旧来の AGGREGATE_STATE はメモリの生 BLOB で、互換テスト用の DB ファイルがある | duck:test/sql/aggregate/aggregate_state_export/state_export_parquet.test; legacy_aggregate_state.test |
| 位置付け | 構造化した出力形式は main ブランチ（2026-12-18）のもの。どのリリースから入るか、公式文書での説明はどうかは未確認 | — |
| 統計用の内部 HLL | 列統計（DistinctStatistics）は `HyperLogLogP<6>`（64 レジスタ）。保存形式 `HLLStorageType`: HLL_V1=Redis 由来（third_party の HLL_P=12）、HLL_V2=自前。StorageVersion 1.2.0 以降は V2 で書き、それより前の版を指定すると V1 に変換して書く。V1 は Redis のコード由来だが P=12 で、Redis（P=14）とはバイト互換にならない | duck:src/include/duckdb/common/types/hyperloglog.hpp:17-19,155-161; src/common/types/hyperloglog.cpp:57-80,173-197; third_party/hyperloglog/hyperloglog.cpp:208; src/include/duckdb/storage/statistics/distinct_statistics.hpp:24-26 |
| datasketches 拡張 | community 版（duckce）が固定するコミット。DuckDB 1.4 系は qfds@d758a5a（`sketch_hll`・`sketch_cpc`・`sketch_tdigest_*` などの型。実体は BLOB）。関数は `datasketch_hll(lg_k, v)`、`datasketch_hll_union`、`datasketch_cpc(_union)`、`datasketch_kll`、`datasketch_req`、`datasketch_quantiles`、`datasketch_tdigest`、`datasketch_frequent_items_weighted` など。「BLOB として直列化し、システム間で共有できる」と README にある。DuckDB 2.0 以降は Query.Farm 独自のリポジトリから配布され、community 版は案内用の空実装（qfds@2770b12c） | duckce:extensions/datasketches/description.yml; qfds:docs/README.md:9,45-71,118; query-farm/datasketches@2770b12cf880f88cab0e83848e0d37d29ee31733:src/datasketches_extension.cpp:9-12 |

---

## 5. Polars

| 項目 | 内容 | 出典 |
|---|---|---|
| 基数 | `approx_n_unique()`（Python の docstring: 「HyperLogLog++ を使う」。対応エンジン: in-memory・streaming・distributed） | polars:py-polars/src/polars/expr/expr.py:3942-3946 |
| 実装（in-memory） | polars-compute の hyperloglogplus（HLL_P=14。DataFusion のコードを借用） | polars:crates/polars-compute/src/hyperloglogplus.rs:1-6,25; crates/polars-core/src/chunked_array/ops/approx_n_unique.rs:1,29-30 |
| 実装（グループごとの reduction） | `CardinalitySketch`（m=256、誤差約 6.5%、HLL++ のバイアス補正なし）。状態を `Array(UInt8, 256)` として出力する `new_approx_n_unique_state_reduction` がある。Python API から呼べる形は見当たらない | polars:crates/polars-utils/src/cardinality_sketch.rs:13-31; crates/polars-expr/src/reduce/approx_n_unique.rs:9-27,84-90,150-165 |
| 分位 | `approx_quantile(q, method='auto'\|'kll'\|'req_lo'\|'req_hi'\|'req_both', error=0.001, error_tightness='empirical')`（unstable）。auto の場合、すべての分位が 0.05〜0.95 なら KLL、そうでなければ REQ | polars:py-polars/src/polars/expr/expr.py:3978-4020; crates/polars-compute/src/approx_quantile.rs:16-60 |
| 型 | スケッチ用の dtype はない | — |
| 直列化・互換 | 利用者向けにはなし | — |

---

## 6. Apache DataFusion

| 項目 | 内容 | 出典 |
|---|---|---|
| 関数 | `approx_distinct(expr)`（HyperLogLog）、`approx_median(expr)`、`approx_percentile_cont(p[, centroids]) WITHIN GROUP (ORDER BY x)`（t-digest。centroids の既定 100）、`approx_percentile_cont_with_weight` | df:docs/source/user-guide/sql/aggregate_functions.md:1096-1197; datafusion/functions-aggregate/src/approx_percentile_cont.rs:67,105-106 |
| HLL | HLL_P=14（16384 レジスタ）。ハッシュは `HLL_RANDOM_STATE`（datafusion_common） | df:datafusion/functions-aggregate/src/hyperloglog.rs:30-35,46 |
| 状態 | `state_fields`: `hll_registers` は Binary（16384 バイトちょうど）。Boolean と 8/16bit 整数は正確なビットマップを使う | df:datafusion/functions-aggregate/src/approx_distinct.rs:56-80,681-705,745-768 |
| t-digest 状態 | `to_scalar_state` = [max_size(UInt64), sum, count, max, min, centroids(List<Float64>)]。DEFAULT_MAX_SIZE=100 | df:datafusion/functions-aggregate-common/src/tdigest.rs:26,563-579 |
| マージ | 部分集約→最終集約の merge_batch | df:datafusion/functions-aggregate/src/approx_distinct.rs:111,214,265 |
| 列型 | スケッチ用の SQL 型はない | — |

---

## 7. Elasticsearch / OpenSearch

| 項目 | 内容 | 出典 |
|---|---|---|
| 基数 | `cardinality` 集約（HyperLogLog++）。`precision_threshold` の既定は 3000、最大 40000。メモリは約 c×8 バイト | es:docs/reference/aggregations/search-aggregations-metrics-cardinality-aggregation.md:47-79 |
| 実装 | まず linear counting で始め、閾値を超えたら HLL に切り替える。DEFAULT_PRECISION=14、precision は 4〜18 | es:server/src/main/java/org/elasticsearch/search/aggregations/metrics/HyperLogLogPlusPlus.java:39-49,60-66; AbstractCardinalityAlgorithm.java:17-18 |
| 部分状態 | シャード間の transport で `writeTo`: precision、アルゴリズム種別、ハッシュ列またはレジスタ列 | es:server/src/main/java/org/elasticsearch/search/aggregations/metrics/AbstractHyperLogLogPlusPlus.java:88-106 |
| ハッシュの事前計算 | `mapper-murmur3` プラグインで、インデックス時にハッシュを計算して保存できる | es:docs/reference/elasticsearch-plugins/mapper-murmur3.md; cardinality-aggregation.md:92-97 |
| HLL の保存 | HLL の状態を保存するフィールド型はない（mapping-reference の型一覧にない） | es:docs/reference/elasticsearch/mapping-reference/（ファイル一覧） |
| 分位 | `percentiles`: TDigest（`compression` 既定 100、最大ノード数 20×compression、`execution_hint: high_accuracy`）または HDR（`number_of_significant_value_digits`） | es:docs/reference/aggregations/search-aggregations-metrics-percentile-aggregation.md:224-310 |
| 分布の保存 | `histogram`（values/counts の組。T-Digest でも HDR でも使える「アルゴリズム非依存」の形） | es:docs/reference/elasticsearch/mapping-reference/histogram.md:38-57 |
| 分布の保存 | `tdigest` フィールド（stack: preview 9.3。centroids/counts と任意で sum・min・max。`compression` 既定 100、`digest_type`） | es:docs/reference/elasticsearch/mapping-reference/t-digest.md:1-60 |
| 分布の保存 | `exponential_histogram`（preview 9.3 / ga 9.4、OpenTelemetry 互換、scale パラメータ） | es:docs/reference/elasticsearch/mapping-reference/exponential-histogram.md:3,68-80 |
| 事前集計値 | `aggregate_metric_double`（min/max/sum/value_count） | es:docs/reference/elasticsearch/mapping-reference/aggregate-metric-double.md |
| ES\|QL | `COUNT_DISTINCT`（近似）。histogram 系フィールドを集約関数で直接扱える（3 種類の型、`::tdigest` へのキャスト） | es:docs/reference/query-languages/esql/_snippets/generated/x-pack-esql/functions/description/count_distinct.md; docs/reference/query-languages/esql/esql-histogram-fields.md |
| OpenSearch | HyperLogLogPlusPlus（DEFAULT_PRECISION=14）、`precision_threshold`。保存用のフィールド型は未確認 | os:server/src/main/java/org/opensearch/search/aggregations/metrics/HyperLogLogPlusPlus.java:66-83; CardinalityAggregationBuilder.java:71 |

---

## 8. MySQL / CockroachDB / TiDB

| 製品 | 項目 | 内容 | 出典 |
|---|---|---|---|
| MySQL 9.7 | 集約関数 | 近似集約・スケッチは一つもない（COUNT(DISTINCT) は正確な値） | https://dev.mysql.com/doc/refman/9.7/en/aggregate-functions.html（取得 2026-12-20） |
| MySQL 9.7 | 統計 | ヒストグラム（singleton / equi-height）を `ANALYZE TABLE` で作り、データ辞書の column_statistics に保存。`sampling-rate` を記録。用途はオプティマイザの選択率推定 | https://dev.mysql.com/doc/refman/9.7/en/optimizer-statistics.html（取得 2026-12-20） |
| CockroachDB | SQL | 近似集約はない（生成された関数一覧にあるのは percentile_cont/disc の正確版だけ） | crdb:docs/generated/sql/aggregates.md:342-350 |
| CockroachDB | 統計 | `CREATE STATISTICS` の sampler が axiomhq/hyperloglog v0.2.5 の `New14()` を使う。分散した各ノードが MarshalBinary した結果を集約側で UnmarshalBinary してマージし、distinct_count を推定 | crdb:pkg/sql/rowexec/sampler.go:13,37,128,429; pkg/sql/rowexec/sample_aggregator.go:377-405; go.mod:127 |
| TiDB | SQL | `APPROX_COUNT_DISTINCT(expr,…)`: BJKST（32bit ハッシュの標本。最大 2^16 個まで保持して間引く）。部分集約では Serialize したバイト列を受け渡す | tidb:pkg/parser/ast/functions.go:1084-1087; pkg/executor/aggfuncs/func_count_distinct.go:750-790,1100-1140; pkg/executor/aggfuncs/builder.go:124-143; https://docs.pingcap.com/tidb/stable/aggregate-group-by-functions/（v8.5、取得 2026-12-20） |
| TiDB | SQL | `APPROX_PERCENTILE(expr, 1..100)`: 名前は近似だが、TiDB 側の実装は値をすべて保持して k 番目を選ぶ（nearest-rank の正確な計算）。部分集約モードの扱いや TiFlash 側の実装は未確認 | tidb:pkg/executor/aggfuncs/func_percentile.go:40-44; builder.go:172-205 |
| TiDB | 統計 | FMSketch（Flajolet-Martin の変種: ハッシュ集合＋マスク）、CMSketch（depth×width）、TopN。いずれもオプティマイザの内部用 | tidb:pkg/statistics/fmsketch.go:40-69; pkg/statistics/cmsketch.go:54-77 |

---

## 本文（観察）

1. 値・型として保存できるのは PostgreSQL の拡張（hll、DataSketches、Toolkit）、ClickHouse（AggregateFunction）、DuckDB（AGGREGATE_STATE / EXPORT_STATE、datasketches 拡張）、Redis（String に格納、旧 RedisBloom はモジュール型）、Elasticsearch（分布系だけ: histogram/tdigest/exponential_histogram）。Polars・DataFusion・MySQL・CockroachDB・TiDB は、集約関数か内部統計だけ。
2. 外部との互換を公開仕様として約束しているのは二つだけ。postgresql-hll（hll storage spec v1.0.0。java/js/go の実装あり）と DataSketches（「言語・システムをまたいでバイナリ互換」）。ClickHouse は自ら「実装依存」と書き、代わりに状態の版番号の仕組みを持つ。DuckDB の HLL 出力は論理型（STRUCT）だが、ハッシュ関数が内部のものなので、他システムの HLL とは合わせられない。
3. パラメータが違う状態のマージは、postgresql-hll ではエラー、Toolkit では assert で停止、DuckDB の approx_top_k では k 違いがエラー、DuckDB の HLL は precision が固定（10）。自動で縮退させて合わせる実装は今回の範囲では見当たらなかった（DataSketches HLL の union が lg_k を引数に取ることは関数シグネチャで確認したが、縮退の動作そのものは未確認）。
4. 精度の既定値は製品ごとにばらばら。HLL のレジスタ数 2^p は、Redis 14、postgresql-hll 11、DataSketches HLL 12、ClickHouse uniqCombined 17、DuckDB 10、Polars 14（グループ reduction は m=256）、DataFusion 14、ES 14、Toolkit の approx_count_distinct 15、CockroachDB 統計 14。
5. 「近似」という名前でも、中身は HLL とは限らない。ClickHouse `uniq`・TiDB は BJKST 系の適応サンプリング、TiDB の APPROX_PERCENTILE は正確な計算、DuckDB の reservoir_quantile はサンプリング。

## 要約（5 行）

- 型として持ち、状態を取り出し、マージまでできる最も一般的な仕組みは ClickHouse の `AggregateFunction` + `-State`/`-Merge` と AggregatingMergeTree。DuckDB main ブランチの `EXPORT_STATE`/`combine_aggr`/`to_aggregate_state` がそれに続く（HLL の状態は STRUCT で表に出る）。
- 専用の型を持つのは PostgreSQL の拡張（`hll`、DataSketches の 9 型、Toolkit の HyperLogLog/UddSketch/TDigest）と、DuckDB の datasketches 拡張（BLOB の型）。
- 外部と互換のあるバイナリ形式は、hll storage spec v1.0.0（postgresql-hll）と Apache DataSketches 形式の二つ。どちらも他言語の実装がある。
- Redis は HLL を String として保存し、GET/SET で出し入れできる。Bloom・Cuckoo・CMS・Top-K・t-digest は Redis 8 で本体に統合された。
- Polars・DataFusion・MySQL・CockroachDB・TiDB にスケッチの型はない。Elasticsearch は分布（t-digest・指数ヒストグラム）なら保存できるが、HLL は保存できない。

## 未確認の項目

- DuckDB: 構造化した `EXPORT_STATE` 形式（STRUCT）がどのリリースから入るか。公式文書での説明（duckdb.org の 2.0 文書ページに該当の節が見つからなかった）。
- DuckDB datasketches 拡張: DuckDB 2.0 向け（Query.Farm 配布）の関数一覧と形式の版。
- DataSketches: ライブラリの版をまたぐ直列化の互換。HLL の union で lg_k が違うときの具体的な動作。
- ClickHouse: uniqTheta の状態を外部の DataSketches でそのまま読めるかどうか（中身は compact theta だが、長さの前置きがあり、文書は保証していない）。finalizeAggregation などの補助関数は今回読んでいない。
- Redis 8: 確率的データ型の公式文書は「Redis Open Source に含まれる」とあるが、最小のバージョン番号は書かれていない（RedisBloom の README は Redis 8 と書いている）。
- Redis Top-K の既定の width/depth: ソース（8/7）と文書（7/8）が食い違う。
- OpenSearch: HLL や分布を保存するフィールド型の有無（ES の 9.x の型は fork 後の機能のため）。
- TiDB: APPROX_PERCENTILE の部分集約（Partial モード）の扱いと、TiFlash 側の実装。
- Polars: `new_approx_n_unique_state_reduction` を使っている箇所（distributed エンジン向けとみられるが、呼び出し元はこの sparse clone の範囲で見つからなかった）。
- TimescaleDB Toolkit の freq_agg・count_min_sketch が安定版に入ったかどうか（今回のソースでは `toolkit_experimental` スキーマ）。
