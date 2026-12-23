# 確率的データ構造（スケッチ）の実装方式の比較検討

> Status: **検討資料 r1（設計の前段）** / 2026-12-20
> 対象: alopex-core / alopex-sql / alopex-dataframe / alopex-py / alopex-cluster（Alopex DB v0.9.0）
> 起点: [alopex#1042](https://github.com/alopex-db/alopex/issues/1042)（スケッチを値の型と集約状態として扱う）、調査 [docs#61](https://github.com/alopex-db/docs/pull/61)（`tech/probabilistic-sketch-research.md`）
> 関連: [共通Query IRとGraph trackの接続契約](query-graph-ir-contract.md)、[alopex#195](https://github.com/alopex-db/alopex/issues/195)（分散集約）、[alopex#164](https://github.com/alopex-db/alopex/issues/164)（新しい値型のゲート）、[ストレージ層の境界設計](storage-layer-boundaries-design.md)

## 0. この文書の位置づけ

依頼者の言葉（2026-12-20）:

> これを既存のAPIの拡張、SQL構文、AlopexDB内のパイプラインでどう実現するかの実装方式研究・検討比較を行ってください。特にアグリゲーションバケットの方式にどうなじませるか、が重要だと私は感じています。ここに馴染むなら素直に導入できるし、ここにフィットしない計算順序や状態を持つ必要があるなら無理やりではなく適する方式にする必要があると思っています。つまり今のパイプラインの流れにフィットしない場合は、無理に拡張するのではなく、専用のインデックスやストレージ、ファイルレイアウトを考える必要があると思っています。

この文書が答える問いは、手法ごとに「今の集約バケットの計算順序と状態の持ち方に合うか」である。合うものは既存の集約の流れ、SQL の関数、DataFrame の API を広げて入れる。合わないものは、集約の流れを曲げずに、専用のインデックス、ストレージ、ファイルレイアウトのどれが適するかを比べる。

進め方は次のとおり。

1. 現行コード（alopex@`dd48f16`、2026-12-20 の main）を読み、集約の流れが計算順序と状態について何を前提にしているかを書き出す（§2）。
2. 各手法の更新・マージ・状態の性質を、docs#61 の一次資料と原典のソースで確かめ、§2 の前提に当てはめて判定する（§3）。
3. 合うものは入れ方（関数の形、値の型、DataFrame、並列と分散）を、合わないものは専用の方式を、前例と並べて比べる（§4、§5）。前例のない案は落とす。前例が見つからないところはそう書く。
4. 手法ごとの推奨を書く（§6）。障害復旧や並行性に触れるものは、AlopexDB のやり方に従い、レビューの前に TLA+ のモデルで確かめる必要があることを書く（§7）。

この文書は検討資料であり、実装の設計ではない。ここで推奨した範囲の設計は、別の PR で、層の境界と責務を先に決め、TLA+ のモデルと一緒に出す。

## 1. 「集約バケット」とは何を指すか

この文書では、次の 2 つを合わせて集約バケットと呼ぶ。

- **グループキーごとのバケットと集約器。** `AggregateIterator` はグループキーのバイト列ごとに `AggregateGroup` を 1 つ持ち、その中に集約式ごとの `Accumulator` を置く（alopex@dd48f16:crates/alopex-sql/src/executor/query/aggregate.rs:2326-2332、L2473-2502）。`GROUP BY`、`TIME_BUCKET`、`GROUPING SETS` はどれもこのバケットに行を振り分ける。
- **部分集約 → 交換 → マージ → 確定の流れ。** 共通 Query IR の `Bucket` / `Metric` / `Pipeline` は「Partial → Exchange → Merge/Reduce → Finalize」で、Elasticsearch の集約もこの IR へ正規化する（query-graph-ir-contract.md:24、L43）。#195 は分散集約の手本として「Elasticsearch-style distributed bucket aggregation」（ローカルのバケット集約、協調ノードでのマージ、最終の縮約、候補の切り詰め、精度の範囲、資源の予算）を挙げ、「すべての集約が厳密に、同じ計画でマージできるとは仮定しない」と書いている（alopex#195 本文 "Required semantic model"）。

Elasticsearch は、この形の中でスケッチを使う前例そのものである。`cardinality` はシャードごとの HyperLogLog++ を協調ノードで `merge` し（elasticsearch@9e87047:server/src/main/java/org/elasticsearch/search/aggregations/metrics/InternalCardinality.java:82-108）、`percentiles` はシャードごとの t-digest を合わせる（同 AbstractInternalTDigestPercentiles.java:149-180）。`terms` バケットは、シャードごとに上位 `shard_size` 件だけを送り、その誤差の上限 `doc_count_error_upper_bound` を返せる（同 docs/reference/aggregations/search-aggregations-bucket-terms-aggregation.md:126、145、152）。

## 2. 現行の集約の流れが前提にしていること

alopex@dd48f16 のコードから読める前提を並べる。§3 の判定はこの表に当てはめる。

| # | 前提 | 出典 |
|---|---|---|
| P1 | 入力は 1 回だけ流れ、行ごとに集約器の `update` / `update_values` を呼ぶ。全体を見てから作る処理はない | aggregate.rs:150-169（`Accumulator` トレイト）、L2533-2570 |
| P2 | 部分状態は、集約ごとに個数と型の決まった `SqlValue` の並び（`state()`）。部分集約の出力列の型は `aggregate_state_types` が宣言する。`SqlValue::Blob` があるので、状態を 1 つのバイト列として運べる | aggregate.rs:170-173、L2965-3016、L3125-3145；crates/alopex-sql/src/storage/value.rs:197 |
| P3 | マージは `Final` が部分状態の列を受けて `merge` する。単一ノードの並列は入力を連続した区間に分けて `Partial` を走らせ、`Final` で合わせる。結果が `Single` と一致することを試験で求めている | aggregate.rs:2508-2531、L3224-3240；試験 L3976（parallel_aggregate_matches_single_with_group_by）、L4160、L4309（commutative_accumulators_are_merge_order_invariant） |
| P4 | 順序に依存する集約、全件をためる集約（DISTINCT、集約内 ORDER BY、PERCENTILE_CONT、MEDIAN、MODE など）は並列にせず `Single` に固定する | aggregate.rs:3148-3172 |
| P5 | 分散では、部分状態のマージが単一ノードの結果を変えないと証明された集約（今は COUNT、MIN、MAX だけ）を状態でマージし、それ以外は生の入力値を協調ノードへ送って順序どおりに再生する | aggregate.rs:2250-2309（`exact_partial_aggregate_is_proven`、`merge_exact_aggregate_states`）；crates/alopex-sql/src/distributed_read/assembler.rs:92-109、L136-142 |
| P6 | 分散の再送による二重適用は、範囲 ID の重複を拒否することで防ぐ。集約器の側は冪等である必要がない | assembler.rs:325-342（`DuplicateRange`） |
| P7 | 分散で使える集約は閉じた列挙 `RemoteAggregate` で、カタログに版（"v0.8"）がある。足すには列挙とカタログの版と公開の対応表を変える | crates/alopex-sql/src/distributed_read/catalog_v0_8.rs:17-18、L268-280、L384-393 |
| P8 | 集約器の状態は問い合わせ 1 回の中だけで生きる。問い合わせをまたいで持つ状態や、保存される集約状態はない。物化ビューは範囲外で、ビューは毎回計画する | aggregate.rs:2416-2696；docs/sql-schema-evolution.md:19、L31 |
| P9 | メモリはグループ数の上限（1,000,000）と、集約器 1 つあたり固定 32 バイトの見積もりで抑える。可変長の状態を持つ集約（GROUP_CONCAT、PERCENTILE_CONT など）だけ、入力値の大きさを列挙で個別に計上する | aggregate.rs:2311-2313、L2541-2560 |
| P10 | 予算付きのグループ集約は、入力をグループキー順に外部ソートし、1 グループずつ確定する。持つのは 1 グループ分の集約器だけ | crates/alopex-sql/src/executor/query/mod.rs:2535-2565 |
| P11 | DataFrame の集約は SQL とは別の実装（`AggState` の 5 種、マージなし）。alopex-dataframe は alopex-core にだけ依存し、alopex-sql には依存しない。ロードマップは分散集約の部分状態のマージ演算を alopex-core の持ち物とする | crates/alopex-dataframe/src/physical/operators.rs:725-731；crates/alopex-dataframe/Cargo.toml:16；docs roadmap/crate-version-feature-allocation.md:63 |
| P12 | SQL の関数呼び出しは、パーサーでは名前と引数を持つだけで、どの名前が集約かはプランナーの列挙が決める。型は AST の閉じた列挙 `DataType` で、型タグは追加のみ、旧リーダーは知らない新しい値を変換せずに拒否する | docs/ffi-ast-contract.md:245、L438-459；crates/alopex-sql/src/planner/type_checker.rs:3607-3658；value.rs:282-302；docs/sql-type-capabilities.json `migration_policy` |
| P13 | 列ストアはセグメントと行グループごとに統計（最小・最大・NULL 数）を、セグメントと同じトランザクションで書く。行グループの最小・最大は述語の刈り込みに使う。統計の項目は `#[serde(default)]` で足し、旧データは項目なしとして読む | crates/alopex-sql/src/executor/bulk/mod.rs:1536-1600；crates/alopex-sql/src/columnar/statistics.rs:8-15；crates/alopex-sql/src/executor/query/columnar_scan.rs:1344、L1429 |
| P14 | セグメント統計の `distinct_count` は `HashSet` で数えた厳密な値で、セグメントをまたいで足し合わせられない。SQL の実行側は使っていない | crates/alopex-core/src/columnar/statistics.rs:37-48、L177（alopex-sql で参照しているのは Parquet 入出力の統計だけ） |
| P15 | SSTable には Bloom filter があるが、これはキーの点検索用で、列の値には使っていない。LSM の手動 compaction は main ではまだ何もしない | crates/alopex-core/src/lsm/sstable.rs:16-24、L100-113；crates/alopex-core/src/lsm/mod.rs:1201-1206 |

ここから、集約バケットに「合う」条件を次の 5 つに分ける。

- **F1 行ごとの更新:** 1 行ずつ状態を更新でき、全体を見てから作る必要がない（P1）。
- **F2 状態の上限:** 1 グループの状態に上限があり、グループ数と掛けても予算で抑えられる（P9、P10）。
- **F3 順序に依らないマージ:** マージが結合的・可換で、合わせる順序や区切り方で壊れない（P3、P4）。
- **F4 マージ後の結果:** F4a はマージ結果が単一で作った結果と同じになるもの（今の「並列＝単一」と「分散の厳密マージ」にそのまま入る。P3、P5）。F4b は誤差の保証だけが保たれ、結果は同じにならないもの（近似という区分を足す必要がある）。
- **F5 寿命:** 状態が問い合わせ 1 回の中で済む（P8）。保存は「値」として行の中に置くのであって、集約器を保存するのではない。

F4b は集約の流れの形には合う。違うのは結果の同一性という契約だけで、その契約は記録がすでに予定している。共通 Query IR は部分状態に「floating-point許容誤差」と「exactness」の宣言を求め、EXPLAIN に exact/approx を出す（query-graph-ir-contract.md:43、L71、L73）。#195 は「すべてが厳密にマージできるとは仮定しない」と書き、#1042 の R3・R6 は「宣言した誤差の範囲」を要件にしている。したがって F4b のものは、流れを曲げずに「近似（誤差の範囲を宣言する）」の区分を 1 つ足して載せる、と判定する。

## 3. 手法ごとの当てはめ

性質の出典は、特に書かない限り docs#61 の `tech/probabilistic-sketch-research/01-techniques.md`（docs@648c5ea、§0 と §1 の表。各行に原論文がある）。DataSketches の挙動は datasketches-java@b902385 のソースで確かめた。

判定は「手法」ではなく「手法 × 使い方」で行う。同じ手法でも、集約の値として使うなら合い、保存しながら更新し続けるなら合わない、ということがあるからである。

### 3.1 集約の値として使う場合

| 手法 | F1 | F2 | F3 | F4 | 判定 | 理由と出典 |
|---|---|---|---|---|---|---|
| HLL / HLL++（推定にレジスタだけを使う推定量） | ○ | ○（2^p レジスタ） | ○ | a | **合う（単一と同じ）** | マージはレジスタの max で、和集合から作った状態と同じになる（01 §0「無損失マージ」、§1）。推定をレジスタだけから計算すれば（HLL++ の補正、Ertl の推定量。DuckDB は Ertl: docs#61 02 L174）、並列・分散でも単一と同じ値になる |
| DataSketches HLL（そのままの推定） | ○ | ○ | ○ | b | **合う（誤差の範囲）** | 1 本の入力で作ったスケッチは HIP 推定、和を取ったスケッチは「順序外」の印が付き composite 推定になる（datasketches-java@b902385:src/main/java/org/apache/datasketches/hll/AbstractHllArray.java:88-94、HllUnion.java:444、452）。レジスタは同じでも推定値が変わる。単一と同じにしたいなら、確定時に常に composite 推定を使う必要がある |
| CPC | ○ | ○ | ○ | ICON は a、HIP は b | 合う | ICON 推定はマージ後も連結した入力と同じ推定を返す。HIP はマージを生き残らない（01 L100） |
| Theta（DataSketches の QuickSelect） | ○ | ○（k 前後） | ○ | b | **合う（誤差の範囲）** | 和の結果の θ は、入力スケッチそれぞれの θ の最小と、k+1 番目の選択で決まる（datasketches-java@b902385:src/main/java/org/apache/datasketches/theta/ThetaUnionImpl.java:208-218、L293）。入力スケッチの θ は再構築の時点に依るので、入力の区切り方で結果が変わる（推論）。推定は不偏で RSE < 1/√(k−1)（01 L109） |
| KLL | ○ | ○ | ○ | b | **合う（誤差の範囲）** | 完全マージ可能（01 §1）。圧縮は乱数で半分を残す（datasketches-java@b902385:src/main/java/org/apache/datasketches/kll/KllDoublesHelper.java:86-88、L277-281）ので、マージ結果は単一と同じにならない |
| REQ | ○ | ○ | ○ | b | 合う（誤差の範囲） | 完全マージ可能（01 §1） |
| t-digest | ○ | ○（重心 ≤ δ） | × | b（保証なし） | **形は載るが要件を満たさない** | マージは順序に依存し、論文自身が形式的な保証はないとする（01 L36、L167-168）。#1042 R3 の「宣言した誤差の範囲」を宣言できない |
| GK | ○ | ○ | ×（一方向のみ） | — | **合わない** | 片方がマージ結果でないときしか保証が保たれない（01 §0、§1）。F3 を満たさない |
| q-digest | ○（整数域） | ○ | ○ | b | 合う（誤差の範囲） | マージ後も同じ相対誤差（01 §1）。整数域に限る |
| DDSketch | ○ | ○（上限 m で畳み込み） | ○ | a（候補） | 合う | 同じ α なら完全マージ可能（01 §1）。バケツの数を足すので畳み込まなければ単一と同じ（推論）。畳み込み設定のある場合に順序に依らないかは未確認 |
| Count-Min | ○ | ○（幅 × 深さ） | ○ | a | **合う（単一と同じ）** | 線形で、マージはカウンタの和（01 §1）。同じ幅・深さ・ハッシュなら単一と同じ（推論） |
| Space-Saving / Misra-Gries / Frequent Items（上位 K） | ○ | ○（m カウンタ） | ○ | b | 合う（誤差の範囲） | 完全マージ可能だが、マージ結果は単一と同じではない（01 §0、§1） |
| MinHash | ○ | ○（s 個） | ○ | a | 合う（単一と同じ） | 要素ごとの最小値の合成（01 §1、推論） |
| Bloom（集約の値として作る） | ○ | ○（N ビット） | ○ | a | 合う（単一と同じ） | 同じ大きさとハッシュなら OR（01 §1、推論） |
| XOR / binary fuse / Ribbon | × | ○ | × | — | **合わない** | 静的で、全キーがそろってから作る。マージできず作り直すだけ（01 §1） |
| リザーバ標本（集約として） | ○ | ○（n 件） | ○ | b | 合う（誤差の範囲） | 重み付きの和でマージする（01 §1）。乱数を使う |

### 3.2 集約の値以外として使う場合

| 使い方 | 判定 | 理由 |
|---|---|---|
| 取り込みのたびに、保存したスケッチを更新し続ける（Druid の rollup、ClickHouse AggregatingMergeTree） | **合わない** | F5 を満たさない。状態を問い合わせの外で持ち続け、保存・compaction の時点で合成する持ち主が要る（P8、P15）。§5.1 |
| 所属判定のフィルタで、走査を刈り込む（Bloom、XOR、Ribbon） | **合わない** | 出力が集約の値ではなく、読む場所を選ぶための情報である。集約ではなく、索引か列ストアの付属情報になる。§5.2 |
| オプティマイザが使う列の異なり数の統計 | **合わない** | 集約の結果ではなく、セグメントを書くときに作る統計である。§5.3 |
| 行を間引いて問い合わせる（表のサンプリング） | 範囲外 | 走査の演算子の話で、#1042 は範囲外としている |

### 3.3 当てはめのまとめ

- **合う（単一と同じ結果）**: HLL・HLL++（推定にレジスタだけを使う場合）、CPC（ICON）、Count-Min、MinHash、Bloom（値として）、DDSketch（畳み込みなしの場合）。今の並列・分散の厳密マージの契約にそのまま入る。
- **合う（誤差の範囲）**: KLL、REQ、q-digest、Theta、上位 K、リザーバ標本、DataSketches HLL をそのままの推定で使う場合。集約の流れはそのままで、「近似」の区分を 1 つ足す。
- **形は載るが採らない**: t-digest（順序に依存し、誤差を宣言できない）。
- **合わない**: GK（一方向マージ）、XOR・binary fuse・Ribbon（静的）、取り込み時の維持、刈り込み用のフィルタ、オプティマイザ統計。

## 4. 合うものの入れ方の比較

### 4.1 SQL の関数の形

| 案 | 内容 | 既存の流れへの変更 | 前例 |
|---|---|---|---|
| S-a 1 回で推定を返す関数 | `approx_count_distinct(x)`、`approx_quantile(x, q)`、`approx_top_k(x, k)` | 集約器を 1 つ足し、プランナーの集約名の列挙に加える（type_checker.rs:3607）。パーサーは名前を持つだけなので変えない（P12） | DuckDB（docs#61 02 L173）、Polars、DataFusion、Spark の `approx_count_distinct` |
| S-b 状態を作る・合わせる・推定する、の 3 段 | 例: `hll_sketch_agg(x[, lg_k])` が状態を返す集約、`hll_union_agg(s)` が状態を合わせる集約、`hll_sketch_estimate(s)` がスカラー関数 | 集約器 2 つとスカラー関数 1 つ。状態を受ける集約は、入力が「状態の値」であるだけで、P1〜P5 のまま | Spark `hll_sketch_agg/hll_union_agg/hll_sketch_estimate`（docs#61 03 L138-140）、BigQuery `HLL_COUNT.INIT/MERGE/EXTRACT`、Snowflake、Trino `approx_set/merge/cardinality`、datasketches-postgresql（docs#61 02 L91） |
| S-c すべての集約の状態を取り出す仕組み | ClickHouse の `-State`/`-Merge`、DuckDB の `EXPORT_STATE`/`combine_aggr` | 既存の 40 余りの集約（aggregate.rs:2118-2188）すべての `state()` が公開の形式になり、版の管理が全集約に及ぶ | ClickHouse（docs#61 02 L43）、DuckDB main（未リリース、docs#61 02 L176） |

推奨は S-a と S-b を両方入れること。S-a は DuckDB 互換（#1042 R1）に、S-b は状態の保存と後からのマージ（R2、R3）に要る。S-c は、スケッチのためだけに全集約の内部状態を公開契約にすることになり、互換目標の DuckDB でも未リリースなので、v0.9 では採らない。DuckDB がリリースした時点で見直す。

### 4.2 状態を置く値の型

| 案 | パーサー・AST | 型タグと #164 のゲート | 旧リーダー | 型の誤用 | 前例 |
|---|---|---|---|---|---|
| T-a 既存の BLOB に、版付きの形式（DataSketches）で入れる | 変更なし | 新しいタグなし。新しい型の族ではないので 9 面のゲートは発生しない | BLOB として読める（推定はできない） | 実行時に、形式の preamble（Family ID と SerVer）で検査してエラーにする（R5） | Spark `BINARY`、BigQuery `BYTES`、Pinot `BYTES`、Databricks（docs#61 03 L139、04）。DuckDB の datasketches 拡張の型も実体は BLOB（docs#61 02 L183）。Trino は永続化に `VARBINARY` へキャストする（docs#61 03 L178） |
| T-b 種類ごとの専用型（`HLL`、`KLL` など） | `DataType` に変種を足し、FFI AST 契約の版を上げる（P12） | タグを追加し、9 面すべてを決める（P12、docs#61 §7） | 新しいタグを拒否する（migration_policy） | 計画時に型で検査できる | Trino `HyperLogLog`、postgresql-hll `hll`、Redshift `HLLSKETCH`、datasketches-postgresql の 9 型 |
| T-c どの集約の状態でも入る汎用の状態型 | `DataType` に引数付きの変種を足す | タグを追加し、9 面すべて | 新しいタグを拒否する | 計画時に検査できる | ClickHouse `AggregateFunction(f, T…)`、DuckDB `AGGREGATE_STATE` |

推奨は v0.9 では T-a。理由は 3 つある。互換目標の DuckDB はリリース版に専用のスケッチ型を持たず、拡張も実体は BLOB である。T-a なら、パーサー・AST 契約・型タグ・9 面のゲートに触れずに R2（保存と単一ファイルからの読み戻し）と R7（Parquet・Arrow への書き出し）を満たせる。専用型は、後から同じバイト列の上に足せる（Trino の型 ⇔ VARBINARY のキャストと同じ形）。#1042 の未決事項 2 は専用型を推奨していたが、この比較で T-a を先に置く案に改める。専用型をいつ足すかは、T-a で型の誤用がどれだけ起きるかを見てから決めればよい。

### 4.3 DataFrame と Python

DataFrame の集約は SQL と別の実装で、alopex-dataframe は alopex-core にしか依存しない（P11）。そのため、スケッチの計算（ハッシュ、更新、マージ、推定、直列化）を alopex-sql の集約器の中に書くと、DataFrame 側に 2 つ目の実装ができてしまう。

推奨は、スケッチの計算を alopex-core に 1 つだけ置き、SQL の `Accumulator` と DataFrame の `AggState` はそれを呼ぶだけにすること。ロードマップも部分状態のマージ演算を alopex-core の持ち物としている（P11）。前例は DataFusion で、`approx_distinct` の実装 1 つを、SQL の既定の集約関数の一覧と DataFrame 用の式の関数の両方が使う（datafusion@f2f84e5:datafusion/functions-aggregate/src/lib.rs:93-95、L167；approx_distinct.rs:48）。Polars 互換の `approx_n_unique()`（R9）はこの上に載せる。Python では状態を `bytes` として返す。形式を DataSketches にすれば、他言語の DataSketches 実装でも読める（docs#61 03 L257）。

### 4.4 並列と分散への載せ方

| 区分 | 単一ノードの並列 | 分散 | 必要な変更 |
|---|---|---|---|
| 合う（単一と同じ） | そのまま並列にできる。今の「並列＝単一」の試験がそのまま使える（P3） | 厳密マージの集約に加える（P5） | `exact_partial_aggregate_is_proven` に、単一と同じになることを試験で示した関数だけを足す。`RemoteAggregate` とカタログの版（v0.8 → v0.9）と公開の対応表を更新する（P7） |
| 合う（誤差の範囲） | 「並列＝単一」の試験のままだと並列にできず `Single` に固定される（P4）。誤差の範囲を試す試験に替えて並列を許す | 今は生の入力値を協調ノードへ送る道しかない（P5）。それでは通信量が減らない。状態でマージし、結果は誤差の範囲で一致すればよい、という組み立ての区分を 1 つ足す。EXPLAIN に近似と出す | 組み立ての区分の追加。部分状態の形（`ExactAggregatePartial` の状態の並び）はそのまま使える（assembler.rs:126-133） |

前例: Elasticsearch はシャードごとの HLL++ と t-digest を協調ノードで合わせる（§1）。DataFusion は `approx_distinct` の部分集約で 16384 バイトのレジスタを Binary の状態として渡し、最終集約で合わせる（docs#61 02 L206-208）。

再送による二重適用（#1042 R6）は、範囲 ID の重複拒否がすでに持ち主である（P6）。KLL や Count-Min のマージは二重に適用すると結果が変わるが、二重適用そのものを集約器に届かせないので、集約器に冪等性を求める必要はない。判断の持ち主を組み立て側の 1 か所に置いたままにする。

### 4.5 メモリ、精度、ハッシュ

- **メモリ:** 今は集約器 1 つを固定 32 バイトと見積もり、可変長の状態は列挙した関数だけ計上する（P9）。HLL を lg_k=12 で 1,000,000 グループ持つと、レジスタだけで約 4 GiB になる（4 KiB × 10^6、推論）。スケッチの関数は `retained_bytes` で状態の大きさを返し、それを計上する列挙に加える必要がある。小さいグループは疎な表現（HLL++ の疎表現、DataSketches の coupon 表現）で持つ。Polars はグループごとの集約で m=256 に下げている（docs#61 02 L251）。
- **精度の既定値と精度違いのマージ:** #1042 の未決事項 3（低い方に揃え、結果の精度を状態に残す）のとおり。HLL のレジスタを低い精度へ畳み込む操作は決定的なので、「単一と同じ」の区分は崩れない（推論。DataSketches と BigQuery が低い方へ揃える: docs#61 01 L83、§9）。
- **ハッシュと入力のバイト化:** 形式が同じでも、何をどうバイト化してハッシュしたかが違えば同じ値が同じ要素にならない（docs#61 03 L247、L260）。SQL の型ごとの入力のバイト化を、状態の形式の一部として版付きで決める。Iceberg Puffin は Theta の blob 型で入力の符号化まで仕様に書いている（docs#61 03 L181）。

## 5. 合わないものの方式の比較

### 5.1 取り込み時にスケッチを保存して更新し続ける

| 案 | 内容 | 必要なもの | 前例 |
|---|---|---|---|
| R-a 利用者が要約表を作る | `INSERT INTO daily SELECT key, hll_sketch_agg(x) FROM events GROUP BY key` で状態を行として保存し、後で `hll_union_agg` で合わせる | §4 の関数と BLOB の値だけ。ストレージは変えない | BigQuery の日次 → 週次の再集計、Meta が Presto の HLL を `VARBINARY` で Hive に保存（docs#61 §1 要点 2、05） |
| R-b 集約表（compaction で同じキーの状態を合成） | 同じキーの行を、保存層のマージや compaction のときに 1 行の状態へまとめる | compaction で値を合成する持ち主。読み出し時も、まだまとまっていない行を合わせる必要がある（推論）。main の手動 compaction はまだ何もしない（P15）。#920 で保存層を組み直している最中 | ClickHouse AggregatingMergeTree（docs#61 02 L159）、Druid の取り込み時 rollup（docs#61 03 L105）、StarRocks/Doris の集約モデル |
| R-c 物化ビューの増分維持 | 基表の変更差分から、派生状態としてスケッチを更新する | 派生状態の持ち主。共通 Query IR は #507 を単一ノードの CommitDelta / DerivedState / StateFrontier の持ち主としている（query-graph-ir-contract.md:61） | ClickHouse の物化ビュー + AggregatingMergeTree、Druid |

推奨は、v0.9 では R-a だけにすること。R-a は集約の流れに合い、ストレージを変えない。R-b は、保存層に「値を合成する」2 つ目の派生状態の仕組みを作ることになり、#507 と持ち主が二重になる。採るなら R-c として #507 の中で設計する。R-b・R-c はどちらも障害時に何が残るか、compaction や commit と並行して何が見えるかに触れるので、設計の段階で TLA+ のモデルが要る（§7）。

### 5.2 所属判定のフィルタで走査を刈り込む

| 案 | 内容 | 前例 |
|---|---|---|
| I-a 行グループ統計に列の Bloom filter を足す | セグメントを書くトランザクションで、行グループごとに作る（P13）。等値の述語で行グループを読み飛ばす。`#[serde(default)]` で足すので、旧データは「フィルタなし＝刈り込まない」として読める | ClickHouse MergeTree の skip index `bloom_filter`（グラニュール単位、docs#61 02 L154） |
| I-b 静的フィルタ（XOR、Ribbon）を同じ場所に置く | セグメントは書いた後は変わらないので、静的フィルタを 1 回作ればよい。Bloom より小さい | RocksDB の SST ごとの Ribbon filter（docs#61 §6、05） |
| I-c 索引の種類として足す（`CREATE INDEX … USING bloom`） | `IndexMethod` は閉じた列挙（BTree、Hnsw、Fts）なので、種類を足す（crates/alopex-sql/src/ast/ddl.rs:299-305） | ClickHouse の skip index の DDL |

どの案も #1042 の範囲（値の型と集約の状態）の外にある。採るなら別の issue で、I-a か I-b として列ストアの付属情報に置くのがよい。セグメントと同じトランザクションで書けば、障害時の振る舞いはセグメントと同じで、新しいファイルも増えない（列ストアのオブジェクトは KV として SSTable に入り、終了後は `X.alopex` のセクションになる）。後から別に作って埋める処理を足す場合は、並行性に触れるのでモデルが要る。

### 5.3 オプティマイザの異なり数の統計

今のセグメント統計の `distinct_count` は厳密な値で、セグメントをまたいで足せない（P14）。セグメントごとに HLL を持てば、表全体の異なり数をマージで出せる。前例は DuckDB の列統計 `DistinctStatistics`（`HyperLogLogP<6>`、docs#61 02 L182）、Iceberg Puffin の Theta blob（docs#61 03 L165、L181）、CockroachDB の統計（docs#61 02 L239）。これも #1042 の範囲外で、オプティマイザの課題として別に扱う。

### 5.4 単一ファイルの約束と旧データ

推奨した範囲（§4、R-a、I-a）は、どれも新しいファイルを作らない。

- スケッチの状態は行の中の BLOB の値として KV に入り、SSTable を経て、プロセス終了後は `X.alopex` のセクションになる。単一ファイルへの収束の手順は変わらない。
- 問い合わせ中の一時ファイルは、既存の spill（外部ソート）がプロセスの生きている間だけ作るものに限られる（P10）。
- 旧データ: T-a はタグを増やさないので、旧データの読み方は変わらない。旧リーダーはスケッチの列を BLOB として読む。I-a は項目がない旧データを「フィルタなし」として読む。

## 6. 手法ごとの推奨

| 手法 | 判定 | 推奨 | 時期 |
|---|---|---|---|
| HLL | 合う（単一と同じ） | `approx_count_distinct` と `hll_sketch_agg` / `hll_union_agg` / `hll_sketch_estimate`。状態は DataSketches 形式を BLOB に入れる。確定時は常に同じ推定（composite か Ertl）を使い、並列・分散でも単一と同じ値にする | v0.9 |
| KLL | 合う（誤差の範囲） | `approx_quantile` を KLL で実装し、`kll_sketch_agg` / `kll_merge_agg` / `kll_get_quantile` を足す。近似の組み立ての区分を足す | v0.9 |
| CPC | 合う | HLL と用途が同じなので後回し | 後の版 |
| Theta | 合う（誤差の範囲） | 和は集約、積・差は状態を 2 つ受けるスカラー関数 | 後の版（#1042 未決事項 4） |
| REQ、q-digest | 合う（誤差の範囲） | 裾の精度や整数域の要望が出たとき | 後の版 |
| t-digest | 形は載るが採らない | DuckDB の `approx_quantile` は t-digest だが、名前と引数だけ合わせ、中身は KLL にする（結果は近似なのでどちらにしても一致しない） | 採らない |
| GK | 合わない | 採らない（KLL で置き換える） | 採らない |
| DDSketch | 合う | 値の相対誤差が要る用途（遅延の分布など）で | 後の版 |
| Count-Min | 合う（単一と同じ） | 点問い合わせのスカラー関数とともに | 後の版 |
| 上位 K | 合う（誤差の範囲） | DuckDB の `approx_top_k` の名前で | 後の版 |
| MinHash | 合う（単一と同じ） | 類似度のスカラー関数とともに | 後の版 |
| Bloom（値として） | 合う（単一と同じ） | 用途の多くは刈り込みなので §5.2 で扱う | 後の版 |
| XOR、binary fuse、Ribbon | 合わない | 列ストアの付属情報（§5.2 I-b） | [alopex#1043](https://github.com/alopex-db/alopex/issues/1043)（v0.9.0、#920 の L1・L5 と #219 の後） |
| リザーバ標本 | 合う（誤差の範囲） | DuckDB の `reservoir_quantile` の名前で | 後の版 |
| 取り込み時の維持 | 合わない | v0.9 は R-a（要約表）。必要になれば #507 の中で R-c | R-a は v0.9。R-c は [alopex#1044](https://github.com/alopex-db/alopex/issues/1044)（v0.9.0、#507 と #1042 の後） |
| オプティマイザ統計 | 合わない | セグメント統計に HLL（§5.3） | [alopex#1045](https://github.com/alopex-db/alopex/issues/1045)（v0.9.0。#502 の distinct 数をこの方式で持つ。実装は #1042 の後） |

## 7. 次の段階と検証

1. v0.9 の範囲（HLL と KLL、S-a と S-b、T-a）の設計を docs の PR として出す。層ごとの持ち物を先に決める: alopex-core はスケッチの計算と形式、alopex-sql は集約器・型検査・分散カタログ・組み立て、alopex-dataframe と alopex-py は呼び出しだけ。
2. **TLA+ が要るもの:** 分散の部分状態のマージと再送（#1042 R6）と、取り込み時の増分維持（[alopex#1044](https://github.com/alopex-db/alopex/issues/1044)）。どちらもモデルを作って TLC で確かめた（§7.1、§7.2）。関数を足すだけ（単一ノード）の部分は、並行性や障害復旧に触れないのでモデルの対象ではない（推論。並列の Partial はスレッドごとに別の状態を持ち、Final で合わせるだけ: aggregate.rs:3242-3427）。刈り込みのフィルタ（[alopex#1043](https://github.com/alopex-db/alopex/issues/1043)）と異なり数の統計（[alopex#1045](https://github.com/alopex-db/alopex/issues/1045)）は、セグメントと同じトランザクションで書くので、障害時の振る舞いはセグメントと同じで、モデルは作らない。後から作って埋める処理を足すときに作る。
3. **試験:** 「単一と同じ」の区分は、精度・基数・区切り方を変えて `Single` と `Partial/Final` が同じ値になることを示してから厳密マージに加える。「誤差の範囲」の区分は、宣言した誤差に収まることを試す。DataSketches の Java・C++ 実装との相互の読み書き（#1042 未決事項 5）。
4. **#164:** T-a なら新しい型の族はできない。専用型を足すときに 9 面すべてを決める。

### 7.1 分散の部分状態のマージと再送（FM-SQL-SKETCH-001）

規則（モデルの名前と同じ。根拠はどれも出荷済みの v0.8 の分散読み取り。行は alopex@dd48f16 のもので、2026-12-23 の main 2ee98397 でも同じ）:

| 規則 | 内容 | 要る区分 | 根拠 |
|---|---|---|---|
| R-COVER-COMPLETE | 表のどの行もどれかの範囲に入る（漏れがない） | 両方 | planner の `IncompleteOrOverlappingCoverage`（crates/alopex-cluster/src/distributed_read/planner.rs:251-271。漏れと重なりを同じループで拒否する） |
| R-COVER-DISJOINT | どの行も 2 つの範囲には入らない（重なりがない） | 誤差の範囲だけ | 同上 |
| R-FENCE | どの範囲のどの試行も 1 つの読み取りフェンスで読み、そのフェンスを反映したレプリカでだけ動く | 両方 | `range_target` が反映済みのレプリカだけを候補にする（planner.rs:328-362）。worker は開く前に要求をフェンスに照らし（transport.rs `validate_before_open` 89-107、`range_fence_digest` 120-143）、その読み取り点だけを開く（worker.rs `FencedRangeReadBackend::open_read_at` 26-37） |
| R-RANGE-ONCE | 協調ノードは範囲ごとに入力を 1 つだけ受け取り、2 つ目を拒否する | 誤差の範囲だけ | `push_range` の `DuplicateRange`（crates/alopex-sql/src/distributed_read/assembler.rs:325-342） |
| R-ALL-RANGES | 計画したすべての範囲の終端がそろうまで結果を作らない | 両方 | `validate_range_terminals` の `MissingRangeEnd`（assembler.rs:410-445） |
| R-FAIL-CLOSED | 失敗した範囲があれば読み取り全体を失敗にし、結果を残さない | 両方 | `validate_range_terminals` の `RangeFailed`、`prepare` が失敗時に部分結果を捨てる（assembler.rs:346-362） |

「誤差の範囲」の区分は、状態が各行を何回取り込んだかを行ごとに比べる（モデルの `BagExact`）。合計の行数だけを比べると、漏れた行と二重に入った行が打ち消し合って誤りが見えない（漏れと重なりを同時に入れた構成で反例になる）。

結果（alopex#1046、TLC v1.7.4、2026-12-23）: 規則をすべて有効にすると、両方の区分がフェンスでの表から作った状態と一致した（79,931 状態）。規則を外した 7 構成はすべて反例になった。範囲に漏れがあると「単一と同じ」の区分（HLL など）も値を落として壊れる。「単一と同じ」の区分は R-RANGE-ONCE と R-COVER-DISJOINT を外しても成り立ち（194,903 状態）、「誤差の範囲」の区分はどちらかを外すと壊れる。つまり KLL や Count-Min を正しく保つのは既存の範囲の重複拒否と重なりの検査で、集約器に冪等性は要らない（§4.4 の判断の裏付け）。範囲の漏れの検査は両方の区分に要る。

### 7.2 取り込み時の増分維持（FM-CORE-SKETCH-001）

規則（#1044 の設計を #507 の上で書くときに、同じ名前で使う）:

| 規則 | 内容 | 根拠 |
|---|---|---|
| R-FRONTIER | 要約と、どの commit まで反映したか（frontier）を、1 回の書き込みで永続化する | #481 の StateFrontier、#507 の DerivedState |
| R-DELTA-AFTER | frontier の次の差分だけを commit 順に当てる。frontier 以前の差分は当てない | #507 の replay |
| R-DELETE-REBUILD | 削除は差分として当てず、その削除を含むスナップショットで基表から作り直す | #507 の MIN/MAX の削除、HLL から値は取り除けない |
| R-REBUILD-SNAPSHOT | 作り直しは 1 つのスナップショットで基表を読み、そのスナップショットを frontier にする。作り直しの間に commit が入っても、終わったときの commit を frontier にしない | #507 のスナップショットでの再構築 |
| R-NO-SKIP | 次の差分がログから消えている要約は、その差分を飛ばして進めず、再起動でも読み込まない。作り直す | #481 の checkpoint + replay、基表からの再構築 |
| R-SERVE | 問い合わせは、frontier がそのスナップショットと同じときだけ要約を使い、それ以外は基表を読む | #1044 R3 |

永続化した frontier より後の差分をログに残すこと（ログの保持）は、安全の規則ではなく、作り直しを減らす最適化として分けた。安全は R-NO-SKIP が持つ。

結果（alopex#1046、TLC v1.7.4、2026-12-23）: 規則をすべて有効にすると、要約は frontier での基表のスケッチと、答えは問い合わせのスナップショットでの基表のスケッチと、削除、ログの切り詰め、commit と並行する作り直し、障害を通して一致した（ログを保持して障害 1 回で 952,815 状態、2 回で 1,574,126 状態、ログを保持しないで 1,682,706 状態）。規則を外した 8 構成はすべて反例になった。R-NO-SKIP の 2 つのガード（差分を当てるとき、再起動で読み込むとき）が実際に働く状態に届くことも確かめた。作り直しが永続化した frontier より後ろで終わると、ログを保持していても次の差分が消えていることがあるので、R-NO-SKIP はログの保持と関係なく要る。分散のマージと違い、ここでは「単一と同じ」の区分（HLL）も R-DELTA-AFTER が要る。作り直しで削除を取り込んだ後に、それより前の挿入を当て直すと、消えた値が戻るからである（反例: Insert, Delete, StartRebuild, Insert, FinishRebuild, Apply）。

モデルが扱わないこと: 1 つの commit は 1 行の 1 差分で、複数の差分を持つ commit、UPDATE（同じ commit 番号の削除と挿入）、削除した行の再挿入は扱わない。#1044 の設計でこれらを決めるときにモデルを広げる。

## 8. 確かめられなかったこと

- DataSketches HLL の coupon 表現（小さい基数）で、和を取った後の推定が composite 推定と一致するか。HLL 配列の場合は確かめた（§3.1）。実装の試験で確かめる。
- DDSketch の畳み込みありの設定で、マージが順序に依らないか。
- Rust の `datasketches` クレートが HLL の推定に HIP と composite をどう使い分けるか。ソースは読んでいない。
- ClickHouse AggregatingMergeTree で、まだまとまっていない行を問い合わせ時に合わせる必要があることの、公式文書の記述（R-b の「読み出し時も合わせる必要がある」は推論）。
- HLL を低い精度へ畳み込んだ結果が、その精度で直接作ったスケッチとビット単位で同じになることの、公式の記述。

## 出典（固定コミット）

| 略記 | リポジトリ@SHA |
|---|---|
| alopex | alopex-db/alopex@dd48f16d40a61cdd1d7e396b1be48dd648636e19（main、2026-12-20） |
| docs | alopex-db/docs@7619fb1618c57b2ca96f694907c0ce4139217d17（main）。docs#61 は @648c5ea59ae4a8b5321388b3a22da69263c8dd34 |
| datasketches-java | apache/datasketches-java@b902385c295359e0da609b556b0fab37646eda97 |
| elasticsearch | elastic/elasticsearch@9e870476616b39d61963f624ca77070ce1db1835 |
| datafusion | apache/datafusion@f2f84e546087243cfdf8517e75af6b9a299f0a10 |

DuckDB、ClickHouse、Spark、Trino、Druid、Pinot、Iceberg、BigQuery などは docs#61 の各ファイルの固定コミットと行番号を参照した。
