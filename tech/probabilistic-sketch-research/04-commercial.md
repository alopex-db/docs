# 商用・クラウド DB における確率的データ構造（スケッチ）の扱い

調査日: 2026-12-20。出典は公式ドキュメント（ページ URL、版の記載があれば版）とソースコード（repo@SHA:path:行）のみ。
ページに版の記載がないものは「参照日 2026-12-20」とする。WebFetch が返した保存コピーの取得日が分かったものは併記した。
確かめられなかったことは「未確認」と書いた。本文中の「推測」は出典の記述から私が読み取ったもので、出典に明記はない。

対象: BigQuery / Snowflake / Databricks / Amazon Redshift / Oracle Database / SQL Server・Azure SQL・Fabric / Azure Data Explorer (Kusto) / Vertica。

---

## 0. 全体比較（一覧）

| 製品 | スケッチ手法 | 列の型として保存 | 中間状態の取り出し | マージ | 直列化形式の公開・互換 | 精度パラメータ（既定） |
|---|---|---|---|---|---|---|
| BigQuery | HLL++、KLL（組み込み）。DataSketches は Apache 提供の UDF/UDAF（HLL, CPC, Theta, Tuple, KLL, REQ, t-digest, Frequent Items） | 専用型なし。`BYTES` 列 | `HLL_COUNT.INIT` / `KLL_QUANTILES.INIT_*` が BYTES を返す | `HLL_COUNT.MERGE_PARTIAL`, `KLL_QUANTILES.MERGE_PARTIAL` | HLL++ は ZetaSketch（protobuf `AggregatorStateProto`）。Dataflow/Beam・Spark・ZetaSketch と相互利用可と明記 | HLL++ precision 10–24（既定15、95%CI ±1.15%）、KLL 既定 1000 |
| Snowflake | HLL、t-digest、Space-Saving、MinHash | 専用型なし。状態は BINARY（HLL）等 | `*_ACCUMULATE`、`MINHASH` | `*_COMBINE` | HLL のバイナリは「独自形式で将来変わりうる」。長期保存用に `HLL_EXPORT` で OBJECT(JSON) 化（形式は文書化済み） | HLL precision 12 固定（平均相対誤差 1.62338%） |
| Databricks | HLL（DataSketches）、Theta、Tuple、KLL、ItemsSketch（Top-K）、Count-Min（Spark） | 専用型なし。`BINARY` 列（Top-K は STRUCT） | `hll_sketch_agg`, `theta_sketch_agg`, `kll_sketch_agg_*`, `approx_top_k_accumulate`, `count_min_sketch` | `hll_union(_agg)`, `theta_union(_agg)`, `kll_merge_agg_*`, `approx_top_k_combine` | 「Apache DataSketches ライブラリを使用」と明記。他実装とのバイナリ互換の明言はページになし | HLL lgConfigK 4–21（既定12）、Theta lgNomEntries 4–26（既定12）、KLL k 8–65535（既定200） |
| Redshift | HLL | **専用型 `HLLSKETCH`** | `HLL_CREATE_SKETCH` | `HLL_COMBINE`（集約）、`HLL_COMBINE_SKETCHES`（スカラー） | 疎は JSON、密は Base64 文字列で入出力（COPY/UNLOAD） | 既定 logm 15（小さいデータでは最大 26） |
| Oracle | 近似 distinct（アルゴリズム名は関数リファレンスに記載なし）、近似パーセンタイル、近似 Top-N | 専用型なし。`BLOB`（"detail"） | `APPROX_COUNT_DISTINCT_DETAIL`, `APPROX_PERCENTILE_DETAIL` | `APPROX_COUNT_DISTINCT_AGG`, `APPROX_PERCENTILE_AGG` | 「special format」とだけ記載。非公開 | パラメータなし（PERCENTILE は DETERMINISTIC 指定のみ）。全般で「通常 97% 超の精度（95% 信頼）」 |
| SQL Server / Azure SQL / Fabric | HLL（APPROX_COUNT_DISTINCT）、KLL（APPROX_PERCENTILE_*） | なし | なし（集約関数だけ） | なし | ― | パラメータなし。HLL: 97% の確率で誤差 2% 以内、KLL: 99% 信頼で順位誤差 1.33% 以内 |
| Azure Data Explorer (Kusto) | HLL、t-digest | `dynamic` 値として保存可（型名は関数ページに明記なし） | `hll()`, `hll_if()`, `tdigest()` | `hll_merge()`, `tdigest_merge()` | 「正確なバイナリ表現は将来変わりうる・非公開」と明記 | hll accuracy 0–4（既定1、誤差 0.8%） |
| Vertica | 近似 distinct（synopsis）、近似パーセンタイル/分位 | 専用型なし。`VARBINARY` / `LONG VARBINARY` | `APPROXIMATE_COUNT_DISTINCT_SYNOPSIS` | `APPROXIMATE_COUNT_DISTINCT_SYNOPSIS_MERGE` | 内部構造は記載なし | error-tolerance 既定 1.25%（最小 0.88、5 超は 5 扱い） |

要点: **専用の列型を持つのは Redshift (`HLLSKETCH`) だけ**。他は汎用バイナリ（BYTES/BINARY/BLOB/VARBINARY）に入れる。**状態形式を公開・可搬としているのは BigQuery（ZetaSketch protobuf）、Snowflake（HLL_EXPORT の JSON）、Redshift（JSON/Base64）、Databricks（DataSketches ライブラリ使用）**。Snowflake・Kusto は内部バイナリが将来変わりうると明記している。

---

## 1. Google BigQuery

### 1.1 手法と関数
| 区分 | 関数 | 状態の形 | 出典 |
|---|---|---|---|
| HLL++（基数） | `HLL_COUNT.INIT`, `HLL_COUNT.MERGE`, `HLL_COUNT.MERGE_PARTIAL`, `HLL_COUNT.EXTRACT` | BYTES | [BQ HLL++ functions](https://docs.cloud.google.com/bigquery/docs/reference/standard-sql/hll_functions)（関数名はページ目次で確認、本文は取得できず）、GoogleSQL 公開文書 google/zetasql@0a80a3b976a6e2e3f892ed615e63ee9c72ea8a3e:docs/hll_functions.md:135-307 |
| KLL（分位） | `KLL_QUANTILES.INIT_INT64/INIT_FLOAT64`, `MERGE_INT64/MERGE_FLOAT64`, `MERGE_PARTIAL`, `MERGE_POINT_INT64/FLOAT64`, `EXTRACT_INT64/FLOAT64`, `EXTRACT_POINT_INT64/FLOAT64` | BYTES（推測。sketches ページは「sketch」とのみ記載） | [BQ KLL quantile functions](https://docs.cloud.google.com/bigquery/docs/reference/standard-sql/kll_functions)（関数名は目次で確認）、[BQ Sketches](https://docs.cloud.google.com/bigquery/docs/sketches) |
| 近似集約（状態を出さない） | `APPROX_COUNT_DISTINCT`, `APPROX_QUANTILES`, `APPROX_TOP_COUNT`, `APPROX_TOP_SUM` | なし | google/zetasql@0a80a3b…:docs/approximate_aggregate_functions.md:18-27, 79-340、[BQ Sketches](https://docs.cloud.google.com/bigquery/docs/sketches) |
| Apache DataSketches（UDF/UDAF、組み込みではない） | `bqutil.datasketches.hll_sketch_agg_*`, `hll_sketch_union*`, `theta_sketch_*`（union/intersection/a_not_b/jaccard）, `kll_sketch_float_*`, cpc / tuple / req / tdigest / fi（frequent items） | BYTES | apache/datasketches-bigquery@9f86fbede303815f07706bb8f88d0c49c41c5675:README.md:20-23, hll/README.md:44,61-77,131-176, theta/sqlx/*, kll/sqlx/* |

### 1.2 形・マージ
- `HLL_COUNT.INIT` は「Each sketch is represented using the `BYTES` data type」。マージは `HLL_COUNT.MERGE`（推定値を返す）か `HLL_COUNT.MERGE_PARTIAL`（BYTES を返す）。（zetasql docs/hll_functions.md:143-148）
- 精度の違うスケッチを合わせると「the precision will be downgraded to the lowest precision involved in the merge」（同 :229-230, :294-297）。
- 列型は専用型ではなく BYTES。Sketches ページは日次スケッチをテーブルに保存し 7 日分をマージする例を示し、「OLAP roll-ups aren't possible with true distinct counts」と書く。（[BQ Sketches](https://docs.cloud.google.com/bigquery/docs/sketches)、保存コピー 2026-12-01）
- 近似集約関数は「don't expose and store the sketch for re-aggregation」「doesn't allow partial aggregations, re-aggregations, and custom precision」。（zetasql docs/sketches.md:166-172, docs/hll_functions.md:22-26）
- HLL++ は削除不可（「You can't delete values from an HLL++ sketch」, docs/sketches.md）。KLL は「sketches created on the same set of data with the same precision might not be identical」（[BQ Sketches](https://docs.cloud.google.com/bigquery/docs/sketches)）。

### 1.3 直列化・互換
- 「you can build sketches in external applications, like Dataflow, Apache Spark, and ZetaSketch and then consume them in GoogleSQL or vice versa」「you can use HLL++ sketches with Java」（zetasql docs/sketches.md:152-161、[BQ Sketches](https://docs.cloud.google.com/bigquery/docs/sketches) も同旨）。
- ZetaSketch（google/zetasketch）の HLL++ 実装は状態を protobuf `AggregatorStateProto`（型 `HYPERLOGLOG_PLUS_UNIQUE`、`hllplus-unique.proto`）で直列化し、encoding version は v2 のみ対応。（google/zetasketch@d098c49efb5a5bc70eec89c028a38b14b930ca98:java/com/google/zetasketch/HyperLogLogPlusPlus.java:20-27, 41-47, 76-77, 88-110）
- 例の出力 `"\010p\020\002\030\002 \013\202\007..."` は protobuf のワイヤ形式（推測：先頭 0x08 0x70 はフィールド1=112）。（zetasql docs/hll_functions.md:198-203）
- DataSketches UDF 版の形式は DataSketches の直列化形式（推測：datasketches-cpp を Emscripten で WASM 化して使う構成であるため。README.md:38-56）。組み込み HLL++ とは別形式。

### 1.4 精度
- `precision` 10–24、既定 15。`sparse_precision` は precision〜25、既定 precision+5（最大25）、0 で疎表現を無効化（GoogleSQL 文書 docs/hll_functions.md:157-166）。**BigQuery 版の構文に `sparse_precision` があるかは未確認**（BQ リファレンス本文が取得できなかった）。
- 精度表（抜粋）: 10 → 最大 1 KiB+28 B、95%CI ±6.50%／15（既定）→ 32 KiB+30 B、±1.15%／24 → 16384 KiB+32 B、±0.05%（docs/sketches.md:123-139、[BQ Sketches](https://docs.cloud.google.com/bigquery/docs/sketches)）。
- ZetaSketch: 相対誤差 1.04/√(2^precision)、上限メモリ 2^precision バイト（HyperLogLogPlusPlus.java:44-47）。
- KLL 既定 precision 1000、順位誤差 ±n/1000 を 99.999% のケースで満たす、FLOAT64 スケッチ最大 71.18 KB（[BQ Sketches](https://docs.cloud.google.com/bigquery/docs/sketches)）。KLL の precision 範囲は未確認。
- DataSketches UDF: HLL 既定 lg_k=12, tgt_type=HLL_4（datasketches-bigquery hll/README.md:44）。

### 1.5 SQL 例
```sql
-- 国ごとの HLL++ スケッチ（BYTES）を作る（zetasql docs/hll_functions.md:183-195）
SELECT country, HLL_COUNT.INIT(customer_id, 10) AS hll_sketch FROM ... GROUP BY country;
-- 保存済みスケッチを再集約
SELECT HLL_COUNT.MERGE_PARTIAL(hll_sketch) FROM ...;   -- BYTES
SELECT HLL_COUNT.MERGE(hll_sketch) FROM ...;           -- INT64
-- DataSketches UDF（datasketches-bigquery hll/README.md:131）
select bqutil.datasketches.hll_sketch_get_estimate(bqutil.datasketches.hll_sketch_agg_string(s)) from unnest(["a","b","c"]) as s;
```

---

## 2. Snowflake

### 2.1 手法と関数
| 手法 | 関数 | 出典 |
|---|---|---|
| HyperLogLog | `HLL`（別名 `APPROX_COUNT_DISTINCT`）, `HLL_ACCUMULATE`, `HLL_COMBINE`, `HLL_ESTIMATE`, `HLL_EXPORT`, `HLL_IMPORT` | [Estimating the Number of Distinct Values](https://docs.snowflake.com/en/user-guide/querying-approximate-cardinality), [HLL](https://docs.snowflake.com/en/sql-reference/functions/hll), [HLL_ACCUMULATE](https://docs.snowflake.com/en/sql-reference/functions/hll_accumulate), [HLL_EXPORT](https://docs.snowflake.com/en/sql-reference/functions/hll_export) |
| t-digest（改良版） | `APPROX_PERCENTILE`, `APPROX_PERCENTILE_ACCUMULATE`, `_COMBINE`, `_ESTIMATE` | [Estimating Percentile Values](https://docs.snowflake.com/en/user-guide/querying-approximate-percentile-values)（保存コピー 2026-12-13）, [APPROX_PERCENTILE_ESTIMATE](https://docs.snowflake.com/en/sql-reference/functions/approx_percentile_estimate) |
| Space-Saving（Top-K） | `APPROX_TOP_K`, `APPROX_TOP_K_ACCUMULATE`, `_COMBINE`, `_ESTIMATE` | [Estimating Frequent Values](https://docs.snowflake.com/en/user-guide/querying-approximate-frequent-values), [APPROX_TOP_K_ACCUMULATE](https://docs.snowflake.com/en/sql-reference/functions/approx_top_k_accumulate) |
| MinHash（Jaccard） | `MINHASH`, `MINHASH_COMBINE`, `APPROXIMATE_SIMILARITY`（別名 `APPROXIMATE_JACCARD_INDEX`） | [Estimating Similarity](https://docs.snowflake.com/en/user-guide/querying-approximate-similarity), [MINHASH](https://docs.snowflake.com/en/sql-reference/functions/minhash) |

### 2.2 形・マージ
- 4 系統とも「通常関数／_ACCUMULATE（状態を返す）／_COMBINE（状態をマージ）／_ESTIMATE（状態から推定）」の対称な関数群。専用の列型はない。
- HLL 状態は「a binary of at most 4096 Bytes」。低基数では疎表現で約 32 バイト。`CREATE TABLE ... AS SELECT HLL_ACCUMULATE(postal_code)` でテーブルに保存する例あり（[HLL_ACCUMULATE](https://docs.snowflake.com/en/sql-reference/functions/hll_accumulate)、[概要](https://docs.snowflake.com/en/user-guide/querying-approximate-cardinality)）。
- 日次で `hll_export(hll_accumulate(sourceip))` を保存し、後で `hll_estimate(hll_combine(hll_import(...)))` で年月集計する例。ベースデータ直接より約 100 倍速いとする（[概要](https://docs.snowflake.com/en/user-guide/querying-approximate-cardinality)）。
- t-digest 状態は百分位値に依存しないので一度作って何度でも問い合わせられる。`CREATE TABLE resultstate AS (SELECT APPROX_PERCENTILE_ACCUMULATE(c1) AS s ...)` → `APPROX_PERCENTILE_ESTIMATE(s, 0.01)` の例（[APPROX_PERCENTILE_ESTIMATE](https://docs.snowflake.com/en/sql-reference/functions/approx_percentile_estimate)）。
- Top-K の COMBINE は Cafaro らの並列 Space-Saving。エクスポート状態には counter の一部だけが入り、epsilon は追跡しない（[Frequent Values](https://docs.snowflake.com/en/user-guide/querying-approximate-frequent-values)）。
- HLL / ACCUMULATE 系は集約関数としてもウィンドウ関数としても使える（各関数ページ）。

### 2.3 直列化・互換
- 「The HyperLogLog states operated on by HLL_ACCUMULATE, HLL_COMBINE, and HLL_ESTIMATE are in a proprietary binary format that may change in future versions of Snowflake.」長期保存・外部ツール連携には OBJECT 化を使う（[HLL_EXPORT](https://docs.snowflake.com/en/sql-reference/functions/hll_export)、保存コピー 2026-10-27）。
- エクスポート OBJECT の形式（[概要](https://docs.snowflake.com/en/user-guide/querying-approximate-cardinality)）: `version`（実装の版番号）、`precision`（「Currently fixed to 12」）、密は `dense`（各サブストリームの最大先行ゼロ数+1、0–53）、疎は `sparse.indices`（0–4095）と `sparse.maxLzCounts`（0–53、同じ長さ）。`HLL_IMPORT` は indices の範囲と重複を検査するが、先行ゼロ数は検査せず不正値は「undefined results for HLL_ESTIMATE」。
- MinHash 状態は JSON 風 `{"state":[...], "type":"minhash", "version":1}`（[MINHASH](https://docs.snowflake.com/en/sql-reference/functions/minhash)）。
- t-digest・Space-Saving 状態の SQL 型と形式の安定性は未確認（各ページに記載なし）。

### 2.4 精度
- HLL: precision 12 固定、平均相対誤差 1.62338%（[概要](https://docs.snowflake.com/en/user-guide/querying-approximate-cardinality)）。
- t-digest: 「constant relative error」だが「no rigorous proof of any accuracy guarantees」（[Percentile Values](https://docs.snowflake.com/en/user-guide/querying-approximate-percentile-values)）。
- Space-Saving: counters 最大 100,000、k 最大 100,000、counter 1 個約 100 バイト、精度はデータの偏りに強く依存（[Frequent Values](https://docs.snowflake.com/en/user-guide/querying-approximate-frequent-values)）。counters の既定値は未確認。
- MinHash: k 最大 1024、推奨 100（[MINHASH](https://docs.snowflake.com/en/sql-reference/functions/minhash)）。

### 2.5 SQL 例
```sql
SELECT HLL_ESTIMATE(HLL_IMPORT(HLL_EXPORT(HLL_ACCUMULATE(o_orderdate)))) FROM orders;  -- HLL_EXPORT ページ
SELECT APPROXIMATE_SIMILARITY(mh) FROM (SELECT MINHASH(100, *) mh FROM mhtab1 UNION ALL SELECT MINHASH(100, *) FROM mhtab2);  -- 類似度ページの例の形
```

---

## 3. Databricks SQL / Databricks Runtime

### 3.1 手法と関数
| 手法 | 関数 | 返す型 | 版 | 出典 |
|---|---|---|---|---|
| HLL（DataSketches） | `hll_sketch_agg`, `hll_union_agg`, `hll_union`, `hll_sketch_estimate` | BINARY | DBR 13.3 LTS 以上、Databricks SQL | [hll_sketch_agg](https://docs.databricks.com/aws/en/sql/language-manual/functions/hll_sketch_agg)（保存コピー 2026-12-19）, [hll_union](https://docs.databricks.com/aws/en/sql/language-manual/functions/hll_union) |
| Theta | `theta_sketch_agg`, `theta_union(_agg)`, `theta_intersection(_agg)`, `theta_difference`, `theta_sketch_estimate` | BINARY（compact Theta Sketch） | DBR 18.0 以上 | [theta_sketch_agg](https://docs.databricks.com/aws/en/sql/language-manual/functions/theta_sketch_agg) |
| Tuple | `tuple_sketch_agg_double/integer`, `tuple_union*`, `tuple_intersection*`, `tuple_difference*`, `tuple_sketch_summary_*` 等 | 未確認（BINARY と推測） | 未確認 | [関数一覧](https://docs.databricks.com/aws/en/sql/language-manual/sql-ref-functions-builtin-alpha)（保存コピー 2026-12-16） |
| KLL | `kll_sketch_agg_bigint/double/float`, `kll_merge_agg_*`, `kll_sketch_merge_*`, `kll_sketch_get_quantile_* / get_rank_* / get_n_*`, `kll_sketch_to_string_*` | BINARY | DBR 18.0 以上 | [kll_sketch_agg_bigint](https://docs.databricks.com/aws/en/sql/language-manual/functions/kll_sketch_agg_bigint) |
| Top-K（DataSketches ItemsSketch） | `approx_top_k_accumulate`, `approx_top_k_combine`, `approx_top_k_estimate`, `approx_top_k` | STRUCT{sketch BINARY, maxItemsTracked INT, itemDataType, itemDataTypeDDL STRING} | DBR 18.1 以上 | [approx_top_k_accumulate](https://docs.databricks.com/aws/en/sql/language-manual/functions/approx_top_k_accumulate)（保存コピー 2026-11-26） |
| Count-Min | `count_min_sketch(col, eps, confidence, seed)` | バイト配列（CountMinSketch に復元可） | 未確認 | [count_min_sketch (PySpark)](https://docs.databricks.com/gcp/en/pyspark/reference/functions/count_min_sketch) |
| 状態なし | `approx_count_distinct`（dense HLL++、relativeSD 既定 5%）, `approx_percentile` / `percentile_approx` | ― | ― | [approx_count_distinct](https://docs.databricks.com/aws/en/sql/language-manual/functions/approx_count_distinct) |

### 3.2 形・マージ・直列化
- 専用型はなく BINARY に入れる。`hll_union` は既定で lgConfigK の違うスケッチの結合を拒否し、`allowDifferentLgConfigK=true` で小さい方の lgConfigK に揃える（[hll_union](https://docs.databricks.com/aws/en/sql/language-manual/functions/hll_union)）。
- 「The implementation uses the Apache Datasketches library.」（hll_sketch_agg / hll_union）。Theta は「Datasketches Theta Sketch」、Top-K は「ItemsSketch algorithm from the Apache DataSketches library」。**他言語の DataSketches 実装とのバイナリ互換を明言した文はページになし**（未確認。ライブラリの直列化形式をそのまま使うなら互換と推測）。
- `approx_count_distinct` は HLL++ だが状態を出さない（BIGINT のみ）。

### 3.3 精度
- HLL lgConfigK 4–21、既定 12。Theta lgNomEntries 4–26、既定 12（4,096）。KLL k 8–65535、既定 200。Top-K maxItemsTracked 1–1,000,000、既定 10,000。approx_count_distinct relativeSD 既定 5%。（各ページ）
- approx_percentile の accuracy 既定値は未確認（ページ未取得）。

### 3.4 SQL 例
```sql
SELECT hll_sketch_estimate(hll_sketch_agg(col, 12)) FROM VALUES (1),(1),(2),(2),(3) tab(col);  -- 3
SELECT approx_top_k_estimate(approx_top_k_accumulate(expr, 100), 2) FROM VALUES ('a'),('b'),...;
```

---

## 4. Amazon Redshift

### 4.1 手法・形
- HyperLogLog のみ。**専用データ型 `HLLSKETCH`** を持ち、テーブル列に保存できる。「This data type can be used to store sketches in an Amazon Redshift table」「You can preaggregate these datasets using HLLSKETCH values and store them in tables」（[HyperLogLog sketches](https://docs.aws.amazon.com/redshift/latest/dg/hyperloglog-overview.html)、保存コピー 2026-11-27）。
- 関数: `HLL`（推定値）, `HLL_CREATE_SKETCH`（集約、HLLSKETCH を返す）, `HLL_COMBINE`（集約マージ）, `HLL_COMBINE_SKETCHES`（スカラー、2 つを結合）, `HLL_CARDINALITY`（スケッチから推定値）。`HLL_CREATE_SKETCH` は HLLSKETCH・GEOMETRY・GEOGRAPHY・VARBYTE 以外の任意型を受け NULL を無視（[HLL_CREATE_SKETCH](https://docs.aws.amazon.com/redshift/latest/dg/r_HLL_CREATE_SKETCH.html)、[HLL_COMBINE](https://docs.aws.amazon.com/redshift/latest/dg/r_HLL_COMBINE.html)）。`HLL` と `HLL_COMBINE_SKETCHES`・`HLL_CARDINALITY` の個別ページは未読（名前はナビゲーションで確認）。
- HLLSKETCH を受け付ける非 HLL 関数は COUNT、COALESCE/NVL、CASE。圧縮エンコードは RAW のみ（[Considerations](https://docs.aws.amazon.com/redshift/latest/dg/hyperloglog-functions-usage-notes.html)）。最大サイズ 24,580 バイト（RAW）（[HLLSKETCH type](https://docs.aws.amazon.com/redshift/latest/dg/r_HLLSKTECH_type.html)、保存コピー 2026-12-17）。
- 状態を出さない近似: `APPROXIMATE COUNT(DISTINCT expr)`（HyperLogLog、相対誤差約 2%）（[COUNT](https://docs.aws.amazon.com/redshift/latest/dg/r_COUNT.html)）、`APPROXIMATE PERCENTILE_DISC(p) WITHIN GROUP (ORDER BY expr)`（quantile summary アルゴリズム、相対誤差約 0.5%、GROUP BY のグループ数上限あり）（[APPROXIMATE PERCENTILE_DISC](https://docs.aws.amazon.com/redshift/latest/dg/r_APPROXIMATE_PERCENTILE_DISC.html)）。

### 4.2 マージ・直列化
- 疎で始まり、密の大きさに達すると自動で密へ変換。入出力・表示は疎なら JSON、密なら Base64 文字列。COPY（取り込み）と UNLOAD（テキスト/CSV へ出力）が対応（[overview](https://docs.aws.amazon.com/redshift/latest/dg/hyperloglog-overview.html)、[Considerations](https://docs.aws.amazon.com/redshift/latest/dg/hyperloglog-functions-usage-notes.html)）。
- JSON 例: `{"version":1,"logm":15,"sparse":{"indices":[...],"values":[...]}}`（[HLL_CREATE_SKETCH](https://docs.aws.amazon.com/redshift/latest/dg/r_HLL_CREATE_SKETCH.html)）。疎の indices が 2^15 を大きく超える値（例 47158030）であり、疎表現は logm より高い精度で索引していると推測（overview の「up to 26」と整合）。
- 密の Base64 のバイト配置は文書化されていない（未確認）。他システムとの互換の記載なし。

### 4.3 精度
- 「default precision value of 15. This value can be up to 26 for smaller datasets」「average relative error ranges between 0.01–0.6%」（[overview](https://docs.aws.amazon.com/redshift/latest/dg/hyperloglog-overview.html)）。精度を利用者が指定する引数は `HLL_CREATE_SKETCH` にない。

### 4.4 SQL 例（[HLL_COMBINE](https://docs.aws.amazon.com/redshift/latest/dg/r_HLL_COMBINE.html)）
```sql
CREATE TABLE hll_table (sketch HLLSKETCH);
INSERT INTO hll_table SELECT hll_create_sketch(an_int) FROM a_table GROUP BY b_int;
SELECT hll_combine(sketch) AS sketches FROM hll_table;
```

---

## 5. Oracle Database（19c / 21c / 26ai）

### 5.1 手法と関数
| 区分 | 関数 | 出典 |
|---|---|---|
| 近似 distinct | `APPROX_COUNT_DISTINCT`, `APPROX_COUNT_DISTINCT_DETAIL`（BLOB）, `APPROX_COUNT_DISTINCT_AGG`, `TO_APPROX_COUNT_DISTINCT` | [APPROX_COUNT_DISTINCT_DETAIL（Release 26）](https://docs.oracle.com/en/database/oracle/oracle-database/26/sqlrf/APPROX_COUNT_DISTINCT_DETAIL.html) |
| 近似パーセンタイル | `APPROX_PERCENTILE`, `APPROX_PERCENTILE_DETAIL`（BLOB）, `APPROX_PERCENTILE_AGG`, `TO_APPROX_PERCENTILE`, `APPROX_MEDIAN` | [APPROX_PERCENTILE_DETAIL（19c）](https://docs.oracle.com/en/database/oracle/oracle-database/19/sqlrf/APPROX_PERCENTILE_DETAIL.html), [DW Guide 26 最適化](https://docs.oracle.com/en/database/oracle/oracle-database/26/dwhsg/data-warehouse-optimizations-techniques.html) |
| 近似 Top-N | `APPROX_COUNT`, `APPROX_SUM`, `APPROX_RANK`（`MAX_ERROR` で最大誤差を返す） | [APPROX_COUNT（19c）](https://docs.oracle.com/en/database/oracle/oracle-database/19/sqlrf/APPROX_COUNT.html), [DW Guide 26 分析](https://docs.oracle.com/en/database/oracle/oracle-database/26/dwhsg/sql-analysis-reporting-data-warehouses.html) |

### 5.2 形・マージ
- `*_DETAIL` は「returns a BLOB value, called a detail, which contains that information in a special format」。`*_AGG` で detail を上位粒度に集約、`TO_APPROX_*` で人が読める値に変換。日次 detail → 月次 → 年次をマテリアライズドビューに積む例（[APPROX_COUNT_DISTINCT_DETAIL](https://docs.oracle.com/en/database/oracle/oracle-database/26/sqlrf/APPROX_COUNT_DISTINCT_DETAIL.html)）。Optimizer 文書は detail を「synopses ... as a BLOB」「The database can persist the returned result to disk for further aggregation」と書く（[Query Optimizer Concepts 26](https://docs.oracle.com/en/database/oracle/oracle-database/26/tgsql/query-optimizer-concepts.html?embed=1)）。
- 近似関数を使うマテビューは高速リフレッシュされ、近似クエリは一致するマテビューへ自動リライトされる。`APPROX_PERCENTILE_DETAIL` のマテビューで `APPROX_MEDIAN` / `APPROX_PERCENTILE` がリライトされる例（[DW Guide 26 最適化](https://docs.oracle.com/en/database/oracle/oracle-database/26/dwhsg/data-warehouse-optimizations-techniques.html)、[APPROX_PERCENTILE_DETAIL](https://docs.oracle.com/en/database/oracle/oracle-database/19/sqlrf/APPROX_PERCENTILE_DETAIL.html)）。
- Top-N 系は `APPROX_RANK` を HAVING で併用必須、他の集約関数と併用不可。detail（状態）は出さない（[APPROX_COUNT](https://docs.oracle.com/en/database/oracle/oracle-database/19/sqlrf/APPROX_COUNT.html)）。

### 5.3 既存クエリの自動近似化
- `approx_for_aggregation`（傘パラメータ）、`approx_for_count_distinct`（COUNT(DISTINCT)→APPROX_COUNT_DISTINCT、既定 FALSE）、`approx_for_percentile`（PERCENTILE_CONT / PERCENTILE_DISC / ALL、既定 NONE）をセッションまたは DB 全体で設定すると、コードを変えずに正確関数を近似関数へ置き換える（[DW Guide 26 最適化](https://docs.oracle.com/en/database/oracle/oracle-database/26/dwhsg/data-warehouse-optimizations-techniques.html)、[Optimizer Concepts 26](https://docs.oracle.com/en/database/oracle/oracle-database/26/tgsql/query-optimizer-concepts.html?embed=1)）。

### 5.4 直列化・精度
- detail の形式は「special format」のみで非公開。他システムとの互換の記載なし。
- アルゴリズム: 関数リファレンスには記載なし。Optimizer 文書の近似クエリ節は「See Also: NDV Algorithms: Adaptive Sampling and HyperLogLog」と別章を参照するのみ（その章は統計収集の章で、APPROX_COUNT_DISTINCT の実装とは確認できず未確認）。
- 精度: 「Typically, the accuracy of the approximate aggregation is over 97% (with 95% confidence)」（[Optimizer Concepts 26](https://docs.oracle.com/en/database/oracle/oracle-database/26/tgsql/query-optimizer-concepts.html?embed=1)）。利用者が精度を指定する引数はない。パーセンタイルは `DETERMINISTIC` でアルゴリズムを選べ、`ERROR_RATE` / `CONFIDENCE` を結果として返せる（[DW Guide 26 分析](https://docs.oracle.com/en/database/oracle/oracle-database/26/dwhsg/sql-analysis-reporting-data-warehouses.html)）。

### 5.5 SQL 例
```sql
CREATE MATERIALIZED VIEW daily_prod_count_mv AS
  SELECT ..., APPROX_COUNT_DISTINCT_DETAIL(s.prod_id) daily_detail FROM ... GROUP BY ...;
CREATE MATERIALIZED VIEW monthly_prod_count_mv AS
  SELECT year, month, APPROX_COUNT_DISTINCT_AGG(daily_detail) monthly_detail FROM daily_prod_count_mv GROUP BY year, month;
SELECT TO_APPROX_COUNT_DISTINCT(monthly_detail) FROM monthly_prod_count_mv;
alter session set approx_for_aggregation = TRUE;
```

---

## 6. Microsoft SQL Server / Azure SQL / Fabric、Azure Data Explorer (Kusto)

### 6.1 SQL Server 系
| 関数 | 手法 | 保証 | 対象 | 出典 |
|---|---|---|---|---|
| `APPROX_COUNT_DISTINCT(expr)` | HyperLogLog（Wikipedia へのリンクのみ） | 「guarantees up to a 2% error rate within a 97% probability」 | SQL Server 2019 (15.x)、Azure SQL DB/MI、Synapse、Fabric | [APPROX_COUNT_DISTINCT](https://learn.microsoft.com/en-us/sql/t-sql/functions/approx-count-distinct-transact-sql?view=sql-server-ver17)（保存コピー 2026-12-18） |
| `APPROX_PERCENTILE_CONT(p) WITHIN GROUP (ORDER BY e)` / `APPROX_PERCENTILE_DISC` | KLL sketch | 順位ベースで「up to a 1.33% error bounds within a 99% confidence」 | SQL Server 2022 (16.x)、Azure SQL DB/MI、Fabric | [APPROX_PERCENTILE_CONT](https://learn.microsoft.com/en-us/sql/t-sql/functions/approx-percentile-cont-transact-sql?view=sql-server-ver16)（保存コピー 2026-12-16）, [APPROX_PERCENTILE_DISC](https://learn.microsoft.com/en-us/sql/t-sql/functions/approx-percentile-disc-transact-sql?view=sql-server-ver16) |

- いずれも集約関数だけで、スケッチを値として取り出す・保存する・マージする関数はページに記載なし。精度パラメータもない。

### 6.2 Azure Data Explorer (Kusto)
- 関数: `dcount()`, `dcountif()`, `hll()`, `hll_if()`, `hll_merge()`, `dcount_hll()`, `tdigest()`, `tdigest_merge()`, `percentile_tdigest()`, `percentile(s)`, `percentilesw` 等（[Aggregation functions](https://learn.microsoft.com/en-us/kusto/query/aggregation-functions?view=microsoft-fabric)、保存コピー 2026-12-19）。
- `hll(expr [, accuracy])` は「intermediate results of distinct count」を返す。accuracy 0–4、既定 1。誤差（σ）と 1 バイトカウンタ数: 0→1.6%/2^12、1→0.8%/2^14、2→0.4%/2^16、3→0.28%/2^17、4→0.2%/2^18。誤差は確率的で、99.7% が 3σ 未満（[hll()](https://learn.microsoft.com/en-us/kusto/query/hll-aggregation-function?view=microsoft-fabric)）。
- 保存: 「The results of hll(), hll_if(), and hll_merge() can be stored and later retrieved ... However, the precise binary representation of these results might change over time. There's no guarantee that these functions produce identical results for identical inputs, and therefore we don't advise relying on them.」（同上）。tdigest も同旨で「is not documented」（[tdigest()](https://learn.microsoft.com/en-us/kusto/query/tdigest-aggregation-function?view=microsoft-fabric)）。
- 値の型: 関数ページは型名を書いていない（例出力は配列）。`dynamic` であることは未確認。
- 例: `StormEvents | summarize hll(DamageProperty) by bin(StartTime,10m)`、`summarize TD=tdigest(V, W) | project P50=percentile_tdigest(TD, 50)`。

---

## 7. Vertica（OpenText Analytics Database / Rocket Software）

| 関数 | 説明 | 出典 |
|---|---|---|
| `APPROXIMATE_COUNT_DISTINCT(expr[, error-tolerance])` | error-tolerance は 2.17σ（97% 信頼区間）。既定 1.25% | [25.4.x](https://docs.vertica.com/25.4.x/en/sql-reference/functions/aggregate-functions/approximate-count-distinct/) |
| `APPROXIMATE_COUNT_DISTINCT_SYNOPSIS(expr[, error-tolerance])` | 結果を「VARBINARY or LONG VARBINARY synopsis object」に具体化。表に保存して後で使う。最小 0.88、5 超は 5 扱い | [26.1.x](https://docs.vertica.com/26.1.x/en/sql-reference/functions/aggregate-functions/approximate-count-distinct-synopsis/) |
| `APPROXIMATE_COUNT_DISTINCT_SYNOPSIS_MERGE(synopsis[, error-tolerance])` | 複数 synopsis を 1 つに（日次→年次） | [26.1.x](https://docs.vertica.com/26.1.x/en/sql-reference/functions/aggregate-functions/approximate-count-distinct-synopsis-merge/) |
| `APPROXIMATE_COUNT_DISTINCT_OF_SYNOPSIS` | synopsis から推定値 | 関数一覧 [24.2.x](https://docs.vertica.com/24.2.x/en/sql-reference/functions/aggregate-functions/) |
| `APPROXIMATE_PERCENTILE`, `APPROXIMATE_MEDIAN` | 近似パーセンタイル。アルゴリズム・状態の有無は未確認（ページが robots で取得不可） | 関数一覧 [24.2.x](https://docs.vertica.com/24.2.x/en/sql-reference/functions/aggregate-functions/) |
| `APPROXIMATE_QUANTILES(col USING PARAMETERS nquantiles, epsilon) OVER()` | 重み付き近似分位の配列。nquantiles 既定 11、epsilon 既定 0.001、順位を ⌊(φ±ε)N⌋ 内に保証 | [11.1.x](https://docs.vertica.com/11.1.x/en/sql-reference/functions/aggregate-functions/approximate-quantiles) |

- 誤差は「lognormally distributed with standard deviation s」。日次 synopsis を `pview_summary.daily_users_acdp` 列に保存し、MERGE で月次・年次へ積む例（[Approximate count distinct functions 11.1.x](https://docs.vertica.com/11.1.x/en/data-analysis/query-optimization/distinct-select-query-list/approximate-count-distinct-functions/)）。
- アルゴリズム名（HyperLogLog 等）は参照した版のページに記載なし（未確認）。synopsis の内部構造・他システム互換の記載なし。
- 専用型はなく VARBINARY / LONG VARBINARY。

---

## 8. ロールアップ（保存して後でマージ）と状態形式の可搬性

| 製品 | 列に保存して後でマージ | 状態形式の文書化 | 版・互換の扱い |
|---|---|---|---|
| BigQuery | 可（BYTES 列、`MERGE_PARTIAL`/`MERGE`）。Sketches ページに日次→7 日の例 | HLL++ は ZetaSketch の protobuf（OSS 実装あり、encoding v2）。KLL の形式は未確認 | Dataflow/Beam・Spark・ZetaSketch・Java と相互利用可と明記 |
| Snowflake | 可（ACCUMULATE を表に保存 → COMBINE/ESTIMATE） | HLL バイナリは非公開で将来変更ありと明記。`HLL_EXPORT` の JSON は文書化（version, precision=12, dense / sparse） | 長期保存は JSON 化を推奨。t-digest・Space-Saving の状態形式は未確認 |
| Redshift | 可（専用型 HLLSKETCH 列、`HLL_COMBINE`） | 疎=JSON（version, logm, sparse.indices/values）、密=Base64。COPY/UNLOAD 対応 | 密のバイト配置と他システム互換は未記載 |
| Databricks | 可（BINARY 列、`*_union_agg` / `*_merge_agg_*` / `approx_top_k_combine`） | DataSketches ライブラリ使用と明記 | 他実装とのバイナリ互換の明言は未確認 |
| Oracle | 可（BLOB detail、マテビューで高速リフレッシュ＋自動リライト） | 「special format」で非公開 | ― |
| Kusto | 可（保存はできるが非推奨） | 非公開、将来変更ありと明記 | ― |
| Vertica | 可（VARBINARY synopsis、MERGE） | 非公開 | ― |
| SQL Server | 不可（集約関数だけ） | ― | ― |

---

## 9. 要約（5 行）
1. 調べた 8 系統のうち 7 系統は、スケッチの中間状態を値として取り出し、表に保存し、後でマージする「init / merge / estimate」の 3 段の関数群を持つ。SQL Server だけは集約関数のみ。
2. 専用の列型を持つのは Redshift の `HLLSKETCH` だけで、他は BYTES / BINARY / BLOB / VARBINARY の汎用バイナリ列に入れる。
3. 状態形式を他システムと共有できると明記しているのは BigQuery（ZetaSketch protobuf、Beam/Spark と互換）だけ。Databricks は DataSketches ライブラリ使用と明記。Snowflake と Redshift は JSON の可搬表現を文書化している。
4. Snowflake（HLL バイナリ）と Kusto（hll/tdigest）は「内部バイナリは将来変わりうる」と明記し、長期保存は JSON 化（Snowflake）または非推奨（Kusto）とする。Oracle・Vertica は形式を公開していない。
5. 精度は BigQuery（precision 10–24、既定 15）・Databricks（lgConfigK 4–21、既定 12）・Kusto（accuracy 0–4）・Vertica（error-tolerance）が指定可能。Snowflake（12 固定）・Redshift（15 固定）・Oracle・SQL Server は指定できない。手法は HLL（全製品）、KLL（BigQuery・Databricks・SQL Server）、t-digest（Snowflake・Kusto、BigQuery の DataSketches UDF）、Space-Saving / ItemsSketch（Snowflake・Databricks）、Theta / Tuple（Databricks、BigQuery の UDF）、MinHash（Snowflake）、Count-Min（Databricks）。

## 10. 未確認の項目
- BigQuery: リファレンス本文（hll_functions / kll_functions）がページ長の制限で取得できなかった。`HLL_COUNT.INIT` の `sparse_precision` 引数が BigQuery 版にあるか、KLL の precision 範囲、KLL スケッチの直列化形式、BigQuery の DataSketches UDF が公式サポート扱いか。
- Snowflake: t-digest・Space-Saving 状態の SQL 型と形式の安定性、APPROX_TOP_K の counters 既定値。
- Databricks: DataSketches の他言語実装（Java/C++/Rust/Druid）とのバイナリ互換の明言、tuple 系の返す型と版、count_min_sketch の対応版、approx_percentile の accuracy 既定値。
- Redshift: 密表現（Base64）のバイト配置、`HLL` / `HLL_COMBINE_SKETCHES` / `HLL_CARDINALITY` の個別ページ内容、疎表現の精度（26 と推測）。
- Oracle: APPROX_COUNT_DISTINCT のアルゴリズム（HyperLogLog かどうか）、detail BLOB の形式、21c/23ai で追加・変更された点の版別差分。
- Kusto: hll/tdigest の値の型名（dynamic か）、dcount() の accuracy 引数の詳細（ページ未読）。
- Vertica: APPROXIMATE_PERCENTILE / APPROXIMATE_MEDIAN のアルゴリズムと状態の有無（ページが robots 拒否で取得不可）、synopsis のアルゴリズム名と内部構造。
