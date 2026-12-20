# 大規模データを扱う企業が統計・確率的手法でデータ／情報を圧縮した事例

取得日 2026-12-20。
出典の方針: その会社自身の技術ブログ、その会社の人が書いた論文（会場・DOI 付き）、公式の講演ページ、その会社の GitHub リポジトリだけ。第三者の解説記事は使っていない。
「DB の対応」欄は、同じ調査の 02（OSS DB）・03（OSS 製品とクレート）・04（商用 DB）がソースや公式文書で確かめた結果を参照し、その出典を引き継いでいる（記号は各ファイル冒頭の固定 SHA 表を参照）。
OSS 欄の日付は GitHub API（https://api.github.com/repos/OWNER/REPO、WebFetch で取得）の `pushed_at`（最後に push された日時。最後のコミット日と一致しない場合がある）と `archived`。リリース日は `/releases/latest` で取れたものだけ書いた。
確かめられなかったことは「未確認」と書いた。

新たに読んだソース（固定コミット）:

| 略称 | リポジトリ@SHA | コミット日 | 読んだパス |
|---|---|---|---|
| prom | prometheus/prometheus@032e10b20723050d460ef9c273c4321e5af207b5 | 2026-12-18 | tsdb/docs/format/chunks.md, tsdb/chunkenc/xor.go |
| rocks | facebook/rocksdb@886be2417a8c4e1382f543f1d61ddfd8aaa67b1d | 2026-12-18 | include/rocksdb/filter_policy.h, README.md |

ほかに読んだもの: apache/druid@514c2a4f157f（docs/development/extensions-contrib/）、apache/datasketches-website@fbf02501427a、ClickHouse/ClickHouse@32cb9dd4735567b20083576eecb129498e75910f。

---

## 0. 結論の先取り（一次資料から言えること）

- 事例は大きく 4 種類に分かれる。(1) **異なり数を HLL 系スケッチに圧縮**（Google PowerDrill/BigQuery、Meta Presto、Reddit、Metamarkets/Druid、Uber AresDB、Twitter Algebird）、(2) **分布（分位点）を固定バケットや相対誤差スケッチに圧縮**（Google Monarch、Netflix Atlas/Spectator、Datadog DDSketch）、(3) **行そのものを間引く（サンプリング）**（Meta Scuba/Kraken、Cloudflare ABR）、(4) **所属判定フィルタでメモリを削る**（Meta RocksDB Ribbon filter、YouTube Procella の Bloom filter）。
- 対照例として、**統計的でない（可逆の）圧縮**（Meta Gorilla: delta-of-delta と XOR、1.37 バイト/点）と、**近似を拒んで厳密を選んだ例**（Uber 2026: HLL の誤差 1–5% は財務報告に使う MAU には許容できないとして Roaring bitmap で厳密 COUNT DISTINCT）がある。
- 多くの事例で「スケッチを列に保存し、後でマージする」運用が書かれている（Meta: HLL を VARBINARY にキャストして Hive テーブルへ／LinkedIn: 1 行 1 次元値＋直列化 Theta スケッチ／Google: BigQuery と Beam の間で中間状態を行き来／Druid: 取り込み時 rollup）。

---

## 1. Reddit — 閲覧数（ユニーク閲覧者）の計数

| 項目 | 内容 | 出典 |
|---|---|---|
| 課題 | 閲覧数を大規模に数える仕組みの構築と、確率的計数アルゴリズムによるスケールの容易化 | InfoQ 講演ページ「Counting is Hard: Probabilistic Algorithms for View Counting at Reddit」Krishnan Chandra（Reddit データエンジニア）、QCon.ai、収録 2018-05-15、https://www.infoq.com/presentations/algorithms-counting-reddit |
| 手法 | 講演ページは「probabilistic counting algorithms」とだけ書く。HyperLogLog・Redis・Kafka・Nazar・Abacus・Cassandra の具体名は講演ページに無い | 同上 |
| 一次資料（ブログ） | Reddit 公式ブログ「View Counting at Reddit」（2017）は、このセッションのブラウザから **redditinc.com・reddit.com ともにアクセスがブロックされ読めなかった**。アーカイブや転載経由での迂回はしていない | https://www.redditinc.com/blog/view-counting-at-reddit/（取得不可） |
| 規模の数値 | 講演ページには数値なし。ブログ記載の数値は未確認 | — |
| DB の対応 | Redis の HLL は本体機能: `PFADD`・`PFCOUNT key [key…]`・`PFMERGE`。P=14、dense 12288 バイト、標準誤差 0.81%（02 §2.1: redis@41eb2cb372fb:src/hyperloglog.c:37-55,1642,1696-1711,1791、公式文書）。ただし **Reddit が Redis HLL を使ったこと自体は一次資料で未確認** | 02-oss-engines.md §2.1 |
| OSS | Reddit の計数系（Nazar、Abacus 等）の公開有無は未確認 | — |

---

## 2. Twitter（現 X）— Algebird / Summingbird

| 項目 | 内容 | 出典 |
|---|---|---|
| 課題 | バッチ（Hadoop）とオンライン（Storm）で同じ集計を二重に書かずに済ませ、秒単位で集計を届ける | Twitter 公式ブログ（Summingbird OSS 公開告知）2013-09-03、https://blog.twitter.com/2013/streaming-mapreduce-with-summingbird?hn=1 （本文「Today we are open sourcing Summingbird on GitHub under the ALv2」「we needed a general system to deliver data in seconds, not hours」） |
| 論文 | Boykin, Ritchie, O'Connell, Lin「Summingbird: a framework for integrating batch and online MapReduce computations」PVLDB 7(13):1441–1451, 2014-08, DOI 10.14778/2733004.2733016 | Crossref https://api.crossref.org/works/10.14778%2F2733004.2733016 |
| 手法 | 集計値は少なくとも半群（実際は大半が可換モノイド）であることを要求し、「Interesting monoids」として **HyperLogLog（基数推定）、Count-min sketch（頻度）、Bloom filter（所属判定）**を挙げる。例として「Approximate with CMS」、`SketchMap` を使うクエリ数集計 | VLDB 2014 講演スライド（共著者 J. Lin のサイト）https://cs.uwaterloo.ca/~jimmylin/publications/Boykin_etal_VLDB2014_slides.pdf |
| ライブラリ | Algebird の公式サイトは「approximate set size (in much less memory with HyperLogLog)」「approximate item counting (using CountMinSketch)」「Bloom filter」を挙げ、「Scalding の Matrix API 用に作られ、Twitter 内の他プロジェクトにも広く使われた」と書く。ナビゲーションの近似型一覧: Approximate, Bloom Filter, Count Min Sketch, Exponential Histogram, HyperLogLog, HyperLogLog Series, MinHasher, Q Tree, SpaceSaver（Top-K は別節） | https://twitter.github.io/algebird 、https://twitter.github.io/algebird/datatypes/approx/countminsketch.html（取得 2026-12-20） |
| 規模の数値 | スライドの運用状況: 「A few dozen jobs, account for ~half of online analytics」「First production usage early 2013」。Twitter の TSAR 記事（2014-06-27）は「many billions of events every day」「500 million Tweets are created each day」と書くが、TSAR 記事には HLL/CMS の記述はない（`Unique(UserId)` の計算方法は書かれていない） | 上記スライド; https://blog.x.com/engineering/en_us/a/2014/tsar-a-timeseries-aggregator |
| DB の対応 | HLL: 多数（Redis PFCOUNT、Presto/Trino `approx_set`、BigQuery `HLL_COUNT`、ClickHouse `uniqCombined` 等）。Count-Min: Redis 8 の `CMS.*`（02 §2.2）、TimescaleDB Toolkit（実験的、02 表）。Bloom: ClickHouse skip index `bloom_filter`（02 §3）、Redis 8 `BF.*`。**Algebird の直列化形式をそのまま読める DB は見つからなかった（未確認）** | 02-oss-engines.md 表・§2.2・§3 |
| OSS | twitter/algebird: Apache-2.0、Scala、**archived=false**、pushed_at 2025-11-21、最新リリース v0.13.10（2023-07-10）。twitter/summingbird: Apache-2.0、Scala、**archived=true**、pushed_at 2022-01-19 | GitHub API 取得 2026-12-20 |

Twitter の Manhattan については、確率的手法を使ったという一次資料を見つけられなかった（TSAR 記事は Manhattan をシンクとして挙げるだけ）。

---

## 3. Meta（Facebook / Instagram）

### 3.1 Presto の HyperLogLog（異なり数）

| 項目 | 内容 | 出典 |
|---|---|---|
| 課題 | 巨大データの COUNT DISTINCT は「would take days and terabytes of memory」 | Meta Engineering「HyperLogLog in Presto: A significantly faster way to handle cardinality estimation」Mehrdad Honarkhah, Arya Talebzadeh、2018-12-13、https://engineering.fb.com/2018/12/13/data-infrastructure/hyperloglog/ |
| 手法 | HLL。sparse（32bit エントリ）から始めメモリ上限で dense（基準値＋4bit 差分＋overflow、既定約 8KB）に切替。`approx_distinct` 標準誤差約 2.3%（256 未満は sparse で誤差 0）、`approx_set` は 4096 バケットで約 1.6% | 同上 |
| 保存と再集約 | 「In order to store the HLL sketch in Hive tables, we must CAST them to VARBINARY」。サーバ別→クラスタ別、日次→週次とスケッチを保存して `merge` し、生データを再走査しない例を示す | 同上 |
| 規模の数値 | 「in 12 hours with less than 1 MB of memory」、「speed improvements of anywhere from 7x to 1,000x」、「approximately 1 KB of memory regardless of the input data set's size」 | 同上 |
| DB の対応 | Presto: 型 `HyperLogLog`・`P4HyperLogLog`、`approx_set`・`merge`・`cardinality`・`empty_approx_set`、`varbinary` キャストで永続化（03 §5.2: presto@f8cd901cb987:presto-docs/.../hyperloglog.rst:55-92）。Trino も同系（03 §5.1）。**Velox**（Meta 発の実行エンジン）も同じ関数群を持ち「Serialization format is compatible (actually, identical) to Presto's」、既定最大標準誤差 0.01625 | 03-oss-platforms-and-rust-crates.md §5; https://facebookincubator.github.io/velox/functions/presto/hyperloglog.html（取得 2026-12-20） |
| OSS | prestodb/presto: Apache-2.0、Java、archived=false、pushed_at 2026-12-20。形式仕様は airlift/airlift（Apache-2.0、Java、archived=false、pushed_at 2026-12-19）の stats/docs/hll.md（03 §5.1）。Velox: facebookincubator/velox → API 上は velox-foundation/velox に移管、Apache-2.0、C++、archived=false、pushed_at 2026-12-09 | GitHub API |

関連研究（本番利用の記述なし）: Daniel Ting（Facebook）「Streamed Approximate Counting of Distinct Elements: Beating Optimal Batch Methods」KDD 2014、DOI 10.1145/2623330.2623669。「HyperLogLog requires 50 percent more space than Streaming HyperLogLog to achieve the same error」。評価は匿名化した Facebook のテストデータ（約 100 万ユーザ）。https://research.facebook.com/file/560099221696892/streamed-approximate-counting-of-distinct-elements.pdf

### 3.2 Scuba / Kraken のサンプリング（行の間引き）

| 項目 | 内容 | 出典 |
|---|---|---|
| 課題 | 秒間数百万行のログを全量メモリに置けない。古いデータほど価値が低い | Abraham ほか「Scuba: Diving into Data at Facebook」PVLDB 6(11):1057–1067, 2013-08, DOI 10.14778/2536222.2536231、https://www.vldb.org/pvldb/vol6/p1057-wiener.pdf |
| 手法 | 各行に任意の **sample rate** を持たせ（一様、または user id などのキーによる）、集計時に補正する: 「Scuba allows rows to specify an optional sample rate」「Scuba compensates for the sample rate when computing aggregates」。一定年齢を超えた行は一様に一部だけ残す（subsampling）。結果には生の件数と補正後の件数の両方を出す。タイムアウトしたリーフの結果は除外し、処理割合が 99.5% 以下なら GUI に警告 | 同上 §1, §2.1, §3.3, §3.5, §7（本文は VLDB の PDF で確認。詳細引用は同一論文の講義用コピー https://www.cs.uic.edu/~brents/cs494-cdcs/papers/scuba.pdf から読んだ） |
| 規模の数値 | 「ingests millions of rows (events) per second」「around 70 TB of compressed data for over 1000 tables in memory」「hundreds of servers each with 144 GB RAM」、既定保持 30 日 | 同上 |
| 後継 | Kraken（2022）: 「Scuba allows sampling with a ratio that can be configured differently for older data」。Kraken は取り込み時の任意のサンプリング方針を提供。データセットは 50 GB〜150,000 GB、最大約 1.27 兆レコード。スケッチ・HLL の記述はない | Harizopoulos ほか「Meta's Next-generation Realtime Monitoring and Analytics Platform」PVLDB 15(12):3522–3534, 2022、https://www.vldb.org/pvldb/vol15/p3522-mo.pdf |
| DB の対応 | 行ごとの sample rate 列を持ち **自動で補正する**機能を持つ一般 DB は見つからなかった（未確認）。近いもの: ClickHouse の `SAMPLE k` / `SAMPLE n` 句と仮想列 `_sample_factor`（ただし「Values of aggregate functions are not corrected automatically」、`SAMPLE n` では `sum(x * _sample_factor)` と手で補正）。DuckDB のリザーバサンプリング（02 表） | ClickHouse@32cb9dd4735567b20083576eecb129498e75910f:docs/reference/statements/select/sample.mdx:10,34-36,56,66-73; 02-oss-engines.md 表 |
| OSS | Scuba・Kraken は非公開（公開リポジトリは見つからず。未確認） | — |

### 3.3 Gorilla / Beringei（時系列の可逆圧縮。統計的手法ではない — 対照例）

| 項目 | 内容 | 出典 |
|---|---|---|
| 課題 | 監視用時系列（20 億系列超）をメモリに載せて高速に読む | Pelkonen ほか「Gorilla: a fast, scalable, in-memory time series database」PVLDB 8(12):1816–1827, 2015-08, DOI 10.14778/2824032.2824078、https://vldb.org/pvldb/vol8/p1816-teller.pdf |
| 手法 | タイムスタンプは delta-of-delta、値は前の値との XOR。論文は「keeping the full resolution representation of data」とし、近似・間引きはしない（落ちるのは障害時の書き込みだけ） | 同上 |
| 規模の数値 | 「an average of 1.37 bytes per point, a 12x reduction in size」（要旨は 10x）、「more than 2 billion unique time series」「about 12 million data points added per second」、1.3TB RAM / 20 台で開始、クエリ遅延 73x〜350x 改善 | 同上 |
| OSS 版 | Beringei（2017-02-03 告知）: Gorilla に基づく、「at least 90 percent」圧縮、「10 billion unique time series」「18 million queries per minute」 | Meta Engineering「Beringei: A high-performance time series storage engine」Justin Teller、https://engineering.fb.com/2017/02/03/core-data/beringei-a-high-performance-time-series-storage-engine/ |
| DB の対応 | Prometheus TSDB の `XOR` チャンク（ts は delta-of-delta、値は XOR の可変ビット長）。コードは dgryski/go-tsz 由来で、コメントに「Gorilla has a max resolution of seconds, Prometheus milliseconds」 | prom@032e10b20723:tsdb/docs/format/chunks.md:39,43-64; tsdb/chunkenc/xor.go:15,189 |
| OSS | facebookarchive/beringei: C++、**archived=true**、pushed_at 2018-07-11。README「THIS REPO HAS BEEN ARCHIVED AND IS NO LONGER BEING ACTIVELY MAINTAINED」「Beringei is BSD-licensed. We also provide an additional patent grant.」（API の spdx は NOASSERTION） | GitHub API; https://raw.githubusercontent.com/facebookarchive/beringei/master/README.md |

### 3.4 RocksDB の Ribbon filter（所属判定フィルタのメモリ削減）

| 項目 | 内容 | 出典 |
|---|---|---|
| 課題 | Bloom filter は情報理論の下限より約 50% 多く場所を使う | Meta Engineering「Ribbon filter: Practically smaller than Bloom and Xor」Peter Dillinger、2021-07-09、https://engineering.fb.com/2021/07/09/data-infrastructure/ribbon-filter/ （論文 arXiv:2103.02515） |
| 手法 | GF(2) 上の連立方程式を解いて作る静的フィルタ（Ribbon） | 同上 |
| 規模の数値 | 「save roughly 1/3 of memory compared with Bloom filters」、Facebook の規模で「save several percent of RAM resources」と見込む。RocksDB ブログ: 6.15 から対応、約 30% 削減で構築 CPU 3–4 倍、1 億キーでも 27% 削減 | 同上; RocksDB blog「Ribbon Filter」2021-12-29、https://rocksdb.org/blog/2021/12/29/ribbon-filter.html |
| DB の対応 | **RocksDB 本体**: `NewRibbonFilterPolicy(bloom_equivalent_bits_per_key, bloom_before_level)`。ヘッダのコメント「saves about 30% space compared to Bloom filters ... roughly 3-4x CPU time」「10 ... same 0.95% FP rate as Bloom filter but only using about 7 bits per key」。浅い LSM レベルは Bloom、深いレベルは Ribbon を選べる。6.15.0 未満は「no filter」として読む | rocks@886be2417a8c:include/rocksdb/filter_policy.h:180-214,221 |
| OSS | facebook/rocksdb: C++、archived=false、pushed_at 2026-10-15（API の保存コピー）。README「dual-licensed under both the GPLv2 ... and Apache 2.0 License」（API の spdx 表示は GPL-2.0 のみ） | GitHub API; rocks@886be2417a8c:README.md:25-27 |

### 3.5 Instagram

Instagram 自身の技術ブログで、HLL・Bloom filter・サンプリングによる圧縮を書いた記事は見つけられなかった（検索 2 回）。**未確認**。

---

## 4. Google

### 4.1 HyperLogLog++（PowerDrill）→ BigQuery / ZetaSketch

| 項目 | 内容 | 出典 |
|---|---|---|
| 課題 | 列指向ストア PowerDrill で毎日大量の COUNT DISTINCT を計算 | Heule, Nunkesser, Hall「HyperLogLog in Practice: Algorithmic Engineering of a State of The Art Cardinality Estimation Algorithm」EDBT 2013, pp.683–692, DOI 10.1145/2452376.2452456（Crossref）、PDF https://static.googleusercontent.com/media/research.google.com/en//pubs/archive/40671.pdf |
| 手法 | HLL に 64bit ハッシュ、小さい基数のバイアス補正、高精度 sparse 表現（p'=25、平均 8.12 bit/要素）を加えた HLL++。dense は 6m bit | 同上 |
| 規模の数値 | 「On an average day, PowerDrill performs about 5 million such count distinct computations」「As many as 99% of these computations yield a result of 100 or less」「about 100 computations a day yield a result greater than 1 billion」。sparse で基数約 12000 までの平均誤差を 1/4 に | 同上 |
| 製品化・OSS 化 | Google Cloud Blog「Using HLL++ to speed up count-distinct in massive datasets」Reza Rokni, Andrea Francke、2019-12-13: BigQuery に 2017 年追加、ZetaSketch として OSS 化、Apache Beam 2.16 から利用可。「This use case mirrors usage of HLL++ within Google with Flume and BigQuery」「BigQuery's sketches are fully compatible with Beam's」。ただし Beam の `ApproximateDistinct` は別実装で BigQuery 非互換、互換が要るなら `HllCount` | https://cloud.google.com/blog/products/data-analytics/using-hll-speed-count-distinct-massive-datasets |
| DB の対応 | BigQuery `HLL_COUNT.INIT / MERGE / MERGE_PARTIAL / EXTRACT`（状態は BYTES、ZetaSketch の protobuf `AggregatorStateProto`、precision 10–24 既定 15）（04 §1）。Spotify Scio も ZetaSketch を取り込み「ZetaSketch is compatible with BigQuery's HLL sketches」 | 04-commercial.md §1; https://spotify.github.io/scio/extras/HyperLogLog.html |
| OSS | google/zetasketch: Apache-2.0、Java、archived=false、pushed_at 2026-04-20（作成 2019-05-23）。spotify/scio: Apache-2.0、Scala、archived=false、pushed_at 2026-12-09 | GitHub API |

Google Analytics の HLL++ 解説（developers.google.com/analytics/blog/2022/hll）は robots 拒否で取得できず、**未確認**。

### 4.2 Procella（YouTube）— 近似集約と Bloom filter

| 項目 | 内容 | 出典 |
|---|---|---|
| 課題 | YouTube の分析・配信を 1 つのエンジンで | Chattopadhyay ほか「Procella: Unifying serving and analytical data at YouTube」PVLDB 12(12):2022–2034, 2019, https://vldb.org/pvldb/vol12/p2022-chattopadhyay.pdf |
| 手法 | 「approximate aggregations such as TOP, UNIQUE, COUNT DISTINCT」、「HyperLogLog [29] for uniques」。Bloom filter を zone map 等と並べて使い、プルーニング結合では「bloom filter of size O(10MB) with a false positive rate of about 10%」。適応的な実行計画の統計は実データの標本から集める | 同上 §1, §2.2.2, §2.3, §3.4, §3.6.2, §5.2.4 |
| 規模の数値 | 「hundreds of billions of queries per day」、YTA は「more than a billion queries per day over tens of petabytes of data」、表 4: 1 日 80 京行超を走査 | 同上 |
| DB の対応・OSS | Procella 自体は非公開。手法は BigQuery `HLL_COUNT` 等と同系（未確認: Procella の HLL 実装が ZetaSketch と同じかは論文に記載なし） | — |

### 4.3 Monarch — 分布値（ヒストグラム）

| 項目 | 内容 | 出典 |
|---|---|---|
| 課題 | 99・99.9 パーセンタイルを全サンプルなしで効率よく得る | Adams ほか「Monarch: Google's Planet-Scale In-Memory Time Series Database」PVLDB 13, pp.3181–3194, 2020、https://storage.googleapis.com/gweb-research2023-media/pubtools/6348.pdf |
| 手法 | 値の型として **distribution**（double 値をバケットに分けたヒストグラム。バケット境界は精度と保存コストのトレードオフで設定可能、各バケットに exemplar）。group-by では「aggregating the distribution values, point by point」、境界の違う点をまたぐと補間 | 同上 §3.2, §5.1 |
| 規模の数値 | 「nearly 950 billion time series, consuming around 750TB memory」「around 2.2 terabytes of data per second」「over six million QPS」（2019-07） | 同上 §7 |
| DB の対応・OSS | Monarch は非公開。Google Cloud Monitoring の distribution 型として外部提供（公式文書の検索結果はあるが本文は未読。未確認） | — |

---

## 5. Yahoo（Verizon Media）— Apache DataSketches の起源

| 項目 | 内容 | 出典 |
|---|---|---|
| 課題・経緯 | 「Lee Rhodes ... created the DataSketches project in 2012 to address analysis problems in Yahoo's large data processing pipelines. DataSketches was Open Sourced in 2015」。「at Yahoo, where it was conceived and created, the library is widely used internally to reduce processing time from days to seconds」 | datasketches-website@fbf02501427a:docs/Community/KDD_Tutorial_Summary.md:126; docs/Community/Research.md:50 |
| 手法 | HLL、CPC、Theta/Tuple、KLL、REQ、Frequent Items、t-digest など（03 §1） | 03-oss-platforms-and-rust-crates.md §1 |
| 互換 | 直列化版（SerVer）で後方互換を保ち、「our newest Software Versions can still read ... serialized sketches that go back to when our project was started at Yahoo (2012)」 | datasketches-website@fbf02501427a:docs/Architecture/LargeScale.md:40 |
| 規模の数値 | トップページ「reduce data processing times from days or hours to minutes or seconds」。具体的な件数・容量は書かれていない（TheChallenge.md:119 は「difficult to quote exact numbers」） | datasketches-website@fbf02501427a:index.md:49; docs/Background/TheChallenge.md:119 |
| DB の対応 | Druid `DS_HLL`/`DS_THETA`/`DS_QUANTILES_SKETCH`（03 §2）、Pinot `distinctCountThetaSketch` 等（03 §3）、PostgreSQL 拡張 `hll_sketch` 型など（02 §1.2）、ClickHouse `uniqTheta`（02 §3）、Trino `theta_sketch_union`（読み取りのみ、03 §5.1）、Presto `sketch_theta`/`sketch_kll`（03 §5.2）、Spark・Databricks の `hll_sketch_agg`（03 §4、04 §3）、BigQuery の DataSketches UDF（04 §1） | 02・03・04 参照 |
| OSS | apache/datasketches-java: Apache-2.0、Java、archived=false、pushed_at 2026-12-19（作成 2015-06-30）。C++/Python/Go/Rust 版あり（03 §0） | GitHub API; 03-oss-platforms-and-rust-crates.md §0 |

---

## 6. LinkedIn — Pinot と Theta スケッチ（広告オーディエンスの集合積）

| 項目 | 内容 | 出典 |
|---|---|---|
| 課題 | 広告のターゲティング条件（所在地・勤務先・スキル等）の **積集合のユニーク会員数**を見積もる。従来の行展開はデータが超線形に増え日次の全量更新が遅い | LinkedIn Engineering「Solving for the cardinality of set intersection at scale with Pinot and Theta Sketches」Vincent Wang, Siddharth Teotia, Manoj Thakur, Mayank Shrivastava、2021（URL の年。本文に日付記載なし）、https://engineering.linkedin.com/blog/2021/pinot-and-theta-sketches |
| 手法 | 1 行 = 1 次元値＋直列化 Theta スケッチ。サーバが述語ごとに union、ブローカーが集合式を評価。大きさの違う集合の積の誤差を抑えるため大きな集合を分割。HLL は包除原理での積の誤差が大きすぎて不採用 | 同上 |
| 規模の数値 | データ量「from close to 1 TB down to 120 GB」（約 88% 減）、P95 遅延「800ms at a read QPS of 20」、P95 誤差 32% → 20% 未満、鮮度 SLA 40–50% 改善、データ増加が超線形→準線形 | 同上 |
| DB の対応 | Pinot 本体: `distinctCountThetaSketch(col, 'nominalEntries=…', pred1, pred2, 'SET_INTERSECT($1,$2)')`、BYTES 列にスケッチ保存、`thetaSketchUnion/Intersect/Diff`、star-tree に中間状態（03 §3） | 03-oss-platforms-and-rust-crates.md §3 |
| OSS | apache/pinot（LinkedIn 発）: Apache-2.0、Java。03 の clone pinot@cfc3152ce4eb（コミット 2026-12-18）。GitHub API はこの回取得失敗のため archived は API で未確認（2026-12-18 にコミットがあるので活動中） | 03-oss-platforms-and-rust-crates.md §0 |

---

## 7. Netflix — Atlas / Spectator（分布を固定バケットで）

| 項目 | 内容 | 出典 |
|---|---|---|
| 課題 | 2011 年時点で約 200 万系列を追い切れず、次元付き時系列を準リアルタイムに扱う Atlas を作った | Atlas 公式文書 Overview（取得 2026-12-20）https://netflix.github.io/atlas-docs/overview |
| 手法 | **PercentileTimer**: 「A Timer that buckets the counts, to allow for estimating percentiles」。バケット境界は 4 の冪を 3 分割した固定列で、各バケットは Counter。パーセンタイルはサーバ側で推定し、次元での自由な絞り込みを保つ。保存量は通常 Timer の最大 300 倍、範囲指定（既定 10ms〜1 分）で 276 倍→58 倍 | https://netflix.github.io/atlas-docs/spectator/patterns/percentile-timer（取得 2026-12-20） |
| データ保持 | 6 時間未満は全保持、4 日・16 日でノード次元を落とす段階的ロールアップ。全解像度は S3 | Overview 同上 |
| 規模の数値 | 「around 2M distinct time series」（2011）。現在の総数は文書になし | 同上 |
| DB の対応 | **Apache Druid の contrib 拡張 `spectatorHistogram`**: 「276 fixed buckets」、観測誤差 0.1%〜3%、正の long のみ。DataSketches の `quantilesDoublesSketch` より 1 行あたりの追加保存量が小さい（例: 6 バイト対 48 バイト）。Atlas-Druid 経由で Atlas のクエリを Druid で使える | druid@514c2a4f157f:docs/development/extensions-contrib/spectator-histogram.md:26-39,54-81 |
| OSS | Netflix/atlas: Apache-2.0、Scala、archived=false、pushed_at 2026-12-17。Netflix/spectator: Apache-2.0、Java、archived=false、pushed_at 2026-12-15 | GitHub API |

Netflix のデータ基盤で HLL・スケッチを使ったという Netflix 自身の記事は見つけられなかった（Distributed Counter の記事は一次 URL を検索で得られず未読）。**未確認**。

---

## 8. Uber

### 8.1 AresDB の HyperLogLog

| 項目 | 内容 | 出典 |
|---|---|---|
| 課題 | 社内ダッシュボード（Summary Dashboard）のリアルタイム指標を GPU で秒未満〜数秒で計算 | Uber Engineering「Introducing AresDB: Uber's GPU-Powered Open Source, Real-time Analytics Engine」Jian Shen, Ze Wang, David Wang、2019-01-29、https://www.uber.com/blog/aresdb |
| 手法 | 「AresDB implements Hyperloglog algorithm」。例: 指標「active drivers」= `countDistinctHLL(driver_id)` | 同上 |
| 規模の数値 | 「millions to billions of records」、遅延「sub-seconds to seconds」、例のスキーマは保持 30 日 | 同上 |
| DB の対応 | AresDB 自体の集約（`countDistinctHLL`）。データ型表に HLL 専用型はない（記事による） | 同上 |
| OSS | uber/aresdb: Apache-2.0、Go、archived=false、pushed_at 2024-07-13。README に保守状況の記述なし | GitHub API; README |

### 8.2 対照例: 近似を拒んだ厳密 COUNT DISTINCT（2026）

| 項目 | 内容 | 出典 |
|---|---|---|
| 課題 | MAU など事前集約できない指標を、四半期で「3.6 billion UUID-valued identifiers」まで厳密に数える | Uber Engineering「Scaling Exact COUNT(DISTINCT) for High-Cardinality Non-Rollup Metrics in Distributed Data Pipelines」Prakhar Agarwal ほか、2026-07-30、https://www.uber.com/blog/scaling-exact-count |
| 判断 | 「HyperLogLog bypasses these constraints but introduces a 1-5% error, unacceptable for metrics like MAU that underpin financial reporting」 | 同上 |
| 手法 | xxHash64 の上位 16bit で 65,536 チャンクに分け、各チャンクを Roaring64Bitmap として独立に直列化（Hive UDAF、Hive/Spark） | 同上 |
| 規模の数値 | 安全上限 約 1.79 億 → 約 11.7 兆（65,000 倍）、2 年分バックフィル 8.58 日 → 2.96 日、75 指標ファミリーで運用 | 同上 |
| OSS | 記事で公開リポジトリの記述は確認していない（**未確認**） | — |

Uber M3 の確率的手法（t-digest 等）は一次資料を探しきれず **未確認**。

---

## 9. Metamarkets（Druid の生みの親）— HLL を Druid の列に

| 項目 | 内容 | 出典 |
|---|---|---|
| 課題 | 数十億行規模で DAU などの異なり数を時間バケット・フィルタごとにその場で推定 | Fangjin Yang「Fast, Cheap, and 98% Right: Cardinality Estimation for Big Data」2012-05-04（Druid 公式サイト原稿、Apache の git） https://apache.googlesource.com/druid-website/+/6c4dd56add598158475c81dcbf2202ec5a51a6c6/blog/2012/05/04/fast-cheap-and-98-right-cardinality-estimation-for-big-data.html |
| 手法 | HLL（Murmur 128）。dense は 1 バケット 1 バイト、sparse は (index, value) 対 | 同上 |
| 規模の数値 | 「well beyond 10^9」を「only using 1.5kb of memory」で、標準誤差「2%」 | 同上 |
| 改良 | Nelson Ray, Fangjin Yang「How We Scaled HyperLogLog: Three Real-World Optimizations」2014-02-18: 2048 レジスタを 4bit＋8bit オフセットで 1,025 バイト（8bit なら 2,048）、floating max で「millions of HLL objects」を union | https://apache.googlesource.com/druid-website-src/+/refs/heads/st/_posts/2014-02-18-hyperloglog-optimizations-for-real-world-systems.md |
| DB の対応 | Druid 組み込みの `hyperUnique`/`cardinality`（2^11 バケット・4bit の独自 HLL。DataSketches HLL とは非互換）（03 §2: druid@514c2a4f157f:processing/.../hll/HyperLogLogCollector.java:56-70; docs/querying/aggregations.md:454） | 03-oss-platforms-and-rust-crates.md §2 |
| OSS | apache/druid（Apache-2.0、Java）。03 の clone druid@514c2a4f157f（コミット 2026-12-19） | 03-oss-platforms-and-rust-crates.md §0 |

---

## 10. Cloudflare — ABR（多解像度サンプリング）

| 項目 | 内容 | 出典 |
|---|---|---|
| 課題 | 顧客間・攻撃時でトラフィックが「cross nine orders of magnitude」違い、同じダッシュボードが数百行で済む顧客と数十億行を走査する顧客がいる | Jamie Herre「Explaining Cloudflare's ABR Analytics」2020-09-29、https://blog.cloudflare.com/explaining-cloudflares-abr-analytics/ |
| 手法 | ABR（Adaptive Bit Rate）: 同じデータを 100%〜0.0001% の「seven orders of magnitude」の解像度で別々の ClickHouse テーブルに書き、問い合わせごとに解像度を選ぶ。追加ディスクは「an additional 12%」。異なり数は値そのもので標本化（IP アドレスの無作為標本）、topK は該当標本で計算 | 同上 |
| 推定と誤差 | 2025 年の記事: 各イベントに `_sample_interval`（包含確率の逆数）を持たせ、再標本化で掛け算。Horvitz–Thompson 推定量で SUM/COUNT/AVG とその分散、正規近似で信頼区間（AVG は Bonferroni）。ClickHouse に逆誤差関数が無いため z 値を事前計算 | Constantin Pan, Jim Hawkridge「Over 700 million events/second: How we make sense of too much data」2025-01-27、https://blog.cloudflare.com/how-we-make-sense-of-too-much-data |
| 規模の数値 | 「706M events per second」（2024-12）、圧縮後ピーク「107 GiB/s」。2018 年: 「On average we process 6M HTTP requests per second, with peaks of upto 8M」、ClickHouse「36 nodes with x3 replication factor」、「11M rows per second」 | 同上; Alex Bocharov「HTTP Analytics for 6M requests per second using ClickHouse」2018-03-06、https://blog.cloudflare.com/http-analytics-for-6m-requests-per-second-using-clickhouse/ |
| ユニーク数（2018） | 「For storing uniques (uniques visitors based on IP), we need to use AggregateFunction data type」、ReplicatedAggregatingMergeTree で状態をマージ、`uniqHLL12` の修正にも言及 | 同上（2018） |
| DB の対応 | ClickHouse: `AggregateFunction` 型＋`-State`/`-Merge`、AggregatingMergeTree、`uniqHLL12`/`uniqCombined`（02 §3）。`SAMPLE` 句・`_sample_factor`（自動補正はしない、§3.2 参照）。**行ごとの `_sample_interval` を持ち Horvitz–Thompson で補正する仕組みは Cloudflare 側の作り込み**（記事の SQL は `sum()` と `sqrt()` で手書き） | 02-oss-engines.md §3; ClickHouse sample.mdx |
| OSS | ABR の実装の公開は見つからず（未確認）。ClickHouse 本体は OSS（02 の SHA 参照、ライセンスは本調査では未確認） | — |

---

## 11. Datadog — DDSketch（相対誤差保証の分位点スケッチ）

| 項目 | 内容 | 出典 |
|---|---|---|
| 課題 | レイテンシのような裾の重い分布で高いパーセンタイルを正確に。以前の GK スケッチ（順位誤差）では不十分 | Charles Masson, Cecilia Watt「Computing accurate percentiles with DDSketch」2019-09-23、https://datadoghq.com/blog/engineering/computing-accurate-percentiles-with-ddsketch |
| 論文 | Masson, Rim, Lee（全員 Datadog）「DDSketch: A Fast and Fully-Mergeable Quantile Sketch with Relative-Error Guarantees」PVLDB 12(12):2195–2205, 2019, DOI 10.14778/3352063.3352135、https://www.vldb.org/pvldb/vol12/p2195-masson.pdf |
| 手法 | γ=(1+α)/(1−α) の対数バケット。|x̃q − xq| ≤ α·xq を保証、完全マージ可能（「several combined sketches must be as accurate as a single sketch of the same data」） | 同上 |
| 規模の数値 | 「is currently being used by Datadog at a wide-scale」「some of our customers have endpoints that handle over 10M points per second」 | 同上 |
| DB の対応 | ClickHouse `quantileDD(relative_accuracy, level)`（24.1〜、02 §3）。Druid contrib `ddSketch`（sketches-java を使用、`relativeError` 既定 0.01、ビン数既定 1000、`relativeError` が同じものだけマージ可）（druid@514c2a4f157f:docs/development/extensions-contrib/ddsketch-quantiles.md:26,36,55） | 02-oss-engines.md §3; Druid docs |
| OSS | DataDog/sketches-go: Apache-2.0、Go、pushed_at 2026-11-23。DataDog/sketches-java: Apache-2.0、Java、pushed_at 2026-12-08。DataDog/sketches-py: ライセンス表示 NOASSERTION（Other）、Python、pushed_at 2026-03-16。いずれも archived=false | GitHub API |

---

## 12. Amazon — Redshift の HLLSKETCH

| 項目 | 内容 | 出典 |
|---|---|---|
| 内容 | 「Amazon Redshift announces support for HyperLogLog Sketches」2020-10-02: 「first class datatype HLLSKETCH」、作成・保存・マージの SQL 関数、平均相対誤差 0.01–0.6%、release 1.0.19097 以降 | https://aws.amazon.com/about-aws/whats-new/2020/10/amazon-redshift-announces-support-hyperloglog-sketches |
| DB の対応 | `HLLSKETCH` 型、`HLL_CREATE_SKETCH`・`HLL_COMBINE`・`HLL_COMBINE_SKETCHES`・`HLL_CARDINALITY`、疎は JSON・密は Base64 で入出力、既定 logm 15（04 §4） | 04-commercial.md §4 |
| 注 | これは製品告知で、Amazon 社内の大規模データでの利用事例（規模の数値）は書かれていない | — |
| OSS | なし（商用） | — |

## 13. Microsoft — Kusto（Azure Data Explorer）

社内事例の一次資料は探していない（未確認）。製品としての対応は 04 §6.2: `hll()`・`hll_merge()`・`dcount_hll()`・`tdigest()`・`tdigest_merge()`、accuracy 0–4（既定 1、誤差 0.8%）、「the precise binary representation of these results might change over time」。

## 14. 見つからなかった・対象外

- Airbnb、Pinterest、Discord、Slack: 各社の技術ブログで HLL・スケッチ・サンプリングによる圧縮を書いた一次資料は、今回の検索（各 1 回）では見つからなかった。**未確認**（無いとは言えない）。
- Elastic、Snowflake: 製品ベンダーとしての機能は 02 §7・04 §2 にある。自社の大規模データでの事例は探していない。
- Spotify: 事例記事は見つからず。OSS の Scio が ZetaSketch HLL++（BigQuery 互換）と stream-lib HLL++ を提供（§4.1）。

---

## 15. まとめ表

| 会社 | 手法 | DB のネイティブ対応 | OSS（ライセンス・言語・状態） |
|---|---|---|---|
| Reddit | 確率的計数（講演）。HLL・Redis は一次資料で未確認 | Redis `PFADD`/`PFCOUNT`/`PFMERGE` | 未確認 |
| Twitter/X | HLL、Count-Min、Bloom、MinHash、QTree、SpaceSaver（Algebird）、Summingbird で集計 | HLL は多数。CMS: Redis 8 `CMS.*`。Algebird 形式を読む DB は未確認 | twitter/algebird（Apache-2.0, Scala, 活動中・最新リリース 2023-07）／twitter/summingbird（Apache-2.0, Scala, **archived**） |
| Meta（Presto） | HLL（sparse→dense）、スケッチを VARBINARY で Hive に保存しマージ | Presto/Trino `HyperLogLog` 型・`approx_set`・`merge`・`cardinality`、Velox（同一形式） | prestodb/presto, airlift/airlift, velox（いずれも Apache-2.0、Java/C++、活動中） |
| Meta（Scuba/Kraken） | 行ごとの sample rate＋集計時補正、古いデータの間引き | 自動補正つきは見当たらず。ClickHouse `SAMPLE`＋`_sample_factor`（手で補正） | 非公開（未確認） |
| Meta（Gorilla） | 可逆圧縮（delta-of-delta＋XOR）。統計的手法ではない | Prometheus TSDB `XOR` チャンク | facebookarchive/beringei（BSD＋特許許諾, C++, **archived**） |
| Meta（RocksDB） | Ribbon filter（Bloom 比 約 30% 減） | RocksDB `NewRibbonFilterPolicy` | facebook/rocksdb（GPLv2/Apache-2.0 二重, C++, 活動中） |
| Instagram | 一次資料見つからず | — | — |
| Google（PowerDrill/BigQuery） | HLL++ | BigQuery `HLL_COUNT.*`（ZetaSketch 形式、Beam・Scio と互換） | google/zetasketch（Apache-2.0, Java, 活動中） |
| Google（Procella） | HLL（uniques）、Bloom filter、標本統計 | 非公開エンジン | なし |
| Google（Monarch） | distribution（バケット化ヒストグラム）を値型に | 非公開エンジン | なし |
| Yahoo | DataSketches（HLL, CPC, Theta, Tuple, KLL, REQ, FI…） | Druid `DS_*`、Pinot、PostgreSQL 拡張、ClickHouse `uniqTheta`、Spark/Databricks、Trino/Presto（一部）、BigQuery UDF | apache/datasketches-java ほか（Apache-2.0, Java/C++/Python/Go/Rust, 活動中） |
| LinkedIn | Theta スケッチで集合積の基数 | Pinot `distinctCountThetaSketch`、BYTES 列、star-tree | apache/pinot（Apache-2.0, Java, 2026-12-18 にコミット） |
| Netflix | 固定 276 バケットの分布（PercentileTimer） | Druid contrib `spectatorHistogram` | Netflix/atlas（Apache-2.0, Scala）、Netflix/spectator（Apache-2.0, Java）、活動中 |
| Uber（AresDB） | HLL（`countDistinctHLL`） | AresDB 自身 | uber/aresdb（Apache-2.0, Go, archived ではないが最終 push 2024-07） |
| Uber（2026） | 近似を拒否し、分割 Roaring64Bitmap で厳密 | （Hive UDAF） | 未確認 |
| Metamarkets | HLL（2048 レジスタ・4bit＋オフセット） | Druid `hyperUnique`/`cardinality` | apache/druid（Apache-2.0, Java, 活動中） |
| Cloudflare | 多解像度サンプリング（ABR）、Horvitz–Thompson、ClickHouse の HLL 状態列 | ClickHouse `AggregateFunction`/`uniqHLL12`/`SAMPLE`。行ごとの補正は自前 | ABR は未確認 |
| Datadog | DDSketch（相対誤差、完全マージ可能） | ClickHouse `quantileDD`、Druid contrib `ddSketch` | DataDog/sketches-go・-java（Apache-2.0）、sketches-py（Other）、活動中 |
| Amazon | HLL | Redshift `HLLSKETCH` 型 | なし（商用） |

---

## 16. 要約（5 行）

1. 大規模データ企業の確率的圧縮は「異なり数＝HLL 系」「分布＝バケット／相対誤差スケッチ」「行＝サンプリング」「所属判定＝Bloom/Ribbon」の 4 系統で、一次資料に規模の数値があるのは Google（PowerDrill 1 日 500 万回）、Meta（Presto 7〜1000 倍、Scuba 70TB、Gorilla 1.37B/点）、LinkedIn（1TB→120GB）、Cloudflare（7 億件/秒）、Monarch（9500 億系列）など。
2. 共通の運用は「スケッチを値として保存し、後でマージ」（Meta Presto→Hive、LinkedIn Pinot、Google BigQuery↔Beam、Druid rollup）で、DB 側では Presto/Trino の HyperLogLog 型、BigQuery HLL_COUNT、Druid DS_*、Pinot、Redshift HLLSKETCH、ClickHouse AggregateFunction が対応する。
3. 形式の互換を一次資料が明言するのは Google（BigQuery・Beam・ZetaSketch・Scio）と Meta（Velox＝Presto と同一形式）、Yahoo DataSketches（2012 年の形式から読める）。
4. サンプリングを「行ごとの重み＋集計時の自動補正」として DB に持たせた例は Meta Scuba だけで、一般 DB は ClickHouse SAMPLE のように補正を利用者に任せる。Cloudflare は Horvitz–Thompson と信頼区間を自前で SQL に書いている。
5. Uber は 2026 年に「HLL の 1–5% 誤差は財務報告用 MAU には不可」として厳密計数を選んでおり、近似は用途で選ぶものだという一次資料上の対照例になる。

## 17. 未確認の項目

- Reddit「View Counting at Reddit」（2017）の本文（redditinc.com・reddit.com がこの環境からブロック）。HLL・Redis・Kafka・Nazar・Abacus・Cassandra の利用と数値、Reddit の OSS 公開の有無。
- Instagram 自身の一次資料（見つからず）。
- Netflix のデータ基盤での HLL・スケッチ利用（Distributed Counter 記事の一次 URL を得られず）。
- Google Analytics の HLL++ 解説（robots 拒否で取得不可）。Procella の HLL 実装が ZetaSketch と同一か。Cloud Monitoring の distribution 型の本文。
- Scuba・Kraken、Cloudflare ABR、Uber の厳密計数 UDAF の OSS 公開の有無。
- Algebird の直列化形式を直接読める DB。
- apache/pinot の archived フラグ（GitHub API 取得失敗。コミット日で活動は確認）、ClickHouse のライセンス（本調査では未確認）。
- Uber M3 の確率的手法、Twitter Manhattan の確率的手法。
- Airbnb・Pinterest・Discord・Slack の一次資料（各 1 回の検索で見つからず。無いとは断定しない）。
- GitHub API の `pushed_at` は最後のコミット日と一致しない場合がある（各リポジトリのコミット日そのものは、自分で clone した prom・rocks と 03 の clone 分のみ確認）。
