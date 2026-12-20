# 大規模データ向け確率的・近似データ構造の手法カタログ

取得日: 2026-12-20（版の記載がない Web 文書はこの日付で読んだもの）。
出典は原論文（出版社 DOI・arXiv・著者 PDF）、公式ドキュメント、ソースコード（repo@SHA:path:行）だけ。本文中の「（推論）」は、出典に明記はなく、出典の定義・構成から私が導いたことを示す。確かめられなかったことは「未確認」。

参照したソース（固定コミット）:

| 名前 | リポジトリ | SHA |
|---|---|---|
| ds-java | github.com/apache/datasketches-java | b902385c295359e0da609b556b0fab37646eda97 |
| redis | github.com/redis/redis | 41eb2cb372fb7b90b72004f4fe455a0195823f59 |
| postgresql-hll | github.com/citusdata/postgresql-hll | f5472411d6d715e438eb2a36453614f1c7c5fd68 |
| zetasketch | github.com/google/zetasketch | d098c49efb5a5bc70eec89c028a38b14b930ca98 |
| hdrhistogram | github.com/HdrHistogram/HdrHistogram | de84b0a7de2378abfc405da503bf4898e84ea98e |

## 0. 用語（マージ可能性の区別）

- **完全マージ可能（fully mergeable）**: 別々に作った要約を任意の木の形で何度合わせても、誤差・サイズの保証が単一ストリームで作った場合と同じに保たれること。**一方向マージ（one-way mergeable）**: 合わせる片方は「マージ結果ではない」要約でなければならない、という制限付き。出典: Agarwal, Cormode, Huang, Phillips, Wei, Yi, "Mergeable Summaries", PODS 2012（著者 PDF https://cse.hkust.edu.hk/~yike/pods12-mergeable.pdf 。PODS 版 DOI は未確認、TODS 2013 版は DOI 10.1145/2500128）。
- **無損失マージ**: マージ結果が「和集合（連結ストリーム）を最初から入れて作った状態」とビット単位で同じになること。HLL のレジスタ max などが該当。これは完全マージ可能よりも強い性質。
- 「結合的・可換」は、マージ関数が順序・括弧の付け方に依存しないこと。無損失マージなら結合的・可換（推論: 結果が和集合の状態に一意に決まるため）。

## 1. 一覧表

| 手法 | 推定するもの | 誤差の形（論文の言い方） | 状態サイズ | マージ | 集合演算 | 削除 |
|---|---|---|---|---|---|---|
| HyperLogLog | 異なり数 | 相対標準誤差 ≈ 1.04/√m | m レジスタ × 5 bit（32bit hash） | 無損失（レジスタ max） | 和のみ。積・差は包除原理（誤差大） | 不可 |
| HLL++ | 異なり数 | 同上＋小基数の補正・疎表現で改善 | 密 6·2^p bit、疎は可変 | 無損失（同じ p・同じ hash） | 同上 | 不可 |
| Ertl 改良推定量 / LogLog-Beta | 異なり数（推定量の改良） | 全域で不偏に近い（Ertl） | HLL と同じ（状態は変えない） | HLL と同じ | Ertl の最尤法で 2 スケッチの積・差を同時推定 | 不可 |
| CPC | 異なり数 | ICON ≈ 0.693/√k、HIP ≈ 0.589/√k | 圧縮状態。同精度の HLL より約 40% 小 | ICON はマージ後も単一と同じ推定。HIP はマージ不可 | 和のみ | 不可 |
| Theta / KMV | 異なり数＋集合式 | 不偏、RSE < 1/√(k−1) | 最大 k 個前後のハッシュ値 | 完全マージ可能（θ の最小を取る） | 和・積・差（積・差の誤差は和に対する比で悪化） | 記述なし |
| Tuple | 異なり数＋キーごとの集計値 | Theta と同じ＋要約値の推定 | Theta＋キーごとの要約 | 要約の合成規則は利用者定義 | Theta と同じ | 記述なし |
| KLL | 分位点（順位） | 加法順位誤差 εn、確率 1−δ | O((1/ε)√log(1/δ) + log(εn)) | 完全マージ可能（Thm 1 版） | — | 不可 |
| REQ | 分位点（順位、相対） | 乗法 (1±ε) 順位誤差 | O(log^1.5(εn)/ε) | 完全マージ可能 | — | 不可 |
| GK | 分位点 | 決定的、順位誤差 εN | O((1/ε)log(εN)) | 一方向のみ | — | 不可 |
| q-digest | 分位点（整数域） | 順位誤差 (log σ / k)·n | ≤ 3k ノード | マージ後も同じ相対誤差 | — | 不可 |
| t-digest | 分位点（尾部重視） | 形式的保証なし（実験） | 重心 ≤ ⌈δ⌉ 個 | 可能だが順序依存、単一と同一ではない | — | 不可 |
| DDSketch | 分位点（値の相対誤差） | 値の相対誤差 α | 非空バケツ数（上限 m で畳み込み） | 完全マージ可能（同じ α） | — | 論文の記述は未確認 |
| UDDSketch | 分位点（値の相対誤差） | α が畳み込みごとに増える、全分位点に保証 | m バケツ固定 | DDSketch 同等（未確認） | — | 未確認 |
| HDR Histogram | 値の分布 | 有効桁数 d の量子化（例 3 桁 → 0.1%） | 範囲と桁数だけで決まる固定 | add()/subtract() API | — | subtract() で差し引き |
| Count-Min | 頻度（点問い合わせ） | 過大推定 ≤ ε‖a‖₁、確率 1−δ | ⌈e/ε⌉ × ⌈ln 1/δ⌉ カウンタ | 加算（線形、推論） | — | 負の更新可（中央値で 3ε） |
| Count Sketch | 頻度・重い要素 | ±8γ、γ = 尾部 L2 / √b | O(k log(n/δ) + …) | 加算・減算 | — | 加減算可 |
| Space-Saving | Top-K・頻度 | 過大推定 ≤ N/m | m カウンタ | 完全マージ可能（MG と同型） | — | 不可 |
| Misra-Gries | 頻出要素 | 閾値 N/k 超の要素を保持 | k カウンタ | 完全マージ可能 | — | 不可 |
| MinHash | Jaccard 類似度・包含 | 二項分布（標本数 s） | s 個の最小ハッシュ | 最小値の合成（推論） | 類似度から積の大きさ（推論） | 不可 |
| b-bit MinHash | Jaccard 類似度 | 不偏、分散増を標本数で補う | s × b bit | 未確認 | — | 不可 |
| Bloom | 所属判定 | 偽陽性 P = (1−(1−d/N)^n)^d、偽陰性なし | N bit | 同じ N・同じ hash なら OR（推論） | 和は OR（推論） | 不可 |
| Counting Bloom | 所属判定＋削除 | Bloom と同じ | N × 4 bit | 未確認 | — | 可（飽和すると偽陰性） |
| Cuckoo filter | 所属判定＋削除 | 偽陽性 ε | ≈ (log2(1/ε)+3)/α bit/要素 | 記述なし | — | 可（未挿入の削除で偽陰性） |
| XOR filter | 所属判定（静的） | 偽陽性 2^−k | ≈ 1.23k bit/要素 | 不可（不変、再構築） | — | 不可 |
| Binary fuse | 所属判定（静的） | 偽陽性 2^−k | 下限の 13% 増（変種 8%） | 不可（静的） | — | 不可 |
| Ribbon | 所属判定（静的） | 偽陽性 2^−r | 下限の約 1% 増（Balanced） | 記述なし（静的） | — | 不可 |
| Reservoir | 一様標本 | 標本は厳密に一様 | n 件 | 重み付きの和（DataSketches） | — | 不可 |
| Roaring（対照） | 整数集合そのもの（厳密） | 誤差なし | 2^16 ごとに配列 or ビットマップ | 和（OR）は厳密 | 和・積を厳密に | 可 |

以下、手法ごとの詳細。

---

## 2. 異なり数（基数）推定

### 2.1 HyperLogLog（HLL）

- **原論文**: Philippe Flajolet, Éric Fusy, Olivier Gandouet, Frédéric Meunier, "HyperLogLog: the analysis of a near-optimal cardinality estimation algorithm", AofA'07（DMTCS Proceedings）, pp. 137–156, 2007. DOI 10.46298/dmtcs.3545 / PDF https://dmtcs.episciences.org/3545/pdf
- **推定するもの**: 多重集合の異なり要素数。
- **誤差保証**: 相対精度は「典型的に約 1.04/√m」（m はレジスタ数）。
- **状態サイズ**: m 個のレジスタ。32 bit ハッシュ・5 bit レジスタで m = 2048 のとき、10^9 超の基数を約 2% の誤差、約 1.5 kB で推定できると論文は書く。
- **補正**: 生の推定値 E ≤ 5m/2 で空レジスタ数 V を使う線形計数 m·log(m/V) に切り替え。32 bit ハッシュでは E > 2^32/30 で −2^32·log(1 − E/2^32) の大基数補正。定数 α_m（α16 = 0.673, α32 = 0.697, α64 = 0.709, m ≥ 128 は 1/(2 log 2) ≈ 0.72134 に近づく式）。
- **マージ**: 同じパラメータ (p, q) のスケッチはレジスタごとの max で合わせられ、結果は和集合のスケッチと一致し、挿入順にも依存しない（Ertl 2017, §2.1, Algorithm 2: https://arxiv.org/pdf/1702.01284 ）。したがって無損失・結合的・可換・冪等（冪等は推論）。
- **集合演算**: 和は max。積・差は包除原理になり、Dasgupta et al. 2016 は HLL の包除原理による積推定の分散がおよそ n_U²/k で、multiKMV より n_U/n_I 倍悪いと書く（https://arxiv.org/pdf/1510.01455 ）。
- **削除**: 不可（レジスタは max でしか更新されない構造。推論）。
- **弱点**: 小基数でのバイアス（線形計数への切替えで対処）、32 bit ハッシュでは 2^32 付近の衝突、積・差の推定が弱い。

### 2.2 HyperLogLog++（HLL++）

- **原論文**: Stefan Heule, Marc Nunkesser, Alexander Hall, "HyperLogLog in Practice: Algorithmic Engineering of a State of The Art Cardinality Estimation Algorithm", EDBT/ICDT 2013（Genoa）. DOI 10.1145/2452376.2452456（ACM ページは取得失敗、Google Research 掲載ページ https://research.google/pubs/hyperloglog-in-practice-algorithmic-engineering-of-a-state-of-the-art-cardinality-estimation-algorithm/ と PDF で確認）。
- **変更点**:
  1. **64 bit ハッシュ**: 10 億超に対応。レジスタは 5→6 bit、密表現は 6·2^p bit。32 bit 用の大基数補正は不要に。
  2. **経験的バイアス補正**: 基数ごとに 5000 個のデータで測ったバイアスを 200 点保持し、k = 6 の近傍補間で補正。E ≤ 5m のときだけ適用。
  3. **線形計数の閾値**: 精度ごとに経験的に決める（本文には p = 14 で 11500 のみ。他の値は著者の実装側にあり、未確認）。
  4. **疎表現**: 小基数のあいだは p' = 25（列ストアでは p' = 20）の高精度でインデックスと ρ を 32 bit 整数に詰めた整列リスト＋一時集合で持ち、可変長符号化と差分符号化で圧縮。疎リストが 6m bit を超えたら密表現に変換。
- **誤差**: 漸近的には HLL と同じ 1.04/√m（ZetaSketch の実装コメントも「相対誤差 1.04/√(2^precision)」: zetasketch@d098c49:java/com/google/zetasketch/HyperLogLogPlusPlus.java:388-394）。p = 14・p' = 25 で、基数約 12,000 までは疎表現で平均誤差が約 1/4 になると論文は報告。
- **状態サイズ**: 密で 6·2^p bit。p = 14 で疎のまま持てる組は最大 12107。
- **マージ**: 密同士はレジスタ max。異なる p は低い方に合わせる必要がある（DataSketches の HllUnion は「見た中で最小の lgConfigK を継承する」: ds-java@b902385:src/main/java/org/apache/datasketches/hll/HllUnion.java:46-50）。
- **弱点**: バイアス補正表は経験値（実装依存）。p をまたぐマージは精度が下がる側に揃う。

### 2.3 改良推定量（Ertl 2017）と LogLog-Beta

- **Ertl**: Otmar Ertl, "New cardinality estimation algorithms for HyperLogLog sketches", arXiv:1702.01284, 2017（https://arxiv.org/abs/1702.01284 。出版先は arXiv ページに記載なし）。
  - 改良生推定量: 零レジスタ数と飽和レジスタ数をレジスタ分布から推定した値で置き換える（σ, τ 級数、§3.3）。「全基数域で」働き、マジックナンバーや場合分けを含まない（§1.1, §3.4）。経験的補正表は不要。誤差は「1/√m のように縮む」（§2。定数 1.04 は本文から未確認）。
  - 最尤推定量（§4）: 高精度で完全に不偏、改良生推定量よりわずかに精密（§4.5）。
  - 2 スケッチの同時推定（§5）: S₁∖S₂, S₂∖S₁, S₁∩S₂ の大きさを最尤で同時推定し、包除原理より全ケースで良く、2 倍超の改善例もある（§5.3）。状態は普通の HLL のまま（推定側の改良）。
- **LogLog-Beta**: Jason Qin, Denys Kim, Yumei Tung, "LogLog-Beta and More: A New Algorithm for Cardinality Estimation Based on LogLog Counting", arXiv:1612.02284, 2016（https://arxiv.org/abs/1612.02284v3 ）。全基数域を「一つの式」で扱い追加のバイアス補正が要らない、精度は HLL/HLL++ と同等以上とシミュレーションで主張。式の中身（零レジスタ数の多項式であること等）は抄録から未確認。
- **DB への含意（推論）**: どちらも保存状態（レジスタ配列）を変えずに推定関数だけを差し替える改良なので、保存形式と推定関数を分けておけば後から推定量を変えられる。

### 2.4 CPC（Compressed Probabilistic Counting）

- **原論文**: Kevin J. Lang, "Back to the Future: an Even More Nearly Optimal Cardinality Estimation Algorithm", arXiv:1708.06839, 2017（https://arxiv.org/abs/1708.06839 。出版先記載なし）。論文は FM85（Flajolet–Martin 1985）の状態を圧縮して 3 種の新推定量を当てる方式として書いており、「CPC」は DataSketches 側の名前。
- **誤差**: FM85＋HIP ≈ 0.589/√k（§6）、FM85＋ICON ≈ 0.693/√k（§5.1, §1.2）。比較値として HLL の HIP 0.8325546、HLL 推定量 1.0389618（図 1）。DataSketches HLL の定数も同じ値（ds-java@b902385:src/main/java/org/apache/datasketches/hll/HllUtil.java:67-68）。
- **状態サイズ**: エントロピーは FM85 が 4.70k bit、HLL が 2.83k bit（§1.2）。k あたりでは FM85 が大きいが誤差定数が小さく、論文は圧縮 FM85 が同精度で HLL のエントロピーより小さいと主張（§9–10）。DataSketches の文書は「同程度の精度の HLL より約 40% 小さい」、ただし直列化・復元は HLL の方が速い（https://datasketches.apache.org/docs/CPC/CpcSketches.html ）。既定 lgK = 11（ds-java@b902385:src/main/java/org/apache/datasketches/cpc/CpcSketch.java:71）。
- **マージ**: ICON と MDL はマージ後のスケッチで連結ストリームと同じ推定を返す。HIP は処理順に依存し「マージを生き残らない」（§2.5）。つまり状態のマージは可能だが、マージ後は精度の低い ICON 側の誤差になる（推論）。
- **集合演算**: 和のみ。積・差は Theta を使えと DataSketches 文書。
- **削除**: 不可。

### 2.5 Theta スケッチ / KMV

- **原論文（Theta）**: Anirban Dasgupta, Kevin Lang, Lee Rhodes, Justin Thaler, "A Framework for Estimating Stream Expression Cardinalities", arXiv:1510.01455（v2 2016）. ICDT 2016 掲載は arXiv 本文から未確認（LIPIcs DOI も未確認）。https://arxiv.org/abs/1510.01455
- **原論文（KMV）**: Z. Bar-Yossef, T. S. Jayram, R. Kumar, D. Sivakumar, L. Trevisan, "Counting Distinct Elements in a Data Stream", RANDOM 2002, LNCS 2483, Springer. DOI 10.1007/3-540-45726-7_1。論文自体の誤差・空間の式は本文を読めず未確認。
- **推定するもの**: 異なり数と、複数ストリームの集合式（和・積・差）の異なり数。
- **誤差保証**: 1-Goodness 条件を満たすサンプラーなら部分集団推定（和・積含む）は不偏、単調性を満たせば合成推定の分散は連結ストリームで同じサンプラーを回した場合以下（Thm 3.12）。KMV の分散は n_A²/(k−1) 未満。DataSketches の文書は RSE < 1/√(k−1)（https://datasketches.apache.org/docs/Theta/ThetaAccuracy.html ）。Alpha アルゴリズム＋HIP は単一ストリームで 0.708/√k 未満。
- **状態サイズ**: 閾値 θ 未満のハッシュ値を最大 k 個程度。DataSketches の既定 nominal entries = 4096（ds-java@b902385:src/main/java/org/apache/datasketches/thetacommon/ThetaUtil.java:55）。
- **マージ・集合演算**: 和は θ の最小値を取り、それ未満の値を残す。積は同じ θ_U で全スケッチに共通な値を残す。論文が扱うのは和と積で、差（A not B）の保証は論文には無い。DataSketches は差を実装している（ds-java@b902385:src/main/java/org/apache/datasketches/theta/ThetaAnotB.java）。
- **弱点**: 積・差の結果は和の θ で標本化されるので、積が和より小さいと誤差が大きい。DataSketches 文書は積の誤差を「sqrt(F) × 入力の RSE」（F = 和の大きさ／積の大きさ）とし、k = 4096（RSE ≈ 1.6%）でも 4M 件と 4K 件の部分集合の積は RSE ≈ 50% になる例を挙げる。差も同様（https://datasketches.apache.org/docs/Theta/ThetaSketchSetOpsAccuracy.html ）。
- **削除**: 論文・文書とも記述を確認できず（未確認）。

### 2.6 Tuple スケッチ

- **出典**: 論文ではなく DataSketches 文書（https://datasketches.apache.org/docs/Tuple/TupleOverview.html ）。Theta の拡張で、保持する各ハッシュ値に Summary オブジェクトを付ける。θ は実効的な標本化率。
- **推定するもの**: 異なり数に加えて、キーごとの属性（表示数・クリック数など）の母集団合計。列の合計 ÷ θ が母集団合計の不偏推定と文書は書く。
- **マージ**: 要約値を更新時・集合演算時にどう合成するかは「拡張の開発者次第」。つまり要約の合成則（和・最大・最新など）を型として決める必要がある。
- **集合演算**: Theta と同じ枠組み（近似結合などのラッパーがあると文書）。
- **弱点**: Theta と同じ積・差の誤差特性（推論）。

---

## 3. 分位点（分布）

### 3.1 KLL

- **原論文**: Zohar Karnin, Kevin Lang, Edo Liberty, "Optimal Quantile Approximation in Streams", arXiv:1603.05346, 2016（https://arxiv.org/abs/1603.05346 。FOCS 2016 掲載は arXiv 本文から未確認）。
- **推定するもの**: 問い合わせ値の順位（rank）、そこから分位点。
- **誤差保証**: 順位の**加法**誤差 εn を確率 1−δ で。
  - Thm 1（容量が幾何的に減る compactor 列。DataSketches が実装する形）: 空間 O((1/ε)√log(1/δ) + log(εn))、**マージ可能**。
  - Thm 5: 上位の compactor を GK に置き換えて O((1/ε) log log(1/δ))、下限と一致。ただし GK が完全マージ可能と知られていないので一方向マージのみ。
- **実装の既定**: DataSketches k = 200（ds-java@b902385:src/main/java/org/apache/datasketches/kll/KllSketch.java:109）で正規化順位誤差約 1.65%（https://datasketches.apache.org/docs/KLL/KLLSketch.html ）。マージは union オブジェクトではなく merge メソッド。
- **削除**: 不可。
- **弱点**: 誤差は順位の加法誤差なので、p99.99 のような尾部では値の相対精度が出にくい（これが REQ の動機。REQ 抄録 https://arxiv.org/abs/2004.01668 ）。

### 3.2 REQ（Relative Error Quantiles）

- **原論文**: Graham Cormode, Zohar Karnin, Edo Liberty, Justin Thaler, Pavel Veselý, "Relative Error Streaming Quantiles", PODS 2021. DOI 10.1145/3452021.3458323, arXiv:2004.01668。
- **誤差保証**: 順位の**乗法** (1±ε) 誤差。空間 O(log^1.5(εn)/ε)、最適から O(√log(εn)) 倍以内。ストリーム長の事前知識不要、「完全マージ可能」。
- **実装**: DataSketches は高順位側（HRA）か低順位側（LRA）のどちらに精度を寄せるかを選べ、HRA では順位 1.0 で誤差 0 に近づく（https://datasketches.apache.org/docs/REQ/ReqSketch.html 。既定 k は文書に記載なし）。
- **弱点**: 精度は片側の端に寄る（両端同時ではない。文書の HRA/LRA の説明から推論）。

### 3.3 GK（Greenwald–Khanna）

- **原論文**: Michael Greenwald, Sanjeev Khanna, "Space-Efficient Online Computation of Quantile Summaries", ACM SIGMOD 2001（Santa Barbara）, pp. 58–66. DOI 10.1145/375663.375670（著者 PDF https://www.cis.upenn.edu/~sanjeev/papers/sigmod01_quantiles.pdf で本文確認）。
- **誤差保証**: 決定的。任意の分位点問い合わせに順位誤差 εN で答える。最悪空間 O((1/ε) log(εN))（抄録）。
- **マージ**: 一方向マージのみ。Agarwal et al. は完全マージ可能性を示せず、そうでないと予想（PODS 2012, Corollary 2）。
- **削除**: 不可（オンライン・単一パス）。
- **弱点**: 分散集約で木状に何度もマージする用途に向かない。

### 3.4 q-digest

- **原論文**: Nisheeth Shrivastava, Chiranjeeb Buragohain, Divyakant Agrawal, Subhash Suri, "Medians and Beyond: New Aggregation Techniques for Sensor Networks", arXiv:cs/0408039, 2004（SenSys 2004 掲載。arXiv 本文からは会議名を確認できず未確認。DOI も未確認）。
- **前提**: 値は整数域 [1, σ]（§2）。
- **誤差保証**: サイズは高々 3k（Lemma 1）。各ノードの計数誤差は (log σ / k)·n（Lemma 2）。メモリ m なら ε ≤ 3 log σ / m（Thm 1）。返す値の順位は qn と (q+ε)n の間で、真の分位点を下回らない（§4.1）。
- **マージ**: 2 つの q-digest の和を取って圧縮。マージ後も同じ相対誤差（Algorithm 2, Lemma 3）。
- **弱点**: 整数域が前提。誤差が log σ に比例するので域が広いと不利。

### 3.5 t-digest

- **原論文**: Ted Dunning, Otmar Ertl, "Computing Extremely Accurate Quantiles Using t-Digests", arXiv:1902.04023, 2019（https://arxiv.org/abs/1902.04023 ）。
- **誤差**: q の精度が max(q, 1−q) に対して相対的、と主張。ただし**形式的な最悪誤差保証はない**。§3.3 で δ に対する誤差のスケーリングの厳密な説明はまだない、マージ後の digest の誤差も厳密な上界を出しにくい、と論文自身が書く。
- **パラメータ**: 圧縮パラメータ δ。メモリ Θ(δ)。スケール関数 k0（線形、一様）〜 k3（min(q,1−q) に比例、尾部最強）。
- **状態サイズ**: 完全にマージ済みの digest で重心数 ≤ ⌈δ⌉（k1, k2, k3）、下はおよそ ⌊δ/2⌋。k2, k3 は約 10^60 件までこの上限で、それ以上は log log n 程度で増える。
- **マージ**: サイズ上限は保たれるが、精度は全データを一度に入れた digest と同じではない（「弱く順序付いた」状態になる）。走査方向が一方向だと q = 0 側が偏るので交互走査を推奨。整列済み入力では重心数が際限なく増えうるので定期的な統合が必要。
- **弱点**: 保証がない、マージ結果が順序依存（結合的・可換ではない。推論）、整列入力に弱い。

### 3.6 DDSketch

- **原論文**: Charles Masson, Jee E. Rim, Homin K. Lee, "DDSketch: A fast and fully-mergeable quantile sketch with relative-error guarantees", PVLDB 12(12): 2195–2205, 2019. DOI 10.14778/3352063.3352135, arXiv:1908.10693。
- **誤差保証**: **値**の相対誤差。推定 x̃_q が |x̃_q − x_q| ≤ α·x_q なら α-accurate（Def. 1）、全 q ∈ [0,1] について（Prop. 3）。
- **構造**: γ = (1+α)/(1−α)、値 x はバケツ i = ⌈log_γ x⌉、代表値 2γ^i/(γ+1)（Lemma 2）。負値は絶対値で別スケッチ、0 付近は専用バケツ。
- **状態サイズ**: 上限なしだと非空バケツ数（最悪 n）。バケツ上限 m を超えたら最小インデックス側を畳み込み、x_1 ≤ x_q·γ^(m−1) なら q は α-accurate のまま（Prop. 4）。対数の裾が亜指数的な分布では対数サイズ（Thm 9）。
- **マージ**: 同じインデックスの計数を足すだけ。同じ γ（同じ α）が条件。上限超過なら下側を畳み込む。論文題名どおり完全マージ可能。結合的・可換（推論: バケツ境界がデータに依存しないため。上限での畳み込みを含めても下側から畳むだけ）。
- **弱点**: 畳み込み後は低分位点の保証が落ちる。亜指数的でない分布では畳み込みの形式保証が無い（UDDSketch 論文の指摘）。

### 3.7 UDDSketch

- **原論文**: Italo Epicoco, Catiuscia Melle, Massimo Cafaro, Marco Pulimeno, Giuseppe Morleo, "UDDSketch: Accurate Tracking of Quantiles in Data Streams", IEEE Access, 2020. DOI 10.1109/ACCESS.2020.3015599（DOAJ 記録のメタデータから。doi.org は ieeexplore 9163358 に転送されるが本文ページは取得できず、巻・頁は未確認）。arXiv:2004.08604。
- **差分**: DDSketch が 2 バケツだけ畳むのに対し、全バケツを 2 つずつ一様に畳む。畳むたびに γ' = γ²、α' = 2α/(1+α²)、k 回後は α_k = tanh(2^(k−1)·arctanh α_0)。
- **誤差保証**: 定義域 [x_min, x_max] ⊂ ℝ>0 と m バケツで α̂ = (γ̃²−1)/(γ̃²+1)、γ̃ = (x_max/x_min)^(1/m)（Thm 3）。任意の入力分布・全分位点に対する保証。x_min, x_max を推定する場合は確率 1−δ。
- **マージ**: 論文本文からは条件を確認できず未確認（DDSketch の「同じ α」の記述のみ）。
- **弱点**: 畳むほど全体の精度が落ちる。正の値が前提（Thm 3）。

### 3.8 HDR Histogram

- **出典**: 論文なし。作者 Gil Tene（hdrhistogram@de84b0a:src/main/java/org/HdrHistogram/AbstractHistogram.java:5）。公式サイト https://www.hdrhistogram.org/ はメタデータしか取れず、README で確認。
- **推定するもの**: 設定した**整数**範囲の値の分布。
- **誤差**: 有効桁数 numberOfSignificantValueDigits で量子化を制御。3 桁なら量子化は値の 1/1000（0.1%）以下（README 26-37 行）。
- **状態サイズ**: 記録件数に依存せず、範囲と精度だけで決まる固定サイズ。記録は割り当てなし・定数時間（README 55-60 行）。例: 最大値 3,600,000,000・3 桁で約 185 KB（README 88-90 行）。見積式は README 267-292 行。
- **マージ**: add(otherHistogram)（AbstractHistogram.java:725、範囲外なら ArrayIndexOutOfBoundsException）、subtract（同 782）。圧縮直列化 encodeIntoCompressedByteBuffer（同 2010）。
- **弱点**: 範囲を事前に決める必要がある（範囲外の値は入らない）。桁数を上げるとサイズが大きい。

---

## 4. 頻度・重い要素（Top-K）

### 4.1 Count-Min

- **原論文**: Graham Cormode, S. Muthukrishnan, "An improved data stream summary: the count-min sketch and its applications", Journal of Algorithms 55(1): 58–75, 2005. DOI 10.1016/j.jalgor.2003.12.001（著者ページ https://www.cs.ox.ac.uk/people/graham.cormode/pubs/html/CormodeMuthukrishnan04CMJalg.html 、本文 PDF で確認）。
- **構造**: d × w のカウンタ、w = ⌈e/ε⌉、d = ⌈ln(1/δ)⌉、ペアワイズ独立ハッシュ。
- **誤差保証**: 非負の場合、推定（d 行の最小）は真値を下回らず、確率 1−δ で真値 + ε‖a‖₁ 以下（Thm 1）。負の更新がある一般の場合は中央値を使い、確率 1−δ^(1/4) で ±3ε‖a‖₁（Thm 2）。
- **状態サイズ**: (2 + e/ε)·ln(1/δ) 語。
- **マージ**: 論文は線形射影として扱う。同じハッシュ関数どうしなら要素ごとの加算で和ベクトルのスケッチになる（推論、論文は明示していない）。加算なので結合的・可換・無損失（推論）。
- **削除**: 負の更新で可能（ただし Thm 2 の両側誤差になる）。
- **弱点**: 誤差が全体の L1 ノルムに比例するので、小頻度の要素は相対的に大きく過大評価される。

### 4.2 Count Sketch

- **原論文**: Moses Charikar, Kevin Chen, Martin Farach-Colton, "Finding Frequent Items in Data Streams", ICALP 2002, LNCS 2380. DOI 10.1007/3-540-45465-9_59（著者版 PDF https://www.cs.princeton.edu/courses/archive/spr04/cos598B/bib/CharikarCF.pdf ）。
- **誤差保証**: 確率 1−δ で全推定が真値 ±8γ 以内、γ = √(Σ_{q'>k} n_{q'}² / b)（上位 k を除いた尾部の L2 ノルム ÷ √b）。
- **状態サイズ**: Thm 1 で O(k log(n/δ) + (Σ_{q'>k} n_{q'}²)/(n_k)² · log(n/δ))。
- **マージ・削除**: 同じハッシュのスケッチは加算・減算できる（§4.2 で減算を使用）。一般的なターンスタイル解析は論文にない。
- **弱点**: 両側誤差。Count-Min より空間の定数が大きい（推論）。

### 4.3 Space-Saving

- **原論文**: Ahmed Metwally, Divyakant Agrawal, Amr El Abbadi, "Efficient Computation of Frequent and Top-k Elements in Data Streams", ICDT 2005. DOI 10.1007/978-3-540-30570-5_27（会議版の頁・LNCS 番号は未確認。本文は https://cse.hkust.edu.hk/~raywong/comp5331/References/EfficientComputationOfFrequentAndTop-kElementsInDataStreams.pdf ）。
- **誤差保証**: m カウンタで最小カウンタ値 min ≤ N/m（Lemma 1）、min を超える頻度の要素は必ず監視されている（Thm 1）。カウンタは過大推定。各要素は挿入時に追い出したカウンタ値 ε_i を持ち、count_i − ε_i が保証された回数。
- **マージ**: 論文は扱っていない。Agarwal et al. が Misra-Gries と「本質的に同じ」（同型）と示し、完全マージ可能性を継承（Corollary 1）。
- **削除**: 不可。

### 4.4 Misra-Gries

- **原論文**: J. Misra, David Gries, "Finding Repeated Elements", Science of Computer Programming 2(2): 143–152, 1982. DOI 10.1016/0167-6423(82)90012-0（本文 PDF https://users.cs.utah.edu/~pandey/courses/cs6968/spring23/papers/mg.pdf ）。
- **保証**: Thm 1「N/k 回より多く現れうる値は k-reduced bag の中の値だけ」（抽出テキストの記号が崩れており、閾値の正確な表記は原文画像で要確認）。高々 k 個の要素を保持。推定値の誤差上界の明示は本文から未確認。
- **マージ**: 対応カウンタを足し、(k+1) 番目に大きいカウンタ値を全体から引く。サイズ O(1/ε)、誤差 εn のまま。完全マージ可能（Agarwal et al. PODS 2012）。
- **実装例**: DataSketches Frequent Items は MG の変種、epsilon = 3.5/M（M = maxMapSize）、(UB − LB) ≤ W·epsilon、0.75M 未満の異なり数なら厳密。NO_FALSE_POSITIVES / NO_FALSE_NEGATIVES の 2 つの取り出し方（https://datasketches.apache.org/docs/Frequency/FrequentItemsOverview.html ）。

---

## 5. 類似度

### 5.1 MinHash

- **原論文**: Andrei Z. Broder, "On the resemblance and containment of documents", Compression and Complexity of SEQUENCES 1997. DOI 10.1109/SEQUEN.1997.666900（PDF https://www.cs.princeton.edu/courses/archive/spring13/cos598C/broder97resemblance.pdf 。PDF には会議名の行がなく、会議名・DOI は検索結果の書誌から。未確認扱い）。
- **推定するもの**: 類似度 r(A,B) = |S(A)∩S(B)| / |S(A)∪S(B)| と包含 c(A,B) = |S(A)∩S(B)| / |S(A)|。
- **誤差**: ランダム置換 π の下で π(S(A)∪S(B)) の最小要素が両方の最小 s 個に入る確率が r（Thm 1）。推定値が [r−ε, r+ε] に入る確率は s に関する二項和で与えられ、閉じた式はない。「100 標本で妥当、200 で十分以上」、r が 0.5 付近だと悪い（§4.2）。
- **状態サイズ**: s 個のハッシュ値。
- **マージ**: Thm 1 の「最小 s 個」構成なら、和集合の最小 s 個は両者の最小 s 個の和集合から取れる（推論）。
- **集合演算**: 類似度 × 和の大きさで積の大きさを推定できる（推論）。
- **削除**: 不可。

### 5.2 b-bit MinHash

- **原論文**: Ping Li, Arnd Christian König, "b-Bit Minwise Hashing", WWW 2010（Raleigh）, pp. 671–680（会議 PDF https://archives.iw3c2.org/www2010/proceedings/www/p671.pdf 。頁は URL の p671 から、終頁は未確認）. DOI 10.1145/1772690.1772759（DOI は検索結果の書誌から、未確認）, arXiv:0910.3349。
- **誤差**: 任意の b で不偏推定量。b = 1・R = 0.5 で分散は最大 3 倍 → 標本数を約 3 倍にして補い、64 bit 比で約 21.3 倍、32 bit 比で 10.7 倍の節約（R > 0.5 のとき）。
- **弱点**: R が小さいと b = 1 は不利、R < 約 0.4 では b = 2 が良い（図 1）。
- **マージ**: 下位 b bit しか残らないので最小値の比較による合成はできない（推論）。未確認。

---

## 6. 所属判定フィルタ

### 6.1 Bloom filter

- **原論文**: Burton H. Bloom, "Space/Time Trade-offs in Hash Coding with Allowable Errors", Communications of the ACM 13(7): 422–426, 1970. DOI 10.1145/362686.362692（PDF https://www.cs.princeton.edu/courses/archive/spr05/cos598E/bib/p422-bloom.pdf ）。
- **誤差**: 偽陽性率 P = (1 − φ)^d、φ = (1 − d/N)^n（d はメッセージごとのビット数、N はビット数、n は格納数。式 17）。偽陰性なし。
- **マージ・集合演算**: 同じ N・同じハッシュのフィルタはビット OR で和集合のフィルタになる（推論、原論文に記述なし）。積の AND は近似（推論）。
- **削除**: 不可。
- **弱点**: n が増えると偽陽性率が上がり、後からサイズを変えられない（推論）。

### 6.2 Counting Bloom filter

- **原論文**: Li Fan, Pei Cao, Jussara Almeida, Andrei Z. Broder, "Summary Cache: A Scalable Wide-Area Web Cache Sharing Protocol", IEEE/ACM Transactions on Networking 8(3): 281–293, 2000（PDF https://pages.cs.wisc.edu/~jussara/papers/00ton.pdf 。DOI 10.1109/90.851975 は未確認）。
- **構造**: ビットごとにカウンタを持ち削除可能に。カウンタが 16 に達する確率は 1.37×10^−15 × m 未満なので 4 bit で十分。
- **弱点**: 15 を超えたら 15 に留め、多数の削除後に偽陰性が起きうる。

### 6.3 Cuckoo filter

- **原論文**: Bin Fan, David G. Andersen, Michael Kaminsky, Michael D. Mitzenmacher, "Cuckoo Filter: Practically Better Than Bloom", CoNEXT 2014（Sydney）. DOI 10.1145/2674005.2674994。
- **空間**: 要素あたり約 (log2(1/ε) + 3)/α bit（α は負荷率）。4 エントリのバケツで約 95% まで埋められる。
- **削除**: 動的な追加・削除を支持。ただし挿入していない要素を削除すると別の実要素を消し、偽陰性になりうる。
- **弱点**: 追い出しの上限に達すると挿入失敗（満杯扱い）。同じ要素を 2b 回超挿入する用途に向かない。
- **マージ**: 論文に記述なし（未確認）。

### 6.4 XOR filter

- **原論文**: Thomas Mueller Graf, Daniel Lemire, "Xor Filters: Faster and Smaller Than Bloom and Cuckoo Filters", ACM Journal of Experimental Algorithmics 25: 1–16, 2020. DOI 10.1145/3376122, arXiv:1912.08258。
- **空間・誤差**: k bit フィンガープリントで約 1.23k bit/要素（k = 8 で 9.84）、偽陽性率 2^−k（k = 8 で約 0.39%）。
- **性質**: 不変（immutable）。追加・削除は再構築。構築は失敗しうるので新しいハッシュで再試行（成功確率 > 0.8）。

### 6.5 Binary fuse filter

- **原論文**: Thomas Mueller Graf, Daniel Lemire, "Binary Fuse Filters: Fast and Smaller Than Xor Filters", ACM Journal of Experimental Algorithmics 27: 1–15, 2022. DOI 10.1145/3510449, arXiv:2201.01174。
- **空間**: 理論下限の 13% 以内（速度を少し落とす変種で 8%）。XOR filter は 23%、Bloom は 44%。構築は XOR filter の 2 倍超速い。
- **性質**: 静的（XOR filter と同系統）。

### 6.6 Ribbon filter

- **原論文**: Peter C. Dillinger（Facebook）, Stefan Walzer（University of Cologne）, "Ribbon filter: practically smaller than Bloom and Xor", arXiv:2103.02515, 2021（v1 2021-03-03。出版先・DOI は arXiv ページに記載なし）。
- **空間**: Balanced Ribbon（w = 64）で 1.005λ + 0.008 bit/要素（λ は情報理論下限）、r = 7 で約 0.7% の余剰。
- **性質**: 「静的な集合のためのフィルタ」。削除・マージの記述なし。構築後に列を落として小さくする「弾力性」はある。

---

## 7. サンプリング

### 7.1 Reservoir sampling（Vitter）

- **原論文**: Jeffrey Scott Vitter, "Random Sampling with a Reservoir", ACM Transactions on Mathematical Software 11(1): 37–57, 1985. DOI 10.1145/3147.3165。
- **内容**: 大きさ不明 N の母集団から非復元で n 件を一様に 1 パスで取る。Algorithm Z は定数空間・期待時間 O(n(1 + log(N/n)))で、定数倍を除き最適。Algorithm R の扱い（誰に帰属させているか等）は抄録から未確認。
- **誤差**: 標本そのものは厳密に一様。推定量の誤差は標本数と推定する統計量次第（推論）。
- **マージ**: 論文は扱わない（未確認）。DataSketches は各リザーバの大きさと見た総件数から重みを計算して和を取り、和の後も各要素の選択確率は等しい（順列の一様性の保証は失われる）。和の容量は maxUnionCapacity を超えない（https://datasketches.apache.org/docs/Sampling/ReservoirSampling.html ）。
- **削除**: 不可。

---

## 8. 対照: Roaring bitmaps（厳密）

- **原論文**: Samy Chambi, Daniel Lemire, Owen Kaser, Robert Godin, "Better bitmap performance with Roaring bitmaps", Software: Practice and Experience 46(5): 709–719, 2016. DOI 10.1002/spe.2325, arXiv:1402.6407。
- **構造**: 32 bit 整数を上位 16 bit でチャンクに分け、下位 16 bit をコンテナに入れる。4096 個以下は整列配列（≤ 16 bit/整数）、超えたら 2^16 bit のビットマップ（約 8 kB）。コンテナごとの計数の和が基数。
- **性質**: 近似ではなく厳密。挿入・削除・所属判定が厳密（構造からの推論）。和（OR）・積（AND）を実装・計測（§4, §5）。差は本文から未確認。
- **位置づけ**: 確率的スケッチとの違いは「サイズがデータ量に比例して増える代わりに誤差ゼロ」。値域が整数 ID に限られる場合の厳密な代替。

---

## 9. ハッシュ関数とスケッチ間のマージ互換性

ハッシュに依存するスケッチ（HLL/HLL++/CPC/Theta/Tuple/MinHash/Bloom 系/Count-Min/Count Sketch）は、**同じハッシュ関数・同じシード・同じ入力の正規化（値をどのバイト列にしてからハッシュするか）**でなければ、レジスタやハッシュ値に「元の値との 1:1 対応」が成り立たず、マージや集合演算の結果は意味を失う。HLL 系はさらに**同じ精度**（違う場合は低い方に落とす）が要る。分位点スケッチ（KLL/REQ/GK/q-digest/t-digest/DDSketch/HDR）は値そのものを扱うのでハッシュは関係しないが、パラメータ（DDSketch の α、HDR の範囲と桁数）の一致が要る。

| 実装 | ハッシュ | シード／定数 | 出典 |
|---|---|---|---|
| Apache DataSketches（HLL, CPC, Theta, Tuple） | MurmurHash3 128 bit | 既定 9001（DEFAULT_UPDATE_SEED） | ds-java@b902385:src/main/java/org/apache/datasketches/common/Util.java:91-110、hash/UpdateHash.java:30,54 |
| Redis HyperLogLog | MurmurHash64A（64 bit） | 0xadc83b19、P = 14（16384 レジスタ）、6 bit レジスタ | redis@41eb2cb:src/hyperloglog.c:194-199, 413, 480 |
| postgresql-hll（Citus） | MurmurHash3_x64_128 | 既定 0（SQL 関数の第 2 引数で変更可） | postgresql-hll@f547241:src/hll.c:3005、update/hll--2.10.sql:315 |
| ZetaSketch（Google、BigQuery 等の HLL++ 系） | Guava fingerprint2011（64 bit） | シードなし。既定精度 15、疎精度 = 精度 + 5 | zetasketch@d098c49:java/com/google/zetasketch/internal/hash/Hash.java:17-50、HyperLogLogPlusPlus.java:61,74 |

要点（それぞれ出典付き）:

- **DataSketches のシード 9001**: 早期の実験で選んだ素数で、特別な優位性は証明できない、と注記。「2 つのスケッチで集合演算をするにはハッシュ関数とシードが同一であることが決定的に重要」「蓄積したスケッチの履歴ができたら、それに縛られる」と明記（Util.java:91-101）。HLL の update も Theta の builder も CPC もこの既定シードを使う（hll/BaseHllSketch.java:305、theta/UpdatableThetaSketchBuilder.java:80、cpc/CpcSketch.java:91）。Theta は直列化イメージにシードの 16 bit ハッシュを持ち、表示もする（theta/ThetaSketch.java:498-523）。シード不一致の検出に使えるはず（推論）。ライブラリには XxHash64 もある（hash/XxHash64.java）が、上記スケッチの既定は MurmurHash3。
- **DataSketches の言語間互換**: 直列化レイアウトは言語非依存で、ある言語で直列化して別の言語で復元するのが目標。リトルエンディアン整数・IEEE-754・UTF-8。版は preamble の SerVer で管理し、新しい版は 2012 年以来の古い SerVer を読める（https://datasketches.apache.org/docs/Architecture/LargeScale.html ）。C++ で作ったスケッチを Java に送ってマージできる例（https://datasketches.apache.org/docs/Architecture/KeyFeatures.html ）。HLL と Theta は混ぜてマージできない（https://datasketches.apache.org/docs/HLL/HllSketches.html ）。
- **正規化の違いで別の値になる**: postgresql-hll は hll_hash_integer と hll_hash_bigint などで `sizeof(key)` のバイト列をハッシュするので、同じ数値でも型が違えば別のハッシュになる（hll.c:2995-3069 の各関数が `MurmurHash3_x64_128(&key, sizeof(key), seed, out)`）。README も「同じ hll への入力はシードを一定に、和を取るなら同じシードで」と書く（README.md:497）。DataSketches も long、String（UTF-8）、byte[] で別々にハッシュする（UpdateHash.java:54, 74, 84）。
- **結論（推論）**: 上の 4 実装は互いにハッシュが違うので、HLL のレジスタ配列は相互にマージできない。他システムのスケッチを取り込むには、そのシステムのハッシュ・シード・正規化・精度・レジスタ符号化をそのまま再現する必要がある。DataSketches 形式を採れば Java/C++/Python 等の DataSketches 実装とはバイナリ互換になる（上記文書）。

---

## 10. 要約

1. 異なり数は HLL（1.04/√m、レジスタ max で無損失マージ）が基本形で、HLL++ は 64 bit ハッシュ・経験的バイアス補正・疎表現で小基数を改善、Ertl の推定量は状態を変えずに補正表を不要にし 2 スケッチの積・差の最尤推定も出す。CPC は同精度で HLL より約 40% 小さいが、マージ後は HIP が使えず ICON の誤差になる。
2. 積・差まで要るなら Theta（不偏、RSE < 1/√(k−1)）。ただし積・差の誤差は「√(和/積) × RSE」で悪化し、4M と 4K の積では k = 4096 でも約 50%。
3. 分位点は「何に対する誤差か」で分かれる: KLL・GK・q-digest は順位の加法誤差、REQ は順位の乗法誤差、DDSketch・UDDSketch・HDR は値の相対誤差、t-digest は形式保証なし。
4. 完全マージ可能なのは KLL（Thm 1 版）・REQ・DDSketch・q-digest・MG/Space-Saving・Theta・HLL など。GK は一方向のみ、t-digest は順序依存で単一と同一にならない。
5. 削除できるのは Count-Min/Count Sketch（線形）・Counting Bloom・Cuckoo・HDR（subtract）・Roaring（厳密）くらいで、HLL 系・分位点スケッチ・静的フィルタ（XOR/binary fuse/Ribbon）は不可。
6. ハッシュ依存のスケッチは同じハッシュ・シード・入力正規化・精度でないとマージできず、DataSketches（MurmurHash3 128, seed 9001）、Redis（MurmurHash64A, 0xadc83b19）、postgresql-hll（MurmurHash3 x64 128, seed 0）、ZetaSketch（fingerprint2011）は互いに非互換。

## 11. 未確認の項目

- HLL++ の p = 14 以外の線形計数閾値（論文本文になく実装側）。HLL++ 論文の ACM ページ（DOI 先）は取得失敗、Google Research の PDF で確認。
- Ertl 2017 の誤差定数 1.04 の明記、出版先（arXiv のみ確認）。
- LogLog-Beta の式の中身（抄録からは「一つの式・追加補正なし」のみ確認）。
- Theta 論文の ICDT 2016 掲載と DOI。Theta・Tuple の削除可否。
- KMV（Bar-Yossef et al. 2002）原論文の誤差・空間の式（本文未読）と頁。
- KLL の FOCS 2016 掲載と DOI。REQ の既定 k。
- q-digest の SenSys 2004 掲載と DOI。
- UDDSketch の IEEE Access の巻・頁（DOI は DOAJ メタデータからの推定）、マージ条件。DDSketch の削除可否。
- Space-Saving の会議版 LNCS 番号・頁。Misra-Gries 論文の閾値表記（抽出テキストが崩れていた）と誤差上界の明記。
- MinHash 論文の会議名・DOI（PDF に会議行なし）。b-bit MinHash の DOI と終頁、マージ可否。
- Counting Bloom の DOI（10.1109/90.851975）。Cuckoo filter のマージ。
- Bloom の OR による和、MinHash・Count-Min のマージ則は原論文に明記がなく推論。
- Vitter 1985 での Algorithm R の扱い。Reservoir の合成則（DataSketches の重みの式）。
- Roaring の差集合演算の記述。
- Mergeable Summaries の PODS 2012 版 DOI。
