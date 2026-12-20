# OSS 製品・ライブラリにおける確率的データ構造（HLL など）の扱い

取得日 2026-12-20。ソースは下の固定コミットを浅く clone して読んだ。
出典の書き方: `repo@SHA先頭12桁:path:行`。SHA の全桁は §0 の表にある。公式サイトのページは URL と版（版の書いていないページは取得日）で書く。

---

## 0. 読んだ一次資料（固定 SHA）

| 略称 | リポジトリ | コミット SHA（全桁） | コミット日 | 備考 |
|---|---|---|---|---|
| ds-java | apache/datasketches-java | b902385c295359e0da609b556b0fab37646eda97 | 2026-12-18 | pom 版 9.2.0-SNAPSHOT（pom.xml:30） |
| ds-cpp | apache/datasketches-cpp | 1f0e352d9c3a538b7a603cb91761af083c8efff4 | — | sparse（hll/kll/theta のみ） |
| ds-python | apache/datasketches-python | 74efd2db74522701851b050c611fc30046b605e8 | 2026-11-19 | C++ 5.3.0 を取り込む（CMakeLists.txt:119-120） |
| ds-go | apache/datasketches-go | 9957f7167c94cda0ed229728184e6be0a8b345ee | 2026-12-19 | |
| ds-rust | apache/datasketches-rust | a8b7a1c4c5987f3d88f7aa4888ea7018f94cd033 | 2026-12-18 | crate 版 0.7.1（datasketches/Cargo.toml:20） |
| ds-web | apache/datasketches-website（datasketches.apache.org の原稿） | fbf02501427a253e5d22c221245a04d1bf980ab5 | 2026-12-12 | |
| druid | apache/druid | 514c2a4f157f260c748a3013f2384c0374590742 | 2026-12-19 | datasketches-java 6.0.0 を使用（pom.xml:98） |
| pinot | apache/pinot | cfc3152ce4ebaa3dead760285e14bd9b47a5ff3c | 2026-12-18 | datasketches-java 9.1.0、clearspring stream-lib 2.9.8、hash4j 0.31.0（pom.xml:284,283,237） |
| pinot-docs | pinot-contrib/pinot-docs（docs.pinot.apache.org の原稿） | fc18d04c54066c5285659ea038504fa905d95b16 | 2026-12-18 | |
| spark | apache/spark | 1d84366007ed43d4a07795532eb5ed698624dace | 2026-12-20 | main = 5.0.0-SNAPSHOT（pom.xml:29）、datasketches 6.2.0（pom.xml:224） |
| trino | trinodb/trino | 3f124192eb45bd7b9ab1460d8c57f467920c5a2a | 2026-12-19 | 485-SNAPSHOT（pom.xml:13）、airlift 467、datasketches 9.1.0（pom.xml:186,192） |
| airlift | airlift/airlift | 6883d567a9e29477fd087fe753a3b43724a073ec | 2026-12-19 | Trino/Presto の HLL・qdigest 形式の仕様 |
| presto | prestodb/presto | f8cd901cb98741e1b4f6e8c2b265154e28a8265e | 2026-12-17 | 0.301-SNAPSHOT（pom.xml:13） |
| iceberg | apache/iceberg | 420032016591094ebc0b4c7ac072b50d4b184a30 | 2026-12-19 | Puffin 仕様 |
| starrocks | StarRocks/starrocks | f10b10143817b883e54e6d4f9ab427fbbd4b7980 | 2026-12-19 | datasketches-cpp 4.0.0、CRoaring 4.2.1（thirdparty/vars.sh:404,277） |
| doris | apache/doris | 6aeaceeb11ca0a2b282213a1d2e61001c72f9e0f | 2026-12-20 | CRoaring 2.1.2（thirdparty/vars.sh:327） |
| doris-web | apache/doris-website（doris.apache.org の原稿） | 82bae6fa4fbcb7d747a0beb91fbf5be09360473e | 2026-12-20 | |
| Rust crate 各 repo | §7 の表に SHA | | | |

公式サイトで確認した版: Spark の公開ドキュメント最新は 4.3.0（https://spark.apache.org/docs/latest/ 「This documentation is for Spark version 4.3.0.」、取得 2026-12-20）。Trino の公開ドキュメント最新は 484（https://trino.io/docs/current/functions/datasketches.html 表題 「DataSketches functions — Trino 484 Documentation」、取得 2026-12-20）。

---

## 1. Apache DataSketches（ライブラリ本体）

### 1.1 言語ごとの実装状況

| スケッチ | Java | C++ | Python | Go | Rust（0.7.1 / HEAD） | 出典 |
|---|---|---|---|---|---|---|
| HLL（HLL_4/6/8） | ○ | ○ | ○ | ○ | ○ `hll` | ds-web@fbf02501427a:docs/Architecture/SketchesByComponent.md（Java packages 表・C++ 表）、ds-python@74efd2db7452:src/hll_wrapper.cpp、ds-go@9957f7167c94:README.md:48、ds-rust@a8b7a1c4c598:README.md:64-83 |
| CPC | ○ | ○ | ○ | ○ | ○ `cpc` | 同上（ds-go README.md:47） |
| Theta（集合演算: union/intersection/A-not-B） | ○ | ○ | ○ | ○ | ○ `theta` | 同上 |
| Tuple（Theta＋要約値。ArrayOfDoubles 等） | ○ | ○ | ○ | ○ | ○ `tuple`、`aod` | 同上 |
| KLL（分位点） | ○ | ○ | ○ | ○ | ○ `kll` | 同上 |
| REQ（相対誤差分位点） | ○ | ○ | ○ | ○（floats） | ○ `req` | 同上 |
| Classic Quantiles | ○ | ○ | ○（非推奨扱いの文書あり: docs/source/quantiles/quantiles_depr.rst） | 🚧 | ○ `quantiles`（Unreleased） | ds-rust CHANGELOG.md（Unreleased「Add Classic Quantiles」） |
| t-digest | ○ | ○ | ○ | ○（double） | ○ `tdigest` | 同上 |
| Frequent Items（Misra-Gries 系） | ○ | ○ | ○ | ○ | ○ `frequencies` | 同上 |
| Count-Min | ○ | ○ | ○ | ○ | ○ `countmin` | 同上 |
| Bloom filter | ○ | — | — | ○ | ○ `bloom` | ds-java packages `filters`; ds-go README.md:70 |
| XOR filter | ○（Family XORFILTER） | — | — | ❌ | ○ `xor` | ds-java@b902385c2953:src/main/java/org/apache/datasketches/common/Family.java:170 |
| サンプリング（Reservoir / VarOpt / EB-PPS） | ○ | ○ | ○（varopt, ebpps） | ○（EB-PPS ❌） | — | ds-go README.md:65-68 |
| Density（KDE coreset） | ○ | ○ | ○ | ❌ | ○ `density` | ds-rust README.md:64-83 |
| DDSketch / UDDSketch | — | — | — | — | ○（Rust 独自追加） | ds-rust CHANGELOG.md:40-41 |

Rust 版は「他言語の一部を実装」（ds-rust README.md:38）で、全スケッチが Cargo feature で opt-in、既定 feature は空、実行時依存なし（ds-rust datasketches/Cargo.toml:37-60、dependencies 節なし）。MSRV 1.86.0、**little-endian ターゲットのみ**（README.md:89）。

### 1.2 形（値として保存できるか）
ライブラリなので「型」は持たない。全スケッチがバイト列への直列化／復元を持ち、DB 側はそのバイト列を BINARY/VARBINARY/BYTES や独自 COMPLEX 型に入れる（§2〜§6）。「sketch image は blob of bytes で、Protobuf/Avro/Thrift 等どの手段でも運べる」（ds-web@fbf02501427a:docs/Architecture/LargeScale.md:57）。

### 1.3 マージ
- HLL: `HllUnion`（C++ `hll_union`）は lgK の違うスケッチ同士、HLL_4/6/8 の違うスケッチ同士も合わせられる。結果の精度は「union が見た lg_max_k と lg_config_k の最小値」で決まる（ds-cpp@1f0e352d9c3a:hll/include/hll.hpp:430-440）。
- Theta: union/intersection/A-not-B（集合演算）。HLL・CPC は積・差を持たない（ds-web docs/CPC/CpcSketches.md:44）。HLL と Theta は混ぜられない（ds-web docs/HLL/HllSketches.md:176）。
- マージ後も誤差保証が保たれることを、Druid 旧 HLL との比較で示している（8192 個を 100 回マージ、lgK=11 で正規化 RMS 誤差 0.0212。Druid 旧実装は約 7 倍、平均 16% 過小）（ds-web docs/HLL/HllSketchVsDruidHyperLogLogCollector.md:49-64）。

### 1.4 直列化と互換性（公式の約束）
- 言語非依存の形式。「C++ で作って直列化し Java で読み、他とマージして問い合わせできる」（ds-web docs/Architecture/KeyFeatures.md:44、SketchesByComponent.md:103-104）。
- 形式の規約: 先頭に preamble。byte0 = preamble 長（long/int 単位）、byte1 = 直列化版 SerVer、byte2 = Family ID（ds-web docs/Architecture/LargeScale.md:52-56）。Family ID の台帳は Java にある（同 :56）。例: HLL=7, KLL=15, CPC=16, REQ=17, COUNTMIN=18, TDIGEST=20, BLOOMFILTER=21, XORFILTER=22, DENSITY=23（ds-java common/Family.java:94-178）。
- 中身は little-endian の符号付き整数・IEEE-754・UTF-8・長さ前置配列。**big-endian 直列化は非対応**（ds-web LargeScale.md:48、ds-cpp README.md:20 「HLL, CPC and Theta compression assume little-endian」）。
- 全スケッチ共通の形式は無く、形式は各スケッチのソースに書かれている（LargeScale.md:49-50）。
- 版の互換: SerVer が同じなら古いソフトでも新しいソフトの像を読める。SerVer が変わったら新しいソフトが古い SerVer を読んで変換できるようにする（2012 年 Yahoo 時代の像まで読める）。合わない SerVer は例外にする（LargeScale.md:40-42）。HLL の SerVer は 1（ds-java hll/PreambleUtil.java:147、ds-rust hll/serialization.rs `SERIAL_VERSION: u8 = 1`）。
- 言語間テスト: Rust は Java/C++/Go の fixture（datasketches-tck）で検証（ds-rust README.md:91）。Java にも serde-compat の CI がある（ds-java .github/workflows/serde-compat.yml）。
- 注意（Rust README）: 直列化の互換は「同じ入力が同じハッシュ入力バイトになる」ことまでは意味しない。言語間で同じ値を同じものとして数えるには `hash::value::{raw_bytes, canonical_float, sign_extend, natural_extend}` で入力の符号化を揃え、空文字を捨てる実装と合わせるなら空文字を捨てる（ds-rust README.md:93）。既定の更新 seed は 9001（ds-java common/Util.java:110）。
- Rust 0.7.1 で HLL_6/HLL_8 の compact フラグを他言語の期待どおりに直した、という修正履歴がある（ds-rust CHANGELOG.md:62）。DDSketch/UDDSketch の Rust 版 native 直列化は「experimental」（CHANGELOG.md:40-41）。

### 1.5 精度パラメータと既定値

| スケッチ | パラメータ | 範囲 | 既定 | 誤差の目安 | 出典 |
|---|---|---|---|---|---|
| HLL | lgConfigK, tgtHllType | lgK 4〜21 | Java: lgK=12, HLL_4 | lgK=12: 1σ 1.619%, 2σ 3.183%。lgK=14: 1σ 0.812%。最大直列化サイズ lgK=12 で HLL_4 2,216B / HLL_6 3,113B / HLL_8 4,136B。空は 8B | ds-java hll/HllSketch.java:114,119; ds-rust hll/sketch.rs:84-86; ds-web docs/HLL/HllMaxSizeAndErrorTable.md（表） |
| HLL（補足） | — | — | — | 係数 0.8326/√K（Flajolet の 1.04 より約 20% 良い）。lgK=14 で RSE 0.0065 | ds-web docs/HLL/HllSketches.md:104-111 |
| Theta | nominal entries K（lgK） | — | 4096（lgK=12） | lgK=12: 1 RSE 1.563%, 2 RSE 3.125%。lgK=14: 0.781% | ds-java thetacommon/ThetaUtil.java:55; ds-web docs/Theta/ThetaErrorTable.md:33-50 |
| CPC | lgK | — | 11 | （表は ds-web docs/CPC/CpcPerformance.md、本調査では未読） | ds-java cpc/CpcSketch.java:71 |
| KLL | k | 8〜65535 | 200（正規化順位誤差 約 1.65%） | | ds-java kll/KllSketch.java:109,114; ds-web docs/KLL/KLLSketch.md:83 |
| t-digest | k | — | 200 | | ds-java tdigest/TDigestDouble.java:62 |

HLL の 3 種: HLL_8 は 1 バケット 8bit（約 K バイト、最速）、HLL_6 は約 3/4K、HLL_4 は約 K/2×1.03（例外値用の補助配列あり、最小だが最遅）。精度は 3 種とも同じ（ds-cpp hll/include/hll.hpp:52-90）。少数のうちは list/set モードで 8B から 4B ずつ増え、K の約 10% で配列に移る（同 :52-56）。

### 1.6 API 例
```rust
// ds-rust@a8b7a1c4c598:README.md（Getting started）
let mut sketch = HllSketch::new(12, HllType::Hll8).unwrap();
sketch.update("alice");
assert!(sketch.estimate() >= 3.0);
```

---

## 2. Apache Druid

| 項目 | 内容 | 出典 |
|---|---|---|
| 手法 | DataSketches 拡張: HLL、Theta、Tuple（ArrayOfDoubles）、Quantiles（classic）、KLL（doubles/floats）。旧来の組み込み `hyperUnique`/`cardinality`（独自 HLL、2^11 バケット、4bit）。contrib: t-digest、DDSketch、momentsketch | druid@514c2a4f157f:docs/development/extensions-core/datasketches-*.md; processing/src/main/java/org/apache/druid/hll/HyperLogLogCollector.java:56-70; docs/development/extensions-contrib/ |
| 形（保存） | **取り込み時にスケッチを作ってセグメントの列として保存**（rollup）。「At ingestion time, this aggregator creates the HLL sketch objects to store in Druid segments. By default, Druid reads and merges sketches at query time.」SQL 型は `COMPLEX`（HLLSketch, thetaSketch, KllDoublesSketch 等） | docs/development/extensions-core/datasketches-hll.md:26-27; docs/querying/sql-data-types.md:41,67; docs/querying/sql-scalar.md:295 |
| 中間状態の取り出し | SQL `DS_HLL(expr)`, `DS_THETA`, `DS_QUANTILES_SKETCH`, `DS_TUPLE_DOUBLES`, `TDIGEST_GENERATE_SKETCH` がスケッチ値を返す。ネイティブでは `shouldFinalize=false` で中間スケッチを返す | docs/querying/sql-aggregations.md:121,131,141,150-151,160; datasketches-hll.md:48 |
| マージ | 集約 `HLLSketchMerge`。行内の和は `HLL_SKETCH_UNION([lgK, tgtHllType], expr0, expr1, ...)`、Theta は `THETA_SKETCH_UNION/INTERSECT/NOT` | datasketches-hll.md:91-141; sql-scalar.md:233,245-247 |
| 外部で作ったスケッチの取り込み | HLL: 入力列を Base64 にした直列化スケッチを `HLLSketchMerge` で取り込む。Theta: `isInputThetaSketch=true`（Pig/Hive などで作ったもの）。旧 hyperUnique: `isInputHyperUnique` | datasketches-hll.md:100; datasketches-theta.md:58; docs/querying/hll-old.md:136 |
| 直列化・互換 | DataSketches 形式（Java 6.0.0）。旧 `hyperUnique` は DataSketches HLL/Theta と互換なし | pom.xml:98; docs/querying/aggregations.md:454 |
| 精度既定 | HLL: lgK 4〜21、既定 12、HLL_4。「lgK 16 超はほぼ改善しない」。Theta: size 既定 16384（2 の冪、問い合わせ時は取り込み時以上が必要）。KLL: k 既定 200（8〜65535）。t-digest: compression 既定 100 | datasketches-hll.md:45-51; datasketches-theta.md:59; datasketches-kll.md:60; sql-aggregations.md:159-160 |
| SQL 例 | `APPROX_COUNT_DISTINCT_DS_HLL(expr, [lgK, tgtHllType])`、`DS_HLL(expr,...)`、`HLL_SKETCH_ESTIMATE(expr[, round])`、`HLL_SKETCH_ESTIMATE_WITH_ERROR_BOUNDS(expr[, numStdDev])`、`APPROX_QUANTILE_DS(expr, p, [k])`、`DS_GET_QUANTILE(expr, fraction)`。`APPROX_COUNT_DISTINCT` の実装は設定 `druid.sql.approxCountDistinct.function` で選ぶ（既定は BUILTIN = hyperUnique 系）。結果は `useApproximateCountDistinct` に関係なく常に近似と明記 | sql-aggregations.md:82-83,120-121,140; sql-scalar.md:231-232,256 |

本文: Druid は「取り込み時 rollup で行の代わりにスケッチを列に保存し、問い合わせ時に union する」形の代表例。COMPLEX 型は GROUP BY・フィルタ・専用でない集約での動作が未定義と明記されている（sql-data-types.md:158-162）。KLL は SQL 関数が無くネイティブ集約・後集約のみ（sql-aggregations.md / sql-scalar.md に KLL 関数なし、`DECODE_BASE64_COMPLEX` の型一覧にのみ登場: sql-scalar.md:295）。

---

## 3. Apache Pinot

| 項目 | 内容 | 出典 |
|---|---|---|
| 手法 | HLL（clearspring stream-lib `HyperLogLog`）、HLL++（clearspring `HyperLogLogPlus`）、UltraLogLog（hash4j）、Theta・Tuple（IntegerSum）・CPC・KLL・Frequent Items（DataSketches Java）、t-digest（Pinot 内蔵）、q-digest（`PERCENTILEEST`、airlift QuantileDigest 由来）、RoaringBitmap（厳密 distinct） | pinot@cfc3152ce4eb:pinot-segment-local/src/main/java/org/apache/pinot/segment/local/utils/ObjectSerDeUtils.java:21-24,61-65; pinot-segment-spi/.../AggregationFunctionType.java:89-177; pinot-docs@fc18d04c5406:functions/aggregation/percentileest.md |
| 形（保存） | 直列化スケッチを **BYTES 列**に入れる。取り込み変換・スカラー関数 `toHLL`, `toThetaSketch`, `toCpcSketch`, `toULL`, `toIntegerSumTupleSketch` が bytes を返す。KLL は「外部で作った KLL Doubles sketch を binary として列に取り込める」 | pinot core/function/scalar/SketchFunctions.java:100-496; pinot-docs functions/aggregation/percentilekll.md |
| 中間状態の取り出し | `DISTINCTCOUNTRAW*` / `PERCENTILERAW*` 系が直列化スケッチを文字列（HLL は文字列、KLL/ULL は Base64、CPC・Tuple は hex）で返す。用途は「別テーブルの結果のマージ」「クライアント側バッチ後の集約」 | AggregationFunctionType.java:94,105,109,115,119,127,136,148; pinot-docs functions/aggregation/distinctcountrawhll.md; functions/sketch/README.md:22,52; percentilerawkll.md:9 |
| マージ | 集約関数が BYTES 列のスケッチを自動でマージ。スカラー `thetaSketchUnion/Intersect/Diff`、`cpcSketchUnion`、`intSumTupleSketchUnion` | SketchFunctions.java:207-424 |
| 事前集約（star-tree） | star-tree index が DISTINCTCOUNTHLL/RAWHLL、HLLPLUS、ULL、THETA、TUPLE、CPC、PERCENTILEEST、PERCENTILETDIGEST の中間状態を木のノードに保存。`functionParameters` で log2m/nominalEntries/lgK/compressionFactor を指定 | pinot-segment-local/.../aggregator/ValueAggregatorFactory.java:61-87; pinot-docs build-with-pinot/indexing/star-tree-index.md:141-189,251 |
| 直列化・互換 | HLL/HLL++ は clearspring 形式、ULL は hash4j 形式（DataSketches 互換ではない）。Theta/CPC/KLL/Tuple/Frequent は DataSketches Java 9.1.0 形式 | ObjectSerDeUtils.java:21-24; pom.xml:283-284,237 |
| 精度既定 | HLL log2m=8（star-tree も 8）、HLL++ p=14/sp=0（sp は 25 以下）、Theta 16384、Tuple lgK=14、CPC lgK=12、ULL p=12、KLL k=200。SQL 関数の Theta/CPC 文書は nominalEntries 既定 4096 と書く（定数 16384 と食い違い） | pinot-spi/.../CommonConstants.java:126-144; star-tree-index.md:165,173,185; functions/sketch/distinctcounthllplus.md; distinctcountthetasketch.md; distinctcountcpcsketch.md |
| SQL 例 | `DISTINCTCOUNTHLL(col, log2m)`、`DISTINCTCOUNTHLLPLUS(col, p, sp)`、`DISTINCTCOUNTSMARTHLL(col, 'threshold=10000;log2m=8')`（小さいうちは集合で厳密、閾値超で HLL へ）、`distinctCountThetaSketch(col, 'nominalEntries=10', pred1, pred2, 'SET_INTERSECT($1,$2)')`、`distinctCountCpcSketch(col, 'nominalEntries=256;accumulatorThreshold=10')`、`PERCENTILEKLL(col, 90, 600)`、`PERCENTILETDIGEST(col, 99.9, 1000)` | pinot-docs functions/aggregation/*.md, functions/sketch/*.md |

本文: Pinot は 1 製品の中に HLL の実装が 3 系統（clearspring HLL、HLL++、ULL）＋DataSketches（Theta/CPC）と混在し、形式も別々。「DISTINCTCOUNTSMART*」で厳密→近似の自動切替を持つ。

---

## 4. Apache Spark

| 項目 | 内容 | 出典 |
|---|---|---|
| 手法 | `approx_count_distinct` = HLL++ の **dense 版のみ**（sparse 表現なし）、6bit レジスタ。`percentile_approx`/`approx_percentile` = Greenwald-Khanna 系 `QuantileSummaries`。DataSketches 系: HLL（3.5.0〜）、Theta（4.1.0〜）、KLL（4.1.0〜、merge 集約は 4.1.2〜）、Frequent Items による `approx_top_k`（4.1.0〜）、Tuple（4.2.0〜）。Spark 独自形式: `count_min_sketch`（2.2.0〜）、`bloom_filter_agg`（内部用） | spark@1d84366007ed:sql/catalyst/src/main/scala/org/apache/spark/sql/catalyst/expressions/aggregate/HyperLogLogPlusPlus.scala:30-32,66; util/HyperLogLogPlusPlusHelper.scala:287; aggregate/ApproximatePercentile.scala:34,91; aggregate/datasketchesAggregates.scala:64,273; aggregate/thetasketchesAggregates.scala:105; aggregate/kllAggregates.scala:74,531; aggregate/ApproxTopKAggregates.scala:24,90; aggregate/tupleSketchAgg.scala:501; aggregate/CountMinSketchAgg.scala:228; analysis/FunctionRegistry.scala:810-879,1076-1115,1240-1245 |
| 形 | 専用の型は無く **BINARY** を返す。`hll_sketch_agg` は「HllSketch の updatable binary」を返す（HLL_8 固定） | datasketchesAggregates.scala:48,85,210 |
| 中間状態の取り出し | `approx_count_distinct` は状態を出せない（集約バッファ内部のみ）。DataSketches 系は `hll_sketch_agg`/`theta_sketch_agg`/`kll_sketch_agg_*`/`approx_top_k_accumulate`/`tuple_sketch_agg_*` が BINARY を返す。Theta は compact・圧縮形式（`toByteArrayCompressed`） | thetasketchesAggregates.scala:39-66 |
| マージ | 集約 `hll_union_agg(sketch[, allowDifferentLgConfigK])`、`theta_union_agg`/`theta_intersection_agg`、`kll_merge_agg_*`、`approx_top_k_combine`。スカラー `hll_union(a, b[, allowDifferentLgConfigK])`、`theta_union/difference/intersection`、`kll_sketch_merge_*` | datasketchesAggregates.scala:251-299; FunctionRegistry.scala:866-879,1076-1115 |
| 直列化・互換 | DataSketches Java 6.2.0 の形式 → 他の DataSketches 実装と同じ形式（言語間互換は §1.4 の約束による。Spark 側で他システムとの互換を検証している記述は未確認）。count_min_sketch / bloom filter は Spark 独自形式（common/sketch） | pom.xml:224; common/sketch/src/main/java/org/apache/spark/util/sketch/CountMinSketch.java, BloomFilter.java |
| 精度既定 | approx_count_distinct: `relativeSD` 既定 0.05、p = ceil(2·log2(1.106/relativeSD))、真の RSD = 1.04/√m。hll_sketch_agg: lgConfigK 既定 12（DataSketches 既定）、範囲 4〜21。Theta: lgNomEntries 既定 12、範囲 4〜26。KLL: k 既定 200。percentile_approx: accuracy 既定 10000。approx_top_k: maxItemsTracked 既定 10000（上限 1,000,000） | HyperLogLogPlusPlus.scala:58,69; HyperLogLogPlusPlusHelper.scala:43,260; datasketchesAggregates.scala:90,229-239; util/ThetaSketchUtils.scala:45-47; kllAggregates.scala:64; ApproximatePercentile.scala:62; ApproxTopKAggregates.scala:62 |
| SQL 例 | `SELECT hll_sketch_estimate(hll_sketch_agg(col, 12)) FROM ...`（関数の examples）、`approx_count_distinct(col, 0.01)`、`percentile_approx(col, 0.5, 10000)` | datasketchesAggregates.scala:59-61 |

公開版: Spark 公開ドキュメント最新 4.3.0 の SQL 関数一覧に `hll_sketch_agg`, `theta_sketch_agg`, `kll_sketch_agg_bigint`, `kll_merge_agg_bigint`, `approx_top_k`, `tuple_sketch_agg_double` が載っている（https://spark.apache.org/docs/latest/api/sql/index.html、取得 2026-12-20）。

本文: Spark は「古い組み込み HLL++（状態を出せない）」と「DataSketches 由来の BINARY を返す系列」を併存させ、後者で状態の保存・再マージを可能にした。

---

## 5. Trino と Presto

### 5.1 Trino

| 項目 | 内容 | 出典 |
|---|---|---|
| 手法 | HLL（airlift。sparse→dense）、P4HyperLogLog（常に dense）、qdigest、tdigest、SetDigest（HLL＋単一ハッシュ MinHash、Jaccard 用）、approx_most_frequent（Stream Summary＝Space-Saving 論文）。DataSketches は **Theta の読み取り専用**（datasketches コネクタ） | trino@3f124192eb45:docs/src/main/sphinx/functions/hyperloglog.md:8-13; language/types.md:987-1020; functions/aggregate.md:450-466; functions/datasketches.md |
| 形（型） | **SQL 型 `HyperLogLog`、`P4HyperLogLog`、`qdigest(T)`（T = bigint/double/real）、`tdigest`、`SetDigest`**。`HyperLogLog` は `P4HyperLogLog` に暗黙キャスト | hyperloglog.md:15-20; qdigest.md:5-10; tdigest.md:5-8; types.md:987-1009 |
| 中間状態 | `approx_set(x) -> HyperLogLog`、`qdigest_agg(x[, w[, accuracy]])`、`tdigest_agg(x[, w])`、`empty_approx_set()` | hyperloglog.md:54-69; aggregate.md:550-577 |
| マージ | 集約 `merge(HyperLogLog)`、`merge(qdigest)`、`merge(tdigest)`。qdigest は「精度を失わずマージ可能」 | hyperloglog.md:71-74; qdigest.md:9; tdigest.md:12-16 |
| 直列化 | `varbinary` へのキャストで保存・復元。HLL 形式は airlift 仕様: Murmur3-128、上位 p ビットでバケット、little-endian、p ≤ 16 向け、sparse v2 / dense v2（基準値＋4bit 差分＋overflow）。旧 sparse/dense v1 はマージを重ねた時の誤差のため廃止（dense v1 は読み込み推奨） | hyperloglog.md:22-50; airlift@6883d567a9e2:stats/docs/hll.md; stats/src/main/java/io/airlift/stats/cardinality/Format.java:18-21 |
| 精度既定 | `approx_distinct(x)` 標準誤差 2.3%（`DEFAULT_STANDARD_ERROR = 0.023`）、`approx_distinct(x, e)` の e は [0.0040625, 0.26]。「特定入力に対する誤差上限は保証しない」と明記。`approx_percentile` の実装は airlift `TDigest` | aggregate.md:425-447; core/trino-main/.../DefaultApproximateCountDistinctAggregation.java:41; ApproximateCountDistinctAggregation.java:47-48,149-155; ApproximateDoublePercentileAggregations.java:16 |
| DataSketches 連携 | `theta_sketch_union(sketch[, nominal_entries, seed]) -> varbinary`、`theta_sketch_cardinality(sketch[, seed]) -> double`。「Trino はスケッチを作らない。Spark/Hive/Pig 等の上流で作った Theta を VARBINARY 列に保存しておく。Theta 以外は非対応」 | functions/datasketches.md（Note 節・Functions 節）; 公開 484 版 https://trino.io/docs/current/functions/datasketches.html |
| Iceberg/Puffin | Iceberg コネクタの ANALYZE が列ごとの NDV を DataSketches Theta（`CompactThetaSketch`）で集め、Puffin の `apache-datasketches-theta-v1` blob として書く | plugin/trino-iceberg/.../TableStatisticsWriter.java:23-24,36-42,72,108 |
| SQL 例 | `INSERT INTO visit_summaries SELECT visit_date, cast(approx_set(user_id) AS varbinary) FROM user_visits GROUP BY visit_date;` → `SELECT cardinality(merge(cast(hll AS HyperLogLog))) FROM visit_summaries WHERE ...` | hyperloglog.md:36-50 |

### 5.2 Presto

| 項目 | 内容 | 出典 |
|---|---|---|
| 手法 | Trino と同系の HLL/P4HLL・qdigest・tdigest・SetDigest に加え、**KHyperLogLog**（2 列の関連付け。再識別リスク・uniqueness 分布）、DataSketches の **Theta と KLL を生成側として**実装（`sketch_theta`, `sketch_kll`） | presto@f8cd901cb987:presto-docs/src/main/sphinx/functions/khyperloglog.rst:2-20; sketch.rst:10-56 |
| 形（型） | `HyperLogLog`、`KHyperLogLog`、`qdigest`、`tdigest<double>`、`setdigest`、**`kllsketch[T]`**（「保存形式は little-endian の DataSketches KLL 直列化」）。Theta は `varbinary` | sketch.rst:45-48; tdigest.rst:34 |
| 中間状態・マージ | `approx_set(x[, e])`、`empty_approx_set([e])`、`merge(HyperLogLog)`、`merge_hll(array[HyperLogLog])`、`khyperloglog_agg(x, y)`、`merge_khll`、`make_set_digest`/`merge_set_digest`、`tdigest_agg(x, w, compression)`、`merge_tdigest(array)`、`destructure_tdigest`/`construct_tdigest`、`scale_tdigest`/`scale_qdigest` | hyperloglog.rst:55-92; khyperloglog.rst:26-74; setdigest.rst:64-125; tdigest.rst:34-105; qdigest.rst:35-71 |
| 精度既定 | `approx_distinct` 2.3%。`approx_percentile(x, p, accuracy)` の accuracy は最大順位誤差、既定 0.01（qdigest 系の説明）。KLL k は 8〜65535 | aggregate.rst:605-680; sketch.rst:50-56 |
| 互換 | `sketch_kll_with_k` の k は Java 版 int・C++（native）版 bigint だが同じ範囲で「エンジン間でクエリ互換」と明記 | sketch.rst:58-61 |

本文: Trino/Presto は「スケッチ専用の SQL 型を持ち、varbinary へのキャストで永続化する」型の代表。形式は airlift 独自（DataSketches とは別系統）で、DataSketches との接点は Theta（Trino は読み取りのみ、Presto は生成も）と KLL（Presto）、および Iceberg Puffin の Theta blob。

### 5.3 相互運用の例: Iceberg Puffin
Puffin 仕様の blob 型 `apache-datasketches-theta-v1` は「DataSketches の compact Theta の直列化。既定 seed の Alpha 系スケッチを作り、Iceberg の単一値直列化でバイトにした distinct 値を入れる」。blob メタデータ `ndv` に推定値を 10 進で入れてよい（iceberg@420032016591:format/puffin-spec.md:114-126）。→ 入力の符号化（何をハッシュするか）まで仕様に書いて初めて、別エンジン間で同じ値が同じ要素として数えられる例。

---

## 6. StarRocks と Apache Doris

### 6.1 StarRocks

| 項目 | 内容 | 出典 |
|---|---|---|
| 手法 | 独自 HLL（`HLL` 型、2^14 レジスタ、EMPTY/EXPLICIT/SPARSE/FULL の 4 表現）、DataSketches C++ 4.0.0 の HLL と Theta（`ds_hll_*`, `ds_theta_*`）、`BITMAP` 型（Roaring、CRoaring 4.2.1、厳密 distinct）、`PERCENTILE` 型（t-digest）、`approx_top_k`（アルゴリズム名は文書に記載なし） | starrocks@f10b10143817:be/src/types/constexpr.h:20-32; be/src/types/hll.h:65-88; be/src/exprs/agg/data_sketch/ds_hll.h:23,34-37; be/src/types/percentile_value.h:17,69; thirdparty/vars.sh:277,404 |
| 形（型） | **列型 `HLL`**（値列専用、集約型 `HLL_UNION`）、**`BITMAP`**（`BITMAP_UNION`）、**`PERCENTILE`**（`PERCENTILE_UNION`）。DataSketches 系は **VARBINARY** | docs/en/sql-reference/data-types/other-data-types/HLL.md; BITMAP.md:15-21; percentile-functions/percentile_approx_raw.md; ds_hll_accumulate.md |
| 中間状態 | `hll_hash(col)`（取り込み時に HLL 値を作る）、`hll_empty()`、`HLL_RAW_AGG`、`ds_hll_accumulate(expr[, log_k[, tgt_type]]) -> VARBINARY`、`ds_theta_accumulate`、`percentile_hash(x)` | HLL.md（Related functions）; ds_hll_accumulate.md; percentile_hash.md |
| マージ | `HLL_UNION_AGG`、`ds_hll_combine(sketch)`、`ds_theta_combine`、スカラー `ds_theta_union/intersect/a_not_b`、`percentile_union`。HLL 列への `count distinct` は自動で `HLL_UNION_AGG` に変換 | hll_union_agg.md; ds_hll_combine.md; scalar-functions/ds_theta_*.md; docs/en/using_starrocks/distinct_values/Using_HLL.md:66 |
| 直列化 | 独自 HLL: 空 80B（文書）/ 型 1B＋レジスタ 2^14（ソース `HLL_COLUMN_DEFAULT_LEN`）。160 値以下は 64bit ハッシュをそのまま保持。DataSketches 系は DataSketches C++ 形式 | HLL.md（storage 3 条件）; constexpr.h:22-26 |
| 精度既定 | 独自 HLL p=14 固定。`ds_hll_*`: log_k 4〜21、既定 17、tgt_type 既定 HLL_6（ソース `DEFAULT_HLL_LOG_K = 17`、`MAX_HLL_LOG_K = 20`）。`ds_theta_count_distinct`: 相対誤差 3.125%（95%）。`approx_top_k(expr, k=5, counter_num)`、誤差は最大 `2.0 * numRows / counter_num` | ds_hll_count_distinct.md; constexpr.h:31-32; ds_hll.h:37; ds_theta_count_distinct.md; approx_top_k.md |
| SQL 例 | `CREATE TABLE test(..., set1 hll hll_union, ...)`；`ds_hll_estimate(ds_hll_combine(sketch))`；`APPROX_TOP_K(score)` | HLL.md（Examples）; ds_hll_*.md |

注: 文書は log_k 上限 21、ソース定数 `MAX_HLL_LOG_K = 20`（constexpr.h:31）で食い違い。どちらが実際の制限か未確認。

### 6.2 Apache Doris

| 項目 | 内容 | 出典 |
|---|---|---|
| 手法 | 独自 HLL（StarRocks と同系の定数: p=14、2^14 レジスタ、160 値まで明示保持）、`BITMAP`（CRoaring 2.1.2）、`QUANTILE_STATE`（2048 値までは全保持、超えると t-digest）、汎用 `AGG_STATE`、DataSketches HLL（**読み取り・union・推定のみ**） | doris@6aeaceeb11ca:be/src/core/value/hll.h:31-37,52-60; be/src/core/value/quantile_state.h:32-37; thirdparty/vars.sh:327; be/src/exprs/datasketches_hll_util.h:22 |
| 形（型） | **列型 `HLL`, `BITMAP`, `QUANTILE_STATE`, `AGG_STATE<関数シグネチャ>`**。QUANTILE_STATE は 2.0 以降 `agg_state quantile_union(...)` の利用を推奨 | doris-web@82bae6fa4fbc:docs/sql-manual/basic-element/sql-data-types/aggregate/HLL.md; QUANTILE-STATE.md:9-20; AGG-STATE.md |
| 中間状態 | `hll_hash`、`hll_empty`、`HLL_RAW_AGG`、`hll_to_base64`/`hll_from_base64`、`to_quantile_state(x[, compression])`、`quantile_state_to_base64`、AGG_STATE の `state`/`merge`/`union` コンビネータ | doris-web docs/sql-manual/sql-functions/scalar-functions/hll-functions/; quantile-functions/; AGG-STATE.md |
| マージ | `HLL_UNION_AGG`、`QUANTILE_UNION`、`datasketches_hll_union_agg(sketch)`（別名 `ds_hll_estimate`、`datasketches_hll_estimate`）＝DataSketches HLL 直列化バイト（STRING/VARCHAR/VARBINARY）を union して推定値 DOUBLE を返す。ソースにはスカラー `datasketches_hll_downsample`（lgK を min(lg_k, 元 lgK) に、型を tgt_type〈既定 HLL_4〉に変換）もある | datasketches_hll_union_agg.md; be/src/exprs/function/function_datasketches_hll.cpp:55-66,103 |
| 直列化・互換 | 独自 HLL は Base64 で出し入れ可能。DataSketches は「`hll_sketch.serialize_compact()` などで作った DataSketches HLL の直列化バイト」を受け付ける | hll-to-base64.md:11; datasketches_hll_union_agg.md |
| 精度既定 | HLL: 「誤差は通常 1% 前後、ときに 2%」。QUANTILE_STATE compression [2048, 10000] 既定 2048（ソース最小 32）。`PERCENTILE_APPROX(col, p[, compression])` compression [2048,10000] 既定 10000 | HLL.md; QUANTILE-STATE.md:32-34; quantile_state.h:34-37; percentile-approx.md |
| 互換の注意 | AGG_STATE: 「中間状態の読み書きは集約関数の実装に強く依存し、版上げで実装が変わると非互換になりうる。その場合は物化ビューを作り直す必要があり、元の集約テーブルは使えなくなる」 | AGG-STATE.md:20 |

本文: StarRocks/Doris は「集約モデル（Aggregate table）の値列にスケッチ型を置き、取り込み時に `*_UNION` で畳み込む」形。独自 HLL は p=14 固定でパラメータなし。DataSketches は後付けで、StarRocks は生成〜推定まで、Doris は外部生成スケッチの union・推定（＋downsample）に限定。

---

## 7. AlopexDB（Rust）で使えるクレート

crates.io の値は https://crates.io/api/v1/crates/<name>（取得 2026-12-20）。リポジトリは浅い clone で README/Cargo.toml/該当ソースを読んだ。

| クレート | ライセンス | 最新版（公開日） | リポジトリ SHA（HEAD 日） | スケッチ | 直列化 | 他システムとの互換 |
|---|---|---|---|---|---|---|
| datasketches | Apache-2.0 | 0.7.1（2026-12-04） | ds-rust a8b7a1c4c598（2026-12-18） | §1.1 の Rust 列（HLL, CPC, Theta, Tuple/AoD, KLL, REQ, Quantiles〈未リリース〉, t-digest, Frequent, Count-Min, Bloom, XOR, Density, DDSketch, UDDSketch） | 各スケッチの DataSketches バイナリ形式。0.7 系でも破壊的変更が続いている（Unreleased で deserialize API 統合、末尾余りバイトを InvalidData に、HLL4 の旧非 compact 像の一部が読めなくなる等） | DataSketches Java/C++/Go と TCK で検証（README.md:91）。DDSketch は Java/Go の compact 形式と `serialize_compat` で交換、native 形式は experimental（CHANGELOG.md:40）。little-endian のみ |
| hyperloglogplus | MIT | 0.4.1（2022-06-13） | 27b24016e4b6（2022-06-13） | HLL、HLL++（sparse＋dense、precision 4〜18、sparse 25） | serde derive（Rust 側の serde 形式依存） | 他システム形式との互換の記述なし |
| hyperloglog（jedisct1） | ISC | 1.0.5（2026-12-10） | 8625cd61d29e（2026-12-10） | HLL（バイアス補正、merge） | serde（feature `with_serde`） | 記述なし |
| hyperloglog-rs | MIT | 0.1.56（2023-12-26） | 0ea0e19a99f9（2026-09-06） | HLL++、MLE 推定、union/intersection 推定（型パラメータで precision・ビット幅） | serde（optional） | 記述なし |
| cardinality-estimator（Cloudflare） | Apache-2.0 | 1.0.3（2026-02-11） | e8497bf3897d（2026-04-28） | 小基数は厳密、大基数は HLL++（LogLog-Beta 補正）。既定 P=12, W=6 | serde（独自実装の tuple 形式） | 記述なし。README は他 crate（hyperloglog, probabilistic-collections）の precision 式の誤りを指摘（README.md:65-67） |
| streaming_algorithms | MIT OR Apache-2.0 | 0.3.3（2025-10-14） | 99522db25ab4（2020-07-15、HEAD は公開より古い） | Count-Min、Top-k（CMS＋リスト）、HLL、Reservoir | serde derive | 記述なし |
| pdatastructs | MIT/Apache-2.0 | 0.7.0（2022-06-13） | d09592da46df（2026-12-07） | Count-Min、Bloom、Cuckoo、Quotient、HLL、Reservoir、t-digest、Top-K（CMSHeap、LossyCounter） | serde（optional、HLL に serde モジュール） | 記述なし |
| probabilistic-collections | MIT OR Apache-2.0 | 0.7.0（2020-05-11） | 1aa1d2343e0f（2023-01-06, GitLab） | Bloom（通常/分割/scalable/dd）、Cuckoo（通常/scalable）、Count-Min、HLL、Quotient、MinHash、SimHash | serde feature＋bincode 依存 | README が「`[T]` キーは usize 長をハッシュするので i686 で作って x86_64 で読むと結果が狂う」と警告（README.md:50-55） |
| tdigest | Apache-2.0 | 1.1.0（2026-11-30） | e01b27707a40（2026-11-29） | t-digest（mergeable） | serde feature（no_std 可） | 記述なし |
| sketches-ddsketch | Apache-2.0 | 0.4.2（2026-10-25） | 5456e9c38df7（2026-10-25） | DDSketch（Go 版の移植） | serde＋`src/encoding.rs` | encoding.rs は「DataDog sketches-java の `DDSketchWithExactSummaryStatistics` のバイナリ形式。Rust で作ったものを Java 側で復元・マージ可」と記述（encoding.rs:1-7）。AlopexDB の Cargo.lock は metrics-util 0.20.4 経由で **0.3.1** を既に含む（alopex@aedb831aad5e:Cargo.lock:3570-3588,5746-5747） |
| bloomfilter | ISC | 3.0.2（2026-09-25） | 3b1566efd3a5（2026-12-11） | Bloom | `to_bytes`/`from_bytes`/`from_slice`（lib.rs:182-219）、serde | 記述なし |
| fastbloom | MIT OR Apache-2.0 | 0.17.0（2026-03-01） | 379445e0575e（2026-10-13） | Bloom（並行版あり） | serde | 「0.17.x は以前の版と直列化非互換」（README.md:15） |
| xorf | MIT | 0.13.0（2026-08-21） | 60106e9fe010（2026-11-05） | XOR（8/16/32）、Binary Fuse（8/16/32） | serde（bincode feature は別名。README は 0.14 を記述、crates.io 最新は 0.13.0） | 記述なし |
| roaring（roaring-rs） | MIT OR Apache-2.0 | 0.12.0（2026-10-28） | 59b856672f0b（2026-12-08） | Roaring bitmap（厳密集合。BITMAP 型相当） | 標準 Roaring 形式 | 「公式 C/C++・Java・Go 実装と互換」（roaring/src/bitmap/serialization.rs:27,61-64、RoaringFormatSpec） |

本文: DataSketches 形式と互換を謳う Rust 実装は `datasketches` だけ（他の HLL クレートは serde 任せの Rust 内部形式で、他システム形式の記述なし）。外部形式との互換を明記しているのは他に roaring（標準 Roaring 形式）と sketches-ddsketch（DataDog Java 形式）。

---

## 8. 横断の観察（一次資料から言えることのみ）

1. **保存の形は 3 通り。** (a) 専用 SQL 型（Trino/Presto `HyperLogLog`/`qdigest`/`tdigest`/`kllsketch`、StarRocks/Doris `HLL`/`BITMAP`/`PERCENTILE`/`QUANTILE_STATE`/`AGG_STATE`、Druid `COMPLEX<...>`）、(b) 汎用バイナリ列（Spark BINARY、Pinot BYTES、StarRocks/Trino VARBINARY）、(c) 集約関数のみで状態を出せない（Spark `approx_count_distinct`）。
2. **マージ可能な状態を外に出す関数**（Spark `*_sketch_agg`/`*_union_agg`、Pinot `*RAW*`、Druid `DS_*`、StarRocks `ds_*_accumulate/combine`、Trino `approx_set`/`merge`）がほぼ全製品にあり、用途は事前集約（rollup、star-tree、集約モデル）と日次→週次の再集計。
3. **形式の互換は系統で分かれる。** DataSketches 系（Druid, Pinot の Theta/CPC/KLL, Spark 3.5+, StarRocks `ds_*`, Doris `datasketches_*`, Trino Theta, Presto Theta/KLL, Iceberg Puffin）は相互に読める前提。独自形式系（airlift HLL＝Trino/Presto、clearspring＝Pinot、hash4j ULL＝Pinot、StarRocks/Doris 独自 HLL、Druid hyperUnique、Spark CMS/Bloom）は互いに読めない。Druid は旧 hyperUnique と DataSketches HLL が非互換と明記（aggregations.md:454）。
4. **入力の符号化も互換の一部。** DataSketches Rust README（:93）と Iceberg Puffin（:116-119）は、バイナリ形式が同じでも「何をどうバイト化してハッシュしたか」を揃えないと同じ値が同じ要素にならないことを書いている。
5. **精度パラメータの既定は製品ごとにばらばら。** HLL の lgK/p 既定: DataSketches Java 12（HLL_4）、Druid 12（HLL_4）、Spark hll_sketch_agg 12（HLL_8 固定）、StarRocks ds_hll 17（HLL_6）、Pinot clearspring HLL 8・HLL++ 14、StarRocks/Doris 独自 HLL 14 固定、Trino/Presto 2.3%（≒2048 バケット相当の誤差。バケット数の算出は standardErrorToBuckets）。
6. **誤差の言い方。** Trino/Presto は「標準誤差 2.3%、特定入力の上限は保証しない」（aggregate.md:430-432）、Druid は「結果は常に近似」（sql-aggregations.md:83,120）、DataSketches は σ ごとの誤差表と `get_lower_bound/upper_bound`（hll.hpp:336-341）、Druid/Presto には誤差範囲付き推定関数（`HLL_SKETCH_ESTIMATE_WITH_ERROR_BOUNDS`、`sketch_theta_summary`）がある。
7. **版上げ時の互換リスクを明記している例:** Doris AGG_STATE（実装変更で非互換→物化ビュー作り直し）、fastbloom 0.17（直列化非互換）、datasketches-rust 0.x の破壊的変更、airlift の旧 v1 形式廃止。対照的に DataSketches は SerVer による後方互換を約束（LargeScale.md:40-42）。

---

## 9. 要約（5行）

1. 確率的構造を「値として保存・再マージ」できる製品は、専用型（Trino/Presto、StarRocks/Doris、Druid COMPLEX）か汎用バイナリ列（Spark、Pinot、StarRocks VARBINARY）に状態を置き、`*_agg`→`*_union/merge`→`*_estimate` の 3 段 API を持つのが共通形。
2. 他システムと読み合える形式は事実上 Apache DataSketches だけで、Druid・Pinot（Theta/CPC/KLL）・Spark 3.5+・StarRocks・Doris・Trino/Presto（Theta）・Iceberg Puffin が採用。形式は little-endian 固定、preamble＋SerVer＋Family ID、SerVer で後方互換を約束。
3. それ以外（airlift HLL、clearspring、hash4j ULL、StarRocks/Doris 独自 HLL p=14、Druid hyperUnique、Spark HLL++ と CMS/Bloom）は製品内専用形式で、互いに互換がない。
4. Rust では `datasketches`（Apache、0.7.1、依存なし、16 種、TCK で Java/C++/Go と相互検証）が唯一の DataSketches 互換実装。ただし 0.x で API・形式受理の破壊的変更が続く。他の HLL クレートは serde 任せで外部互換の記述なし。
5. 互換には入力のバイト化（ハッシュ入力）の取り決めも要る（DataSketches Rust README、Puffin 仕様）。精度既定値は製品ごとにばらばら（HLL lgK 8〜17）。

## 10. 未確認の項目

- DataSketches CPC の誤差表（ds-web docs/CPC/CpcPerformance.md）と Frequent Items/Count-Min/REQ の誤差表は読んでいない。
- datasketches-cpp の現行リリース番号（sparse clone のため version 情報を読んでいない。Python が 5.3.0 を参照していることのみ確認）。
- datasketches-rust の各スケッチについて、どれが TCK の言語間テストを実際に通っているかの一覧（README の一般記述のみ確認）。
- Spark が DataSketches 形式を他システム（Druid/Trino 等）と相互検証しているか。Spark 4.1.0/4.2.0 のリリース日（ソースの `since` と 4.3.0 公開ドキュメントのみ確認）。
- Druid の最新リリース番号（master の SHA で確認）。Druid KLL の SQL 関数の有無は sql-aggregations.md / sql-scalar.md に無いことのみ確認。
- Pinot `PERCENTILEEST` の q-digest 実装が airlift 形式と互換か（文書は airlift QuantileDigest へのリンクのみ）。Pinot HLL/HLL++ の clearspring 形式のバイト配置。
- Trino/Presto の `tdigest`/`qdigest` の直列化形式の詳細（qdigest は airlift stats/docs/qdigest.md があるが未読）。Trino の `approx_most_frequent` の状態型（中間状態を外に出せるか）。
- StarRocks `approx_top_k` のアルゴリズム名、`ds_hll` の log_k 上限（文書 21 とソース定数 20 の食い違い）、StarRocks PERCENTILE 型の t-digest 圧縮既定値。
- Doris が使う DataSketches C++ の版（thirdparty/vars.sh で見つからず）。Doris がスケッチ生成関数（accumulate 相当）を持つか（文書は union_agg のみ、ソースに downsample あり）。
- Rust クレート: sketches-ddsketch 0.4.2 の公開物に encoding.rs（Java 互換形式）が含まれるか（HEAD と公開日が同日であることのみ確認）、xorf の README（0.14 記述）と crates.io 最新 0.13.0 の差、hyperloglog-rs / cardinality-estimator / tdigest の serde 形式の具体的なバイト配置、streaming_algorithms の HEAD（2020）と crates.io 0.3.3（2025）の差の理由。
- Redis HLL 形式との互換をうたう Rust クレートは今回の対象クレートの中には見つからなかった（各 README/ソースに Redis 互換の記述なし）。
