# 確率的データ構造（HyperLogLog などのスケッチ）調査

更新: 2026-12-20。調査資料（設計判断ではない）。AlopexDB v0.9 で、統計・確率的な手法による大規模データ対応の型と関数を検討する前の、手法・他 DB・業界事例の調査。

## 目的と範囲

- HyperLogLog（HLL）と、同じく「大きなデータを小さな要約に置き換え、誤差を代償に速さと大きさを得る」手法を、一次資料で調べる。
- 他 DB と処理系がそれらを「列・値の型」「取り出せる集約状態」「集約関数だけ」のどれとして持つか、状態をマージできるか、直列化の形式は何で他システムと読み合えるか、精度の既定値は何か、SQL ではどう書くかを並べる。
- 大規模データを扱う企業が、これらの手法でデータや情報を圧縮した事例と、その手法に DB が対応しているか、実装が OSS で公開されているかを調べる。

## 方法

- 一次資料だけを使った。ソースコードはコミットを固定して読み（`repo@SHA:path:行`）、公式文書は URL と版（版が無いものは取得日 2026-12-20）を書いた。論文は原典（DOI か arXiv）。二次記事と記憶では書いていない。
- 確かめられなかったことは各詳細ファイルで「未確認」とし、末尾に一覧を置いた。
- 詳細ファイル（各行に出典あり）:
  - [01 手法カタログ](probabilistic-sketch-research/01-techniques.md): 約 30 手法の原論文、誤差保証、マージ可能性、削除、ハッシュと互換
  - [02 OSS の DB](probabilistic-sketch-research/02-oss-engines.md): PostgreSQL 系、Redis、ClickHouse、DuckDB、Polars、DataFusion、Elasticsearch/OpenSearch、MySQL、CockroachDB、TiDB
  - [03 OSS の処理系と Rust クレート](probabilistic-sketch-research/03-oss-platforms-and-rust-crates.md): Apache DataSketches、Druid、Pinot、Spark、Trino/Presto、StarRocks/Doris、Rust クレート
  - [04 商用・クラウド DB](probabilistic-sketch-research/04-commercial.md): BigQuery、Snowflake、Databricks、Redshift、Oracle、SQL Server/Azure、Kusto、Vertica
  - [05 業界事例](probabilistic-sketch-research/05-industry-cases.md): Reddit、Twitter/X、Meta、Google、Yahoo、LinkedIn、Netflix、Uber、Metamarkets、Cloudflare、Datadog、Amazon、Microsoft

## 1. 要点

1. **他 DB に共通する形は「状態を作る → 合わせる → 推定する」の 3 段の関数と、状態を置く値。** 状態の置き場は、専用型（Trino/Presto `HyperLogLog`・`qdigest`・`tdigest`、postgresql-hll `hll`、Redshift `HLLSKETCH`、StarRocks/Doris `HLL`、datasketches-postgresql の 9 型）、どの集約の状態でも入る汎用の状態型（ClickHouse `AggregateFunction(f, T…)`、DuckDB `AGGREGATE_STATE`）、汎用バイナリ列（Spark `BINARY`、Pinot `BYTES`、BigQuery `BYTES`、Snowflake・Databricks・Vertica・Oracle）の 3 通り。集約関数だけで状態を出せないのは Polars、DataFusion、SQL Server、MySQL、TiDB、Spark の `approx_count_distinct`。
2. **状態を値として保存し、後でマージするのが大規模データでの使われ方。** 日次の状態を週・月にまとめ直す、取り込み時に rollup する（Druid、ClickHouse AggregatingMergeTree、StarRocks/Doris 集約モデル、Pinot star-tree）、分散実行の部分集約で受け渡す（DataFusion、Spark、Elasticsearch のシャード間）。業界事例もこの使い方をしている（Meta は Presto の HLL を `VARBINARY` で Hive に保存、LinkedIn は Pinot の `BYTES` 列に Theta、Google は BigQuery と Beam の間で HLL++ の状態を受け渡す）。
3. **他システムと読み合える形式は少ない。** 公開仕様として互換を約束しているのは Apache DataSketches（言語とシステムをまたいでバイナリ互換、SerVer で後方互換）、postgresql-hll の hll storage spec v1.0.0（Java/JS/Go 実装と互換）、Google ZetaSketch（BigQuery・Beam・Spark と相互利用）の 3 つだけ。DataSketches は Druid、Pinot（Theta/CPC/KLL）、Spark 3.5+、Databricks、StarRocks `ds_*`、Doris、Trino/Presto（Theta）、Iceberg Puffin、datasketches-postgresql、DuckDB の datasketches 拡張が使う。ClickHouse・Snowflake・Kusto は「内部形式は実装依存で変わりうる」と明記し、ClickHouse は状態の版番号、Snowflake は JSON 形式の書き出しで長期保存に備える。
4. **形式が同じでも、ハッシュと入力のバイト化が同じでなければ合わせられない。** DataSketches は MurmurHash3 128bit・seed 9001、Redis は MurmurHash64A、postgresql-hll は MurmurHash3 x64 128・seed 0、ZetaSketch は fingerprint2011 で、互いに非互換。整数・文字列の型ごとにハッシュするバイト列も違う（DataSketches Rust README、Iceberg Puffin 仕様）。
5. **精度の既定値は製品ごとにばらばら。** HLL のレジスタ数 2^p は DuckDB 10、postgresql-hll 11、DataSketches・Druid・Databricks・Spark `hll_sketch_agg` 12、Snowflake 12 固定、Redis・Polars・DataFusion・Elasticsearch・StarRocks/Doris 独自 HLL 14、BigQuery 15（10–24）、Redshift 15 固定、ClickHouse `uniqCombined` 17。精度の違う状態のマージは、DataSketches と BigQuery は低い方に揃え、postgresql-hll はエラー、TimescaleDB Toolkit は assert で止まる。
6. **分位点のスケッチは「何に対する誤差か」で選ぶ。** KLL・GK・q-digest は順位の加法誤差、REQ は順位の相対誤差、DDSketch・UDDSketch・HDR は値の相対誤差、t-digest は論文自身が形式的な保証はないと書く。完全にマージできるのは KLL・REQ・DDSketch・q-digest。GK は一方向のみ、t-digest は合わせる順序で結果が変わる。
7. **業界事例は 4 系統。** 異なり数を HLL 系で数える（Google PowerDrill/BigQuery、Meta Presto、Metamarkets/Druid、Uber AresDB、Twitter Algebird）、分布をバケットや相対誤差スケッチで持つ（Google Monarch、Netflix Atlas、Datadog DDSketch）、行を間引く（Meta Scuba、Cloudflare ABR）、所属判定フィルタでメモリを減らす（Meta RocksDB の Ribbon filter、YouTube Procella の Bloom filter）。対照例として、Uber は 2026 年に財務報告用の MAU では HLL の 1–5% の誤差を許容できないとして Roaring bitmap による厳密計数を選んだ。

## 2. 手法の一覧（詳細は 01）

| 推定するもの | 手法 | 誤差の目安（原論文） | マージ | 備考 |
|---|---|---|---|---|
| 異なり数 | HyperLogLog | 相対標準誤差 ≈ 1.04/√m | レジスタの max、無損失 | 小さい基数で偏る |
| 異なり数 | HyperLogLog++ | HLL と同じ。小基数を経験的補正と疎表現で改善 | 同上 | Google、64bit ハッシュ |
| 異なり数 | Ertl 2017 の推定量 | 状態は HLL のまま補正表を不要にする | 同上 | DuckDB が採用 |
| 異なり数 | CPC | ICON ≈ 0.693/√k（HIP は 0.589/√k） | 可（マージ後は ICON の誤差） | 同精度で HLL より約 40% 小さい |
| 異なり数・集合演算 | Theta（KMV） | 不偏、RSE < 1/√(k−1) | 和・積・差 | 積・差の誤差は大きく悪化しうる |
| 異なり数＋属性 | Tuple | Theta と同じ | 可 | 要素ごとに値を持つ |
| 分位点 | KLL | 順位の加法誤差 ε | 完全 | 空間 O((1/ε)√log(1/δ)) |
| 分位点 | REQ | 順位の相対誤差 | 完全 | 裾の精度 |
| 分位点 | GK / q-digest | 順位の加法誤差 | GK は一方向のみ / q-digest は完全 | q-digest は整数域 |
| 分位点 | t-digest | 形式的保証なし | 可（順序依存） | 実用で広く使われる |
| 分位点 | DDSketch / UDDSketch | 値の相対誤差 α | 完全（α が同じもの） | Datadog、OpenTelemetry の指数ヒストグラムと同系 |
| 分位点 | HDR Histogram | 値の有効桁 | 可、減算も可 | |
| 頻度 | Count-Min / Count Sketch | 加法誤差 εN | 加算（線形） | 削除可 |
| 上位 K | Space-Saving / Misra-Gries | 加法誤差 N/k | 可 | |
| 類似度 | MinHash / b-bit MinHash | Jaccard の推定 | 要素ごとの min | Snowflake が対応 |
| 所属判定 | Bloom / Counting Bloom / Cuckoo | 偽陽性率 | Bloom は OR（推論） | Counting と Cuckoo は削除可 |
| 所属判定（静的） | XOR / binary fuse / Ribbon | 偽陽性率、理論下限に近い空間 | 不可 | 作り直しのみ |
| 標本 | リザーバサンプリング | 標本誤差 | 可 | |
| 対照（厳密） | Roaring bitmap | 誤差なし | 和・積 | StarRocks/Doris `BITMAP` |

## 3. 製品ごとの対応（詳細は 02〜04）

| 製品 | 主な手法 | 状態の置き場 | 状態の取り出し・マージ | 形式と他システムとの互換 |
|---|---|---|---|---|
| PostgreSQL 本体 | なし（HLL は内部の推定にだけ使う） | — | — | — |
| postgresql-hll | HLL（EMPTY/EXPLICIT/SPARSE/FULL） | `hll` 型（log2m、regwidth など） | `hll_add_agg`、`hll_union_agg`、`hll_cardinality`。パラメータ違いはエラー | hll storage spec v1.0.0（Java/JS/Go と互換） |
| datasketches-postgresql | HLL、CPC、Theta、Tuple、KLL、REQ ほか | `hll_sketch` など 9 型 | `*_union`、`*_merge`、Theta の積・差 | DataSketches |
| TimescaleDB Toolkit | HLL++、UddSketch、t-digest、Space-Saving | 独自型 | `rollup()` | 独自（他と非互換） |
| Redis | HLL（P=14）。Redis 8 で Bloom、Cuckoo、Count-Min、Top-K、t-digest を本体に統合 | String（HLL）、モジュール型 | `PFADD`、`PFCOUNT`、`PFMERGE`、`CMS.MERGE`、`TDIGEST.MERGE` | 独自（ヘッダ "HYLL"） |
| ClickHouse | uniq、HLL、Theta、t-digest、DDSketch、GK、Top-K、Bloom 索引 | `AggregateFunction(f, T…)`（どの集約の状態でも） | `-State`、`-Merge`、AggregatingMergeTree がパートのマージ時に状態をまとめる | 実装依存。状態の版番号あり。`uniqTheta` は DataSketches |
| DuckDB | HLL（P=10、Ertl）、t-digest、リザーバ、Top-K | `AGGREGATE_STATE`（main では HLL を `STRUCT(precision, registers)` で出す） | `EXPORT_STATE`、`finalize`、`combine_aggr`、`to_aggregate_state`。構造化出力は未リリース（main 2026-12-18） | ハッシュが内部のもので外部とは合わない。datasketches 拡張は DataSketches 形式 |
| Polars | HLL++（P=14）、KLL、REQ | なし | 利用者向けの状態 API はない | なし |
| DataFusion | HLL（P=14）、t-digest | なし | 分散の部分集約で Binary の状態を受け渡す | 約束なし |
| Elasticsearch | HLL++（cardinality）、t-digest、HDR、指数ヒストグラム | HLL の型はない。分布は `histogram`、`tdigest`、`exponential_histogram` 型 | シャード間で内部状態を受け渡す | 指数ヒストグラムは OpenTelemetry 互換 |
| MySQL / CockroachDB / TiDB | 近似関数なし / 統計の内部だけ / BJKST の `APPROX_COUNT_DISTINCT` | なし | なし | 内部のみ |
| Apache Druid | HLL、Theta、Tuple、KLL ほか（DataSketches）、旧 hyperUnique | `COMPLEX<…>` 列（取り込み時 rollup） | `DS_HLL`、`HLL_SKETCH_UNION`、`HLL_SKETCH_ESTIMATE_WITH_ERROR_BOUNDS` | DataSketches。旧 hyperUnique とは非互換と明記 |
| Apache Pinot | HLL、HLL++、ULL、Theta、CPC、t-digest、KLL | `BYTES` 列、star-tree | `*RAW*` 関数で状態を返す | Theta/CPC/KLL は DataSketches、HLL は実装ごとに別形式 |
| Apache Spark | HLL++（`approx_count_distinct`）、GK、DataSketches の HLL（3.5）・Theta・KLL・Top-K（4.1）・Tuple（4.2） | `BINARY` | `hll_sketch_agg`、`hll_union_agg`、`hll_sketch_estimate` | DataSketches（`approx_count_distinct` は状態を出せない） |
| Trino / Presto | HLL（airlift）、qdigest、tdigest、KLL、Theta（読み取り） | `HyperLogLog`、`qdigest`、`tdigest` 型、`VARBINARY` キャスト | `approx_set`、`merge`、`cardinality` | airlift 形式（Velox は同一形式と明記）。Theta は DataSketches |
| StarRocks / Doris | 独自 HLL（p=14）、Roaring `BITMAP`、PERCENTILE、QUANTILE_STATE、DataSketches 関数 | `HLL`、`BITMAP` 列（集約モデル） | `HLL_UNION_AGG`、`HLL_CARDINALITY`、`ds_*` | 独自 HLL は製品内のみ。`ds_*` は DataSketches |
| BigQuery | HLL++（10–24、既定 15）、KLL | `BYTES` | `HLL_COUNT.INIT/MERGE/MERGE_PARTIAL/EXTRACT`、`KLL_QUANTILES.*` | ZetaSketch（Beam・Spark と相互利用を明記） |
| Snowflake | HLL（12 固定）、t-digest、Space-Saving、MinHash | 値 | `*_ACCUMULATE`、`*_COMBINE`、`*_ESTIMATE`、`HLL_EXPORT`/`HLL_IMPORT` | バイナリは非公開で変わりうる。JSON 形式を文書化 |
| Databricks | DataSketches の HLL、Theta、Tuple、KLL、Top-K、Count-Min | `BINARY` | `hll_sketch_agg`、`hll_union_agg` ほか | DataSketches ライブラリ使用と明記（他実装との互換の明言は未確認） |
| Amazon Redshift | HLL（15 固定） | 専用型 `HLLSKETCH` | `HLL_CREATE_SKETCH`、`HLL_COMBINE`、`HLL_CARDINALITY` | 疎は JSON、密は Base64 で入出力 |
| Oracle | 異なり数、分位点、上位 N | `BLOB`（マテビュー） | `*_DETAIL`、`*_AGG`、`TO_APPROX_*`。既存クエリを近似に置き換えるパラメータあり | 非公開 |
| SQL Server / Azure SQL | HLL、KLL | なし | 集約関数だけ | — |
| Kusto（Azure Data Explorer） | HLL、t-digest | 値（dynamic） | `hll()`、`hll_merge()`、`tdigest_merge()` | 非公開で変わりうる、依存は非推奨と明記 |
| Vertica | HLL 系の synopsis、分位点 | `VARBINARY` | `*_SYNOPSIS`、`*_OF_SYNOPSIS` | 非公開 |

## 4. AlopexDB が互換を目標にする 2 製品での扱い

AlopexDB は SQL で DuckDB 互換、DataFrame で Polars 互換を目標にしている（docs-internal concepts/core-concepts.md）。この 2 つの扱いを分けて書く。

| | DuckDB（duckdb@7a68f047、main 2026-12-18、公式文書 2.0） | Polars（polars@4d5208aa、0.55.1） |
|---|---|---|
| 関数 | `approx_count_distinct(x)`、`approx_quantile(x, pos)`、`reservoir_quantile(x, q, sample_size=8192)`、`approx_top_k(arg, k)` | `approx_n_unique()`、`approx_quantile(q, method=…)`（unstable） |
| 手法と精度 | HLL P=10 固定（Ertl の推定量）、t-digest compression 100 固定、Top-K は capacity=k×3 | HLL++ P=14（グループごとの集約は m=256）、KLL/REQ |
| 状態 | `EXPORT_STATE`、`finalize`、`combine_aggr`、`to_aggregate_state`。HLL は `STRUCT(precision UTINYINT, registers UTINYINT[])`、t-digest は `STRUCT(count, min, max, centroids)`。Parquet への書き出しと読み戻しのテストあり | 利用者向けにはなし |
| 注意 | 構造化された状態の出力は main ブランチのもので、どのリリースから入るかは未確認。ハッシュは内部のもので外部の HLL とは合わない | スケッチ用の dtype はない |

## 5. 形式と互換（詳細は 01 §9、03 §1、04 §8）

- Apache DataSketches: little-endian 固定。preamble に SerVer と Family ID を持ち、SerVer で後方互換を約束。Java、C++、Python、Go、Rust の実装があり、TCK で相互に検証している。HLL は lgK 4〜21、型は HLL_4/6/8（同じ lgK なら精度は同じ）。精度の違う HLL の union は、見えた中で最小の lgK に揃う。
- Rust の実装: `datasketches` クレート（Apache-2.0、0.7.1、2026-12-04、実行時依存なし）が DataSketches 互換の唯一の Rust 実装。HLL、CPC、Theta、Tuple、KLL、REQ、t-digest、Frequent Items、Count-Min、Bloom、XOR、DDSketch などを持つ。0.x の間は API と受け付ける形式に破壊的変更が続いている。ほかの HLL クレートは serde 任せの Rust 内部形式で、外部互換の記述はない。外部互換を明記しているのは `roaring`（標準 Roaring 形式）と `sketches-ddsketch`（DataDog Java 形式）。AlopexDB の Cargo.lock には `metrics-util` 経由で `sketches-ddsketch` 0.3.1 がすでに入っている（機能としては使っていない）。
- 版の扱い: ClickHouse は状態の型に版番号を持つ（DataTypeAggregateFunction.h:14-17）。Doris は AGG_STATE の実装変更で非互換になると明記し、物化ビューの作り直しを求める。Snowflake は長期保存に JSON 形式の書き出しを勧める。

## 6. 業界事例（詳細は 05）

| 会社 | 手法 | DB の対応 | OSS |
|---|---|---|---|
| Google（PowerDrill → BigQuery） | HLL++（1 日約 500 万回の COUNT DISTINCT） | BigQuery `HLL_COUNT.*` | google/zetasketch（Apache-2.0、Java） |
| Google（Monarch、Procella） | 分布を値の型に、HLL と Bloom filter | 非公開エンジン | なし |
| Meta（Presto） | HLL（7〜1000 倍速く、状態は約 1KB）、`VARBINARY` で Hive に保存 | Presto/Trino `HyperLogLog`、Velox（同一形式） | prestodb/presto、airlift、velox（Apache-2.0） |
| Meta（Scuba） | 行ごとの sample rate と集計時の自動補正 | 自動補正つきの一般 DB は見つからない（ClickHouse `SAMPLE` は補正を利用者に任せる） | 非公開 |
| Meta（RocksDB） | Ribbon filter（Bloom より約 30% 小さい） | RocksDB `NewRibbonFilterPolicy` | facebook/rocksdb |
| Meta（Gorilla） | 対照例: 可逆圧縮（1.37 バイト/点）で統計的手法ではない | Prometheus の XOR チャンク | facebookarchive/beringei（archived） |
| Yahoo | DataSketches の起源 | Druid、Pinot、Spark、Databricks ほか | apache/datasketches-*（Apache-2.0） |
| LinkedIn | Pinot の Theta で集合積の基数（1TB → 120GB） | Pinot `distinctCountThetaSketch` | apache/pinot |
| Twitter/X | Algebird（HLL、Count-Min、Bloom、MinHash ほか） | Algebird 形式を読む DB は未確認 | twitter/algebird（活動中）、summingbird（archived） |
| Netflix | 固定 276 バケットの分布（PercentileTimer） | Druid contrib `spectatorHistogram` | Netflix/atlas、spectator |
| Uber | AresDB の HLL。2026 年は財務用 MAU で近似を拒否し Roaring で厳密計数 | AresDB 自身 | uber/aresdb（最終 push 2024-07） |
| Metamarkets | Druid の列に HLL | Druid `hyperUnique` | apache/druid |
| Cloudflare | 多解像度サンプリング（毎秒 7.06 億件）、Horvitz–Thompson を自前の SQL で | ClickHouse `AggregateFunction`、`SAMPLE` | ABR は未確認 |
| Datadog | DDSketch（相対誤差、完全マージ可能） | ClickHouse `quantileDD`、Druid contrib `ddSketch` | DataDog/sketches-go・-java・-py |
| Amazon | HLL | Redshift `HLLSKETCH` | なし（商用） |
| Reddit | 閲覧数の確率的計数（講演） | Redis `PFCOUNT` | 公式ブログはこの環境から読めず、HLL と Redis の使用は未確認 |

## 7. AlopexDB の既存の決まりとの関係（記録から言えること）

- 新しい値型は alopex#164 のゲートを通す。`scripts/release/type_capability_gate.py` が `docs/sql-type-capabilities.json` に、構文、カタログ、保存、WAL・スナップショット・バックアップ、分散の通信、Rust API、Python、DataFrame・Arrow・Parquet、配布の 9 つの面がそろっていることを求める。スケッチを型として足すなら、この 9 面すべてで扱いを決める必要がある。
- v0.9.0 の大きなゴールはクラスタ機能の基盤整備（alopex#943）。分散集約は alopex#195 が「集約ごとに状態をどうマージするか、厳密・近似・未対応を分類する」ことを求めている。スケッチは「ノードごとに作った状態を合わせる」ための代表的な道具なので、分散の部分集約の状態と同じ扱いになる。
- 共通 Query IR の契約（docs design/query-graph-ir-contract.md）は、部分集約の状態に「版付きの schema、結合則を満たすマージ、空と NULL の扱い」を宣言させ、再送で同じ部分結果を二重に適用しないための識別子を求めている。HLL と Theta のマージは同じ状態を二度合わせても結果が変わらないが、Count-Min、KLL、t-digest は件数を足すので二重適用で結果が変わる（推論。01 のマージ則から）。
- 保存形式を変える機能には、旧データの読み込み、再起動、失敗時の復旧が求められる（docs roadmap/v08-single-node-advancement.md L68）。スケッチを列に保存するなら、状態の形式に版を持たせることがこれにあたる。

## 8. 未確認の主な点

各詳細ファイルの末尾に全体の一覧がある。主なもの:

- DuckDB の構造化された状態出力がどのリリースから入るか、その公式文書。
- Databricks が他実装の DataSketches とバイナリ互換だという明言。
- BigQuery の KLL の形式と、HLL の sparse_precision 引数。
- Reddit の公式ブログ（この環境から読めなかった）、Instagram・Airbnb・Pinterest・Discord・Slack の一次資料。
- CPC の誤差表、Trino の tdigest/qdigest の形式。
