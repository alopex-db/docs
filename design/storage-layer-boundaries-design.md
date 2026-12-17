# ストレージ層の境界設計 (Storage Layer Boundaries)

> Status: **Draft r12 (設計提案)** / 2026-12-17
> 対象: alopex-core / alopex-sql / alopex-embedded / alopex-server / alopex-py（Alopex DB v0.9.0）
> 起点: [alopex#920](https://github.com/alopex-db/alopex/issues/920)（読み書き経路と用途別ストレージ配置の最適化）と[そのレビュー](https://github.com/alopex-db/alopex/issues/920#issuecomment-7719794003)
> 改訂: r1〜r10 の経緯は §0 と §11 にまとめた。r10 で、DB をどの時点でも `X.alopex` 1 つにし、表もジャーナル（WAL）もその中のブロックに書く形にした（§0.2）。r11 は、旧形式のデータを書き直さずにその場で使い続け、運転しながら新しい配置へ移す形に変えた（§0.3）。旧形式の単一ファイルにある表は、そのまま新しい `X.alopex` の表になる。r12 は r11 のレビュー（29 件）を 6 つの原因に分けて直した（§0.4）。永続化の規則は F1〜F8 と O1〜O10 の 18 個で、同じ名前の規則を持つ TLA+ のモデルを alopex の `formal/` に置き、版を固定した TLC で検査した（§3.3、§5、§13.6）
> 関連: [alopex-db-design-spec.md §3.1 / §3.2](../concepts/alopex-db-design-spec.md),
> [file-format-comparison.md「Alopex 単一最終ファイル方針」](../tech/file-format-comparison.md),
> [単一 `.alopex` ファイルへの収束（v0.8.8）](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/docs/single-file-convergence.md),
> [v0.9.0 ロードマップ](../roadmap/alopex-milestones.md)

## 0. この文書の位置づけ

#920 は、読み書きのすべての経路と、用途別のストレージ配置（点検索、範囲走査、列検索、全文検索、ベクトル検索、大きなトランザクション、一括投入）を高速化する変更である。その実装に対するレビューでは、マージ不可の不具合が 5 件再現された。いずれも個別の実装ミスではなく、**どのレイヤーが何を保証するかが決まっていない**ために、複数の場所が同じ事実を別々に決めていたことが原因である。

本文書は永続化層から公開面までを 7 つのレイヤーに分け、各レイヤーが所有するもの、そのレイヤーだけが保証する不変条件、レイヤー間で受け渡すものを定める。目標は次の 3 点である。

1. すべての経路と用途で速く、かつ正しさを構造で保証する。レビューの不具合は「見つけて直す」のではなく、本書の規則によって起こり得ない状態にする（§11）。
2. 旧版（v0.8.17 以前の公開版）で保存されたデータを読めること、そのデータを新しい配置へ置き換えられること。依頼者の要件は次のとおりである（2026-12-14、2026-12-16 の依頼者の言葉）。「旧バージョンで保存されている互換性を保つこと、そのレイアウトで読み込みはできること、新しいレイアウトにスムーズに置換できる事」「プロセスが生きている間の、一時ファイルやキャッシュを認めると言っています。プロセス終了後に単一ファイルである要件は変えていません」。
3. v0.9 のクラスタ基盤（Multi-Raft の Range 配置 [alopex-db/alopex#440](https://github.com/alopex-db/alopex/issues/440)、分散 Changefeed [#441](https://github.com/alopex-db/alopex/issues/441)、ノード間の協調 [#187](https://github.com/alopex-db/alopex/issues/187)、分散の可視性と再試行 [#274](https://github.com/alopex-db/alopex/issues/274) / [#275](https://github.com/alopex-db/alopex/issues/275)）が、作り直しなしに載る土台とする。クラスタの実装そのものは本書の範囲外で、受け渡す境界だけを予約する（§6.4）。

### 0.1 r1〜r10 の経緯

| 版 | 受けたレビュー | 件数 | 主な変更 |
|---|---|---|---|
| r2 | r1 の設計レビュー | 17 | 論理変更と物理変更の確定点を分け、保持の契約と単一ファイルの正本を決めた |
| r3 | r2 の再レビュー | 12 | ファイルの状態分類、物理状態と論理履歴の分離、保持者ごとの解除の権限 |
| r4 | r3 の再レビュー | 11 | 変更ごとに確定する記録（原子単位）と、I/O 操作ごとの停止点の表 |
| r5 | r4 の再レビュー | 13 | 版の直列路、依存の前の耐久化、小さな状態モデル |
| r6 | r5 の再レビュー | 15 | 耐久化は書いて作る、由来の証拠、版の自己完結、結果の三分類 |
| r7 | r6 の再レビュー | 20 | 手本の手順を採り、差分だけを独自に決める |
| r8 | r7 の再レビュー | 18 | 手本の写し損ねを直し、差分の穴を塞ぐ |
| r9 | r8 の再レビュー | 20 | 削除の権限を根のロックに入れ、WAL の末尾の判定を 1 つにする |
| r10 | （r9 はレビューに出していない） | — | 単一ファイルの要件を読み直し、DB を常に `X.alopex` 1 つにする。規則を TLA+ で検査する（§0.2、§11.6） |
| r11 | （r10 はレビューに出していない） | — | 旧形式を書き直さずにその場で採り、運転しながら移す。旧版のバイナリと同時に動かない（§0.3、§11.7） |
| r12 | r11 の設計書と検査モデルのレビュー | 21 + 8 | 移行の確定点を v0.8.17 自身のサイドカーの退役に置く。開くときに先に同期する。取り込み表の保持と時刻。チェックポイントの中身。破損の単位（本版。§0.4、§11.8） |

各版で閉じた指摘の対応表は、この PR のコミット履歴の §11 にある。r9 の本文はコミット `3e26452`、r10 の本文はコミット `6ca8c3c` にある。

### 0.2 r10 で構造を変えた理由

r1〜r9 の指摘のうち、Blocker と High の 3 分の 1 以上は、自分で作った「閉じるときに単一ファイルへまとめる」部分（作業領域、close での書き出し、退役名、根のロック、export、旧形式の取り込み）に集まった。往復のたびに規則が増え、指摘は減らなかった。原因は、要件を読み違えたまま構造を決めたことである。依頼者の要件は「プロセスが終わった後は単一ファイル。生きている間は一時ファイルやキャッシュを認める」で、r9 はこれを「運転中はディレクトリ形式の DB を正本にし、close で単一ファイルに書き出す」と組み立てた。この形では、異常終了の後に作業領域が残り、「プロセス終了後は単一ファイル」を満たさない。それを補うために、根の規則、退役名、`closed_run_id` の照合が要った。

r10 は、同じ問題を解いた実装の形をそのまま採る。SQLite の LSM1 拡張は、1 つのデータファイルの中に固定長のブロックで木を置き、2 つのメタページにチェックポイントを交互に書く（§3.6.1）。本書はこの形を採り、表とジャーナルの両方を `X.alopex` の中のブロックに置く。キャッシュは、メモリか、作った直後に名前を消した一時ファイルに置くので、プロセスがどう終わっても OS が回収する。この結果、ディスクの上の名前は、旧形式を取り込む 1 回の間を除き、常に `X.alopex` だけになる（§3.3）。

独自に決めるのは、要件が手本と違う形を求める 3 か所だけである（§3.6.2）。D1 はジャーナルをファイルの中に置くこと（LSM1 はジャーナルを別のファイルに置き、異常終了の後に残る）。D2 は旧形式の取り込み。D3 は取り込みの確定点を commit 記録に置くこと（r9 から変えない）。

r10 では、規則を設計の段階で検査する。永続化の規則 F1〜F8（§5）と開く手順の規則 O1〜O6（§3.3、§5.7）を、同じ名前で TLA+ のモデルに書き、alopex リポジトリの `formal/` に置いた。電源断で同期していない書き込みが残る・消える・途中で切れる、のすべての組み合わせを探索し、規則を 1 つずつ外すと反例が出ることも確かめた（§13.6）。r9 まで docs リポジトリに置いていた Python の状態モデル（`scripts/verification/`）は削除した。

この節は r10 の時点の説明である。旧形式の扱い、差分の数、開く手順の規則は r11 で改めた（§0.3）。

### 0.3 r11 で変えた理由

r10 は、旧形式のデータを、最初に書き込み用に開いたときに 1 回で全部読み、新しい形式に書き直していた。依頼者から、巨大なデータのときを考えているか、参考プロジェクトの DuckDB と Polars が対象にする大きさを考えているかを問われた（2026-12-17）。考えていなかった。AlopexDB の対象は、Embedded で約 100 GB、Single-Node で約 1 TB、クラスタで数十 TB 以上で、どれも同じ `.alopex` の形式を使う（docs-internal の `concepts/core-concepts.md`）。r10 の形では、1 TB の DB の最初の書き込み用の open が、1 TB を読んで 1 TB を書くまで終わらず、その間 DB は使えず、空き容量も同じだけ要る。

実運用で使われている実装は、形式を変えるときに古いデータを書き直さない。

- DuckDB は、古い版の保存形式のファイルをその場で読む。形式の版を上げるときは、データのブロックを同期してから、ファイルの先頭のヘッダーだけを書き直す（S12）。
- RocksDB は、新しい表の形式を新しく書く表にだけ使い、既存の表は表ごとの版を読んでそのまま読む。古い表は Compaction で書き直されていく（S13）。
- SQLite は、ファイルの一部をその場で書き換えるとき、元の内容を巻き戻し用のジャーナルに先に書いて同期し、ジャーナルを消すことを確定点にする。途中で止まれば、次に開いたプロセスがジャーナルから元に戻す（S11）。
- Polars は永続的な DB の形式を持たないので、この点で採るものはない。

調べ直す中で、r10 の事実の誤りも 2 つ見つけた。1 つは、表を lsm-tree の SST としていたことである。alopex は lsm-tree に依存しておらず、表は alopex 自身の SSTable の形式である。v0.8.17 の単一ファイルは、その SSTable のバイト列を圧縮せずにセクションとして持つ（[`container.rs` L17–L21](https://github.com/alopex-db/alopex/blob/62e890258a775a33f1e7d1fb823a6ac621938a88/crates/alopex-core/src/lsm/container.rs#L17-L21)）。つまり旧形式の表は、ファイルの中の位置と長さを知れば、そのまま表として読める（#920 の `perf/920-read-opt` もこの読み方をしている。§3.6.1 S8）。もう 1 つは、r10 のロックが、同時に起動した v0.8.17 のプロセスを締め出さないことである。v0.8.17 は `X.alopex.lock` だけをロックし（[`lock.rs` L24](https://github.com/alopex-db/alopex/blob/62e890258a775a33f1e7d1fb823a6ac621938a88/crates/alopex-core/src/lsm/lock.rs#L24)）、`X.alopex` はロックしない。

r11 は次のように変える（§3.3、§5.7）。

- **旧形式の単一ファイルは、その場で新しい形式にする（O4）。** 表は動かさない。元のファイルの終わりの後ろにチェックポイントの枠と最初のチェックポイントを足し、先頭の 64 バイトのヘッダーを書き直す。その間は SQLite と同じ巻き戻し用のジャーナルで守る。書く量はメタデータだけで、表の数に比例し、データ量には比例しない。
- **旧形式の表は、運転しながら移す。** 旧形式の表はそのまま新しい版の表として読み、Compaction が新しい配置の表に書き直していく（RocksDB と同じ。§5.7、§12）。
- **旧版のバイナリと同時に動かない（O9、O8）。** 旧形式の名前が残っている間は、v0.8.17 と同じ `X.alopex.lock` もロックする。新しい形式になった後はこのファイルを消し、プロセスの終了後に残る名前を `X.alopex` だけにする。
- コンテナを持たない旧形式（ディレクトリだけのもの）は、表が別々のファイルにあるので、1 回だけ `X.alopex` に写す（O6）。

r11 でも、規則は TLA+ のモデル（FM-STORAGE-002）で検査した。モデルは r11 を書く途中で 4 つの穴を見つけ、それぞれを規則にした（§11.7）。

### 0.4 r12 で変えた理由

r11 は、設計書（PR #60）と検査モデル（alopex-db/alopex#1021）の両方で不可だった。設計書は Blocker 5、High 13、Medium 2、Low 1、モデルは Blocker 2、High 3、Medium 3 である。レビューアは、v0.8.17 が新しい形式への切り替えの後にも書けること（16 状態）と、強制終了の後の回復の途中で電源が落ちると応答済みの行が消えること（14 状態）を、モデルで再現した。

29 件は、次の 6 つの原因にまとまる。どれも、1 つの事実を 1 つの場所が決めていなかったことによる。r12 は、原因ごとに決める場所を 1 つにし、その場所の規則を手本の実装に合わせて直した。各指摘との対応は §11.8 にある。

| # | 原因 | 決める場所 | r12 の規則 | 手本 |
|---|---|---|---|---|
| R1 | 旧形式と新しい形式のどちらが正本か、旧版をいつ締め出すかを、確定点とは別に決めていた | 移行の確定点（O4、O6） | 稼働中のサイドカーがあるときの確定点は、v0.8.17 自身がサイドカーを退役させる点（`lsm.wal` の削除と `X.alopex.d/` の同期）にする。それより後は、v0.8.17 は稼働中のサイドカーを見ず、新しい形式のヘッダーで止まる。単一ファイルをその場で採る場合と写す場合を、同じジャーナルの手順にする | v0.8.17 の `prune_sidecar`（S18） |
| R2 | ジャーナルがどのファイルのものかを inode 番号だけで決めていた | O7 | inode 番号と、旧形式のセクションの一覧と footer のバイト列（各セクションの CRC32 と footer の CRC を含む）で照合する。ジャーナルが読めない（I/O エラー）ときは、open を失敗させて何も消さない | SQLite の hot journal（S11）、v0.8.17 のセクションの一覧（S8） |
| R3 | 開く手順が、ページキャッシュにあるだけの内容を、媒体にあるものとして使っていた。F5 の保持者に、まだチェックポイントにない取り込み表が入っていなかった | F8、O10、F5 | 書き込み用の open は、読む前に `X.alopex`、`X.alopex.d/`、親ディレクトリを同期する。取り込み表は、その commit 記録がどれかの版のジャーナルにある間、保持する | PostgreSQL の起動時の同期（S14） |
| R4 | チェックポイントが、回復に要るものをすべて持っていなかった | チェックポイント（§5.1） | 表ごとの取り込みの時刻、最後の commit の時刻を持つ。チェックポイントは固定の大きさの根と、ブロックに置く可変長の本体に分ける。旧形式の表は、v0.8.17 が記録したセクションの CRC をそのまま持つ | RocksDB の表ごとの seqno（S17）、DuckDB の meta_block（S16） |
| R5 | 破損の単位を 1 ブロックとしていた | F1、O4 | ジャーナルは先頭のセクタの単位全体を退避する。同期する記録のまとまりは、セクタの境界で終える | SQLite（S15） |
| R6 | 「プロセス終了後は単一ファイル」が、どの終わり方のどの名前に及ぶかを決めていなかった | §3.3、C1、O8 | 名前のないキャッシュは `O_TMPFILE` だけで作り、使えなければメモリにするかキャッシュを使わない。close が約束する範囲と、旧版が作る名前を分ける。移行の途中で止まった後に残る名前は、依頼者の判断事項として §14 に挙げる | SQLite の hot journal |

モデルも、レビューの指摘どおりに細かくした（§13.6）。強制終了と電源断を分け、rename と親ディレクトリの同期を別の手順にし、旧版の動作を v0.8.17 のコードの手順に分け、inode 番号の再利用を入れ、取り込みを入れた。r12 を書く途中で、モデルは次の穴を見つけた（§11.8）。

- コピーの途中で止まった後、次の open がページキャッシュで `lsm.wal` がないのを見て確定済みと判断し、ジャーナルを消す。その後の電源断で `lsm.wal` だけが戻ると、新しい形式の `X.alopex` の横に、説明のない稼働中の WAL が残り、その DB は開けなくなる。開くときに先に同期する規則（O10）を足した。
- 取り込み表をすぐ表の一覧に入れると、それより前の commit がジャーナルで失われたまま、後の取り込みだけがチェックポイントに残る（commit の順の前半でなくなる）。取り込み表は次の Flush で表の一覧に入れる（§5.3）。
- close の途中で旧版が起動すると、旧版のロックファイルが残る。close が約束する範囲を直した（O8）。
- 旧形式を採った後の片付け（O4 手順 7）で親ディレクトリを同期する前に電源が落ちると、前に中断したコピーの `X.alopex.new` が戻り、閉じた後も残る。r12 の途中で、開くときに前の残りを消す規則（r11 の O5）を一度外していたが、この経路があるので戻した（O5。`keep_leftover` の反例）。
- モデルの回復が、取り込み表の行を写して戻していた。§5.3 の「表を写さずに戻す」と違うので、表を戻すように直し、開くときのチェックポイントは Flush 前の取り込み表が残っていないことを条件にした。

## 1. 現状 (As-Is) — 事実

確認基点: `77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721`（`perf/920-read-opt`）。

| 領域 | 現行実装 | 問題 |
|---|---|---|
| 有効ファイル集合 | 決める材料が複数ある: [`load_sstable_levels`](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/crates/alopex-core/src/lsm/mod.rs#L2593-L2671) によるサイドカー `sst/` の列挙、[`compact.rs:41`](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/crates/alopex-core/src/lsm/compact.rs#L41) の `compaction.obsolete` 記録（ALXOBS01）、[`container.rs:654`](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/crates/alopex-core/src/lsm/container.rs#L654) の embedded fence。コンテナの [`table_levels`](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/crates/alopex-core/src/lsm/container.rs#L219-L229) はファイル ID からレベルへの配置情報で、単独では集合を決めない | Compaction の出力が正式名で先に存在し、廃棄記録の書き込みに失敗すると「記録されていない有効ファイル」になる |
| 読めないファイル | コンテナに埋め込まれた SSTable は `open_at` のエラーを伝播する。サイドカーの `.sst` だけは `open_checked` の失敗を [`Skipping unreadable SSTable`](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/crates/alopex-core/src/lsm/mod.rs#L2642) と警告して読み飛ばす。起動中は開いたリーダーを上限なしの `Vec` に順に保持する（[`mod.rs:192`](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/crates/alopex-core/src/lsm/mod.rs#L192) の 256 は運転中のリーダーキャッシュの上限で、この `Vec` の上限ではない） | 有効集合が「開けたファイル」に縮む。起動時のファイル記述子が上限なしに増える |
| 名前の公開 | [`replace_file`](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/crates/alopex-core/src/storage/publication.rs#L32-L46) は Windows 以外では `rename` を返すだけで、親ディレクトリを同期しない | 公開した名前の耐久化を誰が保証するかが決まっていない |
| Compaction の削除マーカー | [`compact.rs:327-347`](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/crates/alopex-core/src/lsm/compact.rs#L327-L347) は入力以外の全レベルのキー範囲を検査し、重なるキーの削除マーカーを残す | 正しい条件だが、計画時の版と確定時の版が同じことは検証していない |
| カタログ | [`lib.rs:251`](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/crates/alopex-embedded/src/lib.rs#L251) の `PersistentCatalog` を一度読み込んで全トランザクションで共有。未確定 DDL は [`persistent.rs:1014`](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/crates/alopex-sql/src/catalog/persistent.rs#L1014) の `CatalogOverlay` | 表定義と行配置が、トランザクションの読み取り点と無関係に最新へ切り替わる |
| 行配置 | [`table.rs:305`](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/crates/alopex-sql/src/catalog/table.rs#L305) の表プロパティ `alopex.row_key_layout` と移行カーソル。移行は同じ `table_id` の中で行キーを付け替え、[`row_key_migration.rs`](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/crates/alopex-sql/src/executor/dml/row_key_migration.rs#L209-L252) が付け替えの連鎖と循環を明示的に処理している | 新旧の配置が同じ物理キー空間を共有するため、連鎖の処理が必要になり、旧世代の読み手と衝突する |
| キー変換 | [`flip_row_key_sign:436`](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/crates/alopex-sql/src/catalog/table.rs#L436) の呼び出しが [`lib.rs:235`](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/crates/alopex-embedded/src/lib.rs#L235)、[`lib.rs:1501`](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/crates/alopex-embedded/src/lib.rs#L1501)、[`hnsw.rs:149`](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/crates/alopex-server/src/http/hnsw.rs#L149) に分散 | 同じ行が呼び出し元によって別の物理キーになる |
| 派生キャッシュ | [`lib.rs:254`](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/crates/alopex-embedded/src/lib.rs#L254) 〜 [`lib.rs:276`](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/crates/alopex-embedded/src/lib.rs#L276) の `hnsw_cache_epoch`、`hnsw_cache_gate`、`table_info_cache_epoch` をその場ごとに無効化 | キャッシュにどの世代のものかという識別がない |
| 移行と保守 | [`lib.rs:1053-1068`](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/crates/alopex-embedded/src/lib.rs#L1053-L1068) で flush / close から移行を 100 ms の枠で呼び、最後に同期で `compact_all` | 行配置の移行と LSM の保守が同じ処理に同居し、Compaction の失敗が記録されない |
| 読み取り時刻と下限 | [`SnapshotRegistry`](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/crates/alopex-core/src/lsm/snapshot.rs#L18-L80) は時刻の採番と登録を一つのロックで行い、`SnapshotPin` の Drop で解除する。読み手がいなければ watermark は現在時刻 | 時刻の pin と、読む MemTable・版の組の取得が別の操作。読み手以外（Changefeed、未解決の分散トランザクション）は下限を持てない |

すでにあり、本設計でそのまま使うもの:

- `SnapshotRegistry` と `SnapshotPin`（mini-lsm の Watermark を移植）。§6.2 で版の組と一緒に取得する形に包む。
- [`CanonicalRowKey`](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/crates/alopex-core/src/row_key_range.rs#L39): 行キーの物理形式 `0x01 | table_id (u32 BE) | handle (u64 BE)`。r2 では `table_id` の位置に物理 ID を置く（§8.1）。形式のバイト列は変えない。
- 旧形式の単一ファイル（`AlopexFileWriter` / `AlopexFileReader`、セクション、footer）。r11 では旧形式の読み手としてだけ使い、旧形式を採るとき（§5.7）にセクションの一覧とメタデータを読む。表のセクションは、その場で新しい形式の表になる。新しい形式は §5.1 のブロックの並びである。
- `TableLocation::Embedded` と `open_at`（[`sstable.rs` L840](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/crates/alopex-core/src/lsm/sstable.rs#L840)、[L1117](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/crates/alopex-core/src/lsm/sstable.rs#L1117)）。単一ファイルの中の表を、位置と長さで、その場で読む。§5.6 のリーダーはこの読み方を使う。

## 2. 設計原則

| 原則 | 内容 |
|---|---|
| **確定点は 1 つ** | 論理的な内容（行、カタログ、索引、ジョブ状態、取り込んだファイル）の可視性は L2 の commit 記録だけが決める。L1 のチェックポイントは論理内容を変えない物理変更（Flush、Compaction、回収）だけを確定する |
| **物理変更は内容を変えない** | 物理変更は、保持すべきどの時刻で読んでも結果を変えてはならない。変えうる操作は物理変更ではなく、論理的な変更として L2 を通す |
| **事実の持ち主は 1 つ** | ある事実を決める場所はレイヤーごとに 1 か所だけ。他のレイヤーは参照するだけで、推定や補正をしない |
| **保持は契約** | 古い版を回収してよい下限は、保持者の登録から L2 が一か所で計算する。回収する側は数値を受け取るだけで、理由を推定しない |
| **読み手は組で固定する** | 読み手は読み取り時刻・MemTable・版・スキーマを一つの操作でまとめて取得し、最後の利用者まで保持する |
| **失敗はデータ欠落にしない** | 読めない表、書けない記録、状態が不明な同期は、成功扱いで続行せずエラーにする。再試行できる失敗は競合として返す |
| **下位は上位に依存しない** | 依存は上位から下位への一方向。上位から下位へは要求と数値（下限、ヒント）だけを渡す |
| **消すのは持ち主の同意の後** | ブロック、ジャーナル、旧版、差分は、「まだ要る」と表明する持ち主がすべて外れたときだけ再利用するか消す。ジャーナルのブロックは、Flush とチェックポイントの後にだけ再利用する（§3.4、F5） |
| **許可は受け取った証拠で** | 次の処理を許可する層は、前提となる事実（耐久化、適用済みの位置、所有権、回収した境界）を、その事実を持つ層から証拠として受け取って照合する。現在の状態から推定しない（§3.4） |
| **確定は 1 つの記録で** | 1 つの変更が確定する記録は 1 つだけで、部分的に書かれた記録は捨てるか完了させる。前提は記録より前に耐久化し、残りの作業は記録の後に冪等に行う（§3.5） |
| **手本に従う** | ファイルの形、チェックポイント、ブロックの再利用は SQLite の LSM1 拡張、途中で止まった書き換えの巻き戻しは SQLite のジャーナル、形式を変えるときの古いデータの扱いは DuckDB と RocksDB、回復の Flush と取り込みは RocksDB の、実運用で使われている手順をそのまま採る。手本と違う手順は要件が求める差分だけにし、差分ごとに理由と保つ不変条件を書く（§3.6） |
| **正本は常に 1 つ** | DB の正本は、運転中もプロセスの終了後も `X.alopex` だけである。キャッシュと一時ファイルは名前を持たない（§3.3 C1）。旧形式を採る間だけ、確定点（ジャーナルの削除、またはディレクトリの写しの rename）の前は旧形式、後は新しい形式の `X.alopex` が正本になる |
| **設計の段階で検査する** | 並行と障害の下で成り立つべき規則は、実装の前に TLA+ のモデルに書き、規則を外すと反例が出ることまで確かめる（§13.6） |
| **最適化はレイヤーの内側** | 用途別の配置やキャッシュは、そのデータを所有するレイヤーの内側で行い、外向きの契約は変えない |

## 3. 中心となる決定

### 3.1 確定点を 1 つにする

ストレージに起きる変更を 2 種類に分け、それぞれの確定点を 1 つに決める。

| 種類 | 例 | 確定点 | 確定するもの |
|---|---|---|---|
| 論理変更 | DML、DDL、移行のバックフィル、索引の更新、ジョブ状態の更新、一括投入した表・列セグメント・overflow の公開 | L2 の commit 記録（WAL に同期した 1 レコード） | `commit_ts` と、その時刻で見えるようになる内容の全部 |
| 物理変更 | MemTable の Flush、Compaction、旧ファイル・旧物理 ID の回収 | L1 のチェックポイント（表を同期した後の、チェックポイントの枠の同期。§5.2 F6） | どのファイルがどのレベルに有効か。論理内容は変えない |

この分け方から次が導かれる。

- **論理変更に属するファイルは、commit 記録が確定するまで版に入らない。** 一括投入の整列済み SSTable、列セグメント、overflow は、`X.alopex` の空きのブロックに書いて同期しておく（`pending_outputs` で守られ、版にないので見えない）。L1 はその証拠 `IngestReady` を L2 に渡し、L2 は証拠なしに commit 記録を書かない。commit 記録は `FileIngest`（ブロック、種類、キー範囲）を含み、L1 の版に表を入れるのは commit 記録の同期後に commit パイプラインの中で行い、表の一覧に移すのは次の Flush である（§5.3、§6.1）。commit 記録に参照された表は、その記録がどれかの版のジャーナルにある間は守られ、commit 記録に参照されない表はどの版にも載らないので空きに戻る（F5、§5.3）。
- **論理変更の差分は、commit 記録と同じ確定点で論理差分ログに残る。** Changefeed（#507 / #508）が再生する差分はジャーナルから後で作るのではなく、上位レイヤーが commit 要求に添え、L2 が commit 記録と同じ確定点で KV の論理差分ログに書く。ジャーナルのブロックを再利用しても差分の履歴は失われない（§6.5）。
- **スキーマ世代の検証と commit は同じ直列化点で行う。** 世代を KV のキーとして持ち、DML が依存した表の世代キーを読み取り集合に入れる。DDL は世代キーを書く。通常の書き込み競合の検出がそのまま世代の不一致を検出する（§7.3）。
- **行配置の移行は、新しい物理 ID への論理変更として行う。** 新旧の配置は別の物理キー空間を持ち、旧世代の読み手が見るキーを新世代の書き込みが上書きすることはない（§8.1、§10.1）。
- **移行の各段階はスキーマ世代として確定する。** 旧形式の書き手を止める時点、二重書きの開始、切り替えは、すべて世代の commit で、古い世代で始めた書き手は commit 時に競合になる（§10.1）。

### 3.2 保持の契約

保持には、保持するものが 3 種類ある。

| 保持の対象 | 内容 | 回収する者 |
|---|---|---|
| MVCC 版 | ある時刻で読める行の版（削除マーカー、上書きされた値、旧物理 ID のデータ） | L1（Compaction）、L6（旧物理 ID の回収を依頼） |
| 論理差分ログ | commit ごとの論理差分（§6.5） | L2 |
| 適用位置と journal | Range の `(epoch, applied_index)` と、その後の適用列 | v0.9 のクラスタ層（本書は位置の記録だけ） |

L2 は種類ごとに回収してよい下限を計算する。下限の計算は共通の `RetentionRegistry` が行い、保持者の登録・解除は種別ごとの契約に従う。

```text
mvcc_floor      = min( 公開済み時刻, 読み取りの pin, MVCC 版を保持する永続的な保持者 )
changelog_floor = min( 公開済み時刻, 論理差分ログを保持する永続的な保持者 )
gc_safe_point   = これまでに回収を許可した mvcc_floor の最大値（永続化し、単調にしか進まない）
changelog_gc_floor = これまでに回収を許可した changelog_floor の最大値（差分を削除する commit と同じ commit で永続化し、単調にしか進まない）
```

| 保持者 | 保持するもの | 解除できる者 | 解除に必要な証拠 | 保持の上限を超えたとき |
|---|---|---|---|---|
| 読み取りの pin | MVCC 版 | `ReadView` の Drop だけ | なし（揮発） | 上限なし |
| Changefeed（#508 / #441） | 論理差分ログと、その再開に必要な MVCC 版 | Changefeed の所有者 | 所有者が永続化した checkpoint の前進、または gap の記録 | 所有者が gap を永続化してから解除する。gap は購読者への通知で、トランザクションの決定ではない |
| 未解決の分散トランザクション（#187 / #274 / #275） | 開始時刻以降の MVCC 版 | トランザクションの調停者だけ | 永続化された commit / abort の決定、または fencing 済みの abort | **解除しない。** 上限を超えたら警告を出し、新しい書き込みを制限する |
| Range の複製・転送（alopex-db/alopex#440） | MVCC 版と適用位置以降の journal | Range の複製を所有するクラスタ層 | 転送完了、または epoch の変更による配置の削除 | 所有者が転送を中止してから解除する |
| バックアップ | MVCC 版 | バックアップの所有者 | 完了または中止の記録 | 所有者が中止してから解除する |

- 永続的な保持者の登録・前進・解除は、KV の `__retention__/` への書き込みとして commit パイプラインを通す。種別ごとの解除権限は、その書き込みの commit 条件として L2 が検証する。
- **下限は過去に戻らない。** L2 は回収に使う前に `gc_safe_point` を永続化する。`hold(ts)` と `begin_at(read_ts)` は、`gc_safe_point` との比較と登録を同じロックの下で行い、`gc_safe_point` より古い時刻を原子的に拒否する。
- **差分の回収境界も過去に戻らない。** `hold(Changefeed, ts)` は `changelog_gc_floor` との比較と登録を同じロックの下で行い、回収済みの位置を `ChangelogTruncated { available_from }` で拒否する。Changefeed の所有者は、その位置からの欠落を gap として購読者に明示する。MVCC 版と差分は別の下限で回収されるので、`gc_safe_point` との比較を通っても差分が残っているとは限らない。
- **再起動時は、永続的な保持者をすべて復元してから回収を始める。** L1 の保守ワーカーと L6 の回収は、`RetentionRegistry` の復元が終わるまで下限を受け取らない。
- L1 は `gc_safe_point` の数値を受け取って削除マーカーと旧版の除去を判断し（§5.4）、L6 は旧物理 ID の回収時期を判断する（§10.1）。どちらも保持者の中身を知らない。
- 物理変更と移行のバックフィルは論理差分ログに書かない（§6.5）。

### 3.3 正本は常に 1 つ

DB のパスを `X.alopex` とする。新しい形式では、DB はどの時点でも `X.alopex` という 1 つのファイルである。表もジャーナルもチェックポイントも、このファイルの中にある（§5.1）。

| DB の状態 | ディスクの上の名前 |
|---|---|
| 閉じている | `X.alopex` だけ |
| 開いている（読み書き、読み取り専用） | `X.alopex` だけ。キャッシュと経路別の写しは、メモリか、作った直後に名前を消した一時ファイルにある（C1） |
| プロセスが異常終了した後（強制終了、電源断を含む） | `X.alopex` だけ。次の open がファイルの中で回復する（F8） |
| 旧形式を採っている間（最初の書き込み用の open で 1 回だけ） | 旧形式の名前（`X.alopex`、`X.alopex.d/`、`X.alopex.lock`）に加えて、単一ファイルをその場で採るときは巻き戻し用のジャーナル `X.alopex-journal`、ディレクトリだけの旧形式を写すときは作っている `X.alopex.new`（O4、O6） |
| 旧形式を採る途中で異常終了した後 | 上の名前の一部。次の書き込み用の open が、ジャーナルから元に戻すか、確定済みなら残りの手順を終える（O7）。それまでは `X.alopex` だけを写しても DB にならない（§14 の判断事項） |
| 旧版（v0.8.8〜v0.8.17）が新しい形式の DB を開こうとして失敗した後 | `X.alopex` と、旧版が作った `X.alopex.lock` と空の `X.alopex.d/`。旧版は `X.alopex` に何も書かない。次の新しい版の書き込み用の close が消す（O8、§5.7） |

**C1（キャッシュと一時ファイル）。** 運転中に使う一時ファイル、経路別に再配置した写し、キャッシュは、メモリか、名前を持たずに作ったファイル（Linux の `O_TMPFILE`）に置く。名前のないファイルは、プロセスがどう終わっても OS が回収する。`O_TMPFILE` を使えない環境では、名前を付けて作ってから消す方法は採らない。作ってから消すまでの間に止まると名前が残り、消した後も親ディレクトリの同期の前の電源断で名前が戻るからである。その環境では、メモリに置くか、そのキャッシュを使わない。これらは DB の内容の正本ではなく、なくなっても `X.alopex` から作り直せる。ディスクの上に名前を持つ一時的なものは、旧形式を採る間の `X.alopex-journal` と `X.alopex.new` だけである。

**開く手順の規則 O1〜O10。** 開く手順は、どのファイルをロックするか、旧形式をいつ・どう新しい形式にするかだけを決める。ファイルの中の手順は F1〜F8 が決める（§5）。

| # | 規則 | 手本・差分 |
|---|---|---|
| O1 | ロックの対象は `X.alopex`。それがなければ旧形式の `X.alopex.d/` | LSM1 も DB のファイル自体をロックする（§3.6.1 S6） |
| O2 | 書き込み用の open は排他のロック、読み取り専用の open は共有のロックを取る。取れなければ待たずに `Locked` を返す。ロックはファイルの記述に結びつく `flock` で、プロセスが終われば OS が外す | 同上 |
| O3 | ロックを取るたびに、ロックしたファイルが今も O1 の名前のファイルであること（同じ inode か）を確かめる。違えばロックをすべて外し、今の名前のファイルをロックし直す | 旧形式を写す rename と旧版の close で、名前の先が変わるため（D2、D4） |
| O4 | 旧形式の単一ファイル（v0.8.8〜v0.8.17 のコンテナ）は、その場で新しい形式にする。次の順に行う。(0) 巻き戻し用のジャーナル `X.alopex-journal` に、元の長さ L、ヘッダーを含む先頭のセクタの単位全体、ファイルの識別（inode 番号と、L の手前にあるセクションの一覧と footer のバイト列）、稼働中のサイドカーがあるかを書き、ジャーナル自身のチェックサムを付ける。(1) ジャーナルと親ディレクトリを同期する。(2) L をブロックの大きさに切り上げた位置から後ろに、チェックポイントの 2 つの枠と最初のチェックポイントを書く（集合は §5.7）。(3) 先頭のセクタに新しいヘッダーを書く。(4) ファイルを同期する。(5) 稼働中のサイドカーがあれば、`X.alopex.d/lsm.wal` を消して `X.alopex.d/` を同期する。**ここで確定する。**(6) ジャーナルを消す。稼働中のサイドカーがなければ**ここで確定する**（(7) の親ディレクトリの同期で耐久化する）。(7) `X.alopex.d/`、`X.alopex.new`、`X.alopex.tmp` を消し、ロックを持ったまま `X.alopex.lock` の名前を消して、親ディレクトリを同期する。ここから書き込みを始める | SQLite の巻き戻し用のジャーナル（S11）と先頭のセクタの退避（S15）、DuckDB のヘッダーの書き直し（S12）、v0.8.17 のサイドカーの退役（S18）。差分 D2 |
| O5 | 新しい形式のファイルを書き込み用に開いたときは、O10 の後、移行だけが作る名前（`X.alopex.new`）が残っていれば消し、親ディレクトリを同期してから書き込みを始める。このプロセスは新しい形式の `X.alopex` の排他ロックを持つので、移行は動いていない。旧版が作った名前（`lsm.wal` のない `X.alopex.d/`、`X.alopex.lock`）は close（O8）が消す | RocksDB も open の最後にディレクトリ全体を見て、要らないファイルを消す（[`db/db_impl/db_impl_open.cc` L3030–L3032](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl_open.cc#L3030-L3032)）。差分 D4 |
| O6 | コンテナを持たない旧形式（`lsm.wal` を持つ `X.alopex.d/` だけ、または v0.8.7 以前の 0 バイトの印とそのディレクトリ）は、写す。(0) 新しい形式のファイルを `X.alopex.new` に作って同期し、親ディレクトリを同期して、排他でロックする。(1) ジャーナルに「写している」ことを書く。(2) ジャーナルと親ディレクトリを同期する。(3) `X.alopex.new` を `X.alopex` へ rename する。(4) 親ディレクトリを同期する。(5) `X.alopex.d/lsm.wal` を消し、`X.alopex.d/` を同期する。**ここで確定する。**(6) ジャーナルを消す。(7) `X.alopex.d/` と `X.alopex.lock` を消し、親ディレクトリを同期する。ここから書き込みを始める | v0.8.17 のサイドカーの退役（S18）。差分 D2 |
| O7 | 書き込み用の open は、O10 の後に `X.alopex-journal` を見る。(a) ジャーナルを読むこと自体が失敗したら（I/O エラー）、open を失敗させ、何も消さない。(b) チェックサムが合わないジャーナルは、同期し終える前に止まったもので、`X.alopex` はまだ変わっていない。消して親ディレクトリを同期する。(c) 記録した識別が今の `X.alopex` と違うジャーナルは、旧版が `X.alopex` を置き換えた後のもので、消す。(d) 同じファイルのジャーナルで、稼働中のサイドカーがあると記録し、今は `lsm.wal` がなければ、確定済みである。O4 なら手順 (6)、O6 なら手順 (6) から続ける。(e) それ以外の O4 のジャーナルは確定していない。先頭のセクタの単位を書き戻し、ファイルを L に切り詰め、同期してから、ジャーナルを消して親ディレクトリを同期する。(f) それ以外の O6 のジャーナルは確定していない。サイドカーが正本なので、O6 を手順 (0) からやり直す。読み取り専用の open は何も書かず、(d) なら新しい形式として、(e) なら退避した先頭と長さ L を重ねた旧形式として、(f) ならサイドカーを読む | SQLite の hot journal の巻き戻し（S11）。照合とサイドカーによる判定は差分 D2 |
| O8 | close は、MemTable を Flush し、`X.alopex` の中にチェックポイントを書いて同期する（F6）。次に、ファイルが新しい形式で稼働中のサイドカーがなければ、`X.alopex.lock` が残っていれば待たずに排他でロックしてみる。取れたら、`lsm.wal` を持たない `X.alopex.d/` と `X.alopex.lock` の名前を消す。取れなければ（旧版が持っている）、どちらも残す。`X.alopex.lock` がなければ、`lsm.wal` を持たない `X.alopex.d/` を消す。最後に親ディレクトリを同期し、ロックを外す | LSM1 の close（S5）。ロックファイルの扱いは差分 D4 |
| O9 | `X.alopex.lock` があるか、`X.alopex.d/` があるか、ファイルが旧形式である間は、O2 のロックに加えて `X.alopex.lock` を開き（なければ作り）、同じ種類のロックを取ってから、O3 をもう一度行う | v0.8.17 が取るロック（[`lock.rs` L24](https://github.com/alopex-db/alopex/blob/62e890258a775a33f1e7d1fb823a6ac621938a88/crates/alopex-core/src/lsm/lock.rs#L24)）。差分 D4 |
| O10 | 書き込み用の open は、ロックを取って O3、O9 を終えた後、何かを判断する前に、`X.alopex`、`X.alopex.d/`、親ディレクトリを同期する。同期が失敗したら open を失敗させる | PostgreSQL の起動時の同期（S14）。失敗を致命とするのは S9 |

**新しい形式の横の稼働中の WAL。** ジャーナルがなく、`X.alopex` が新しい形式で、`lsm.wal` を持つ `X.alopex.d/` がある状態は、O4〜O10 からは生じない（モデルの `NoStrandedSidecar`）。これは、新しい形式の DB の横で、ヘッダーを検査しない設定の v0.8.17（`ConvergePolicy::Never`。[`container.rs` L187–L199](https://github.com/alopex-db/alopex/blob/62e890258a775a33f1e7d1fb823a6ac621938a88/crates/alopex-core/src/lsm/container.rs#L187-L199) が `X.alopex` を見ない）が同じディレクトリ名を使った場合にだけ起きる。書き込み用の open はこれを競合として失敗させ、何も消さない。`X.alopex.d/` を `ConvergePolicy::Never` の v0.8.17 で使うことは、ディレクトリ形式の DB と同じく対応の外とする（§17）。

**見える振る舞い。**

- 書き込み用に開いている DB を別のプロセスが開くと、書き込みでも読み取りでも `Locked` になる。閉じた DB の読み取り専用の open どうしは共有できる。
- 旧形式の DB を新しい版で初めて書き込み用に開くと、その open の中で新しい形式になる。表は動かさないので、かかる時間は表の数とサイドカー・WAL の大きさで決まり、DB の大きさにはよらない（§5.7、§13.4）。ディレクトリだけの旧形式は、1 回だけ全部を写す。
- 新しい形式になった DB は、旧版（v0.8.8〜v0.8.17）では開けない。旧版はヘッダーの版を見て、新しい版の Alopex DB を使うように告げるエラーを返す（[`format/mod.rs` L165–L168](https://github.com/alopex-db/alopex/blob/62e890258a775a33f1e7d1fb823a6ac621938a88/crates/alopex-core/src/storage/format/mod.rs#L165-L168)）。旧版へ戻す道は作らない（§17）。
- 旧版が開いている DB を新しい版で開くと、`Locked` になる（O9）。
- 読み取り専用の open は、旧形式をその場で読み、ファイルの中身を何も変えない。作る名前は、旧版も作る `X.alopex.lock` だけである（O9）。新しい形式の `X.alopex` を読み取り専用で開いたとき、前のプロセスが異常終了していれば、ジャーナルの再生をメモリの中だけで行う（F8 の書き込みは書き込み用の open だけが行う）。

- **移行の途中で止まった DB の受け入れ条件**は、次の 3 つに分ける。(1) 新しい版は、どの手順の後に止まっても開ける（確定点の前なら巻き戻すかやり直し、後なら残りを終える）。(2) 新しい版の書き込み用の open が巻き戻し（O7 (e)）を終えた後は、v0.8.17 がそのファイルを元どおりに読める。(3) 確定点の前で、巻き戻しの前は、v0.8.17 が `X.alopex` を開けないことがある（後ろに足した領域のために footer が末尾にない、または新しいヘッダーで止まる）。そのときも v0.8.17 は `X.alopex` に何も書かず、データを失わない。稼働中のサイドカーがあれば、v0.8.17 はサイドカーで動き、その更新は新しい版がやり直す移行に入る（モデルの `OldOnlyOnLegacy`、`OldAckedReadable`）。
- **close が約束すること。** 新しい版の書き手が close を終えたとき、ディスクの上の名前は `X.alopex` だけである。ただし、close の間に v0.8.17 が起動して `X.alopex.lock` を作った場合は除く。v0.8.17 はロックファイルを消さず、ヘッダーの検査で止まって `X.alopex.lock` と空の `X.alopex.d/` を残す。新しい版はそれを防げない。残ったものは、次の新しい版の書き込み用の close が消す（O8）。

**モデルで確かめること。** O1〜O10 は TLA+ のモデル `SingleFileOpen`（FM-STORAGE-002）にそのまま書いた。新しい版の 2 つのプロセスと、v0.8.17 のコードの手順どおりに動く旧版の 1 つのプロセスが、開く・ロックする・旧形式を採る・閉じる・強制終了する・電源断に遭う、のすべての順序を探索した。確かめる性質は次のとおりである。新しい版の書き手は常に 1 つ以下（`OneWriter`）で、書くファイルの排他のロックを持ち（`WriterHoldsLock`）、名前の先のファイルに書く（`WriterOnLiveFile`）。書き手のいるファイルを読み手が開かない（`NoReaderBesideWriter`）。旧版が動いている間は新しい版が読み書きしない（`OldAlone`）。旧版が書くのは、正本が旧形式である間だけ（`OldOnlyOnLegacy`）。データはいつでも、今開いても電源断の後に開いても読める（`DataReachable`）。応答した書き込みは、新しい版のものも旧版のものも巻き戻らない（`AckedSurvive`、`OldAckedReadable`）。稼働中のサイドカーが消した行が古いコンテナから戻らない（`NoResurrection`）。新しい版の書き手が正常に close した後は `X.alopex` だけが残る（`SingleFileAtRest`）。プロセスがないときに残る名前は、止まった移行か旧版が作ったものだけ（`LeftoversExplained`）。説明のない稼働中の WAL が新しい形式の横に残らない（`NoStrandedSidecar`）。

### 3.4 削除と再利用の契約

r2 の Blocker は、どれも「何かを消す・再利用する判断を、それを必要とする持ち主の同意なしに行った」ことから出ていた。消せるもの・再利用できるものの種類ごとに「まだ要る」と表明できる持ち主を列挙し、**すべての表明が外れたときだけ**消す・再利用する。

| 消す・再利用するもの | 「まだ要る」と表明する持ち主 | 判断する層 |
|---|---|---|
| `X.alopex` のブロック（表、ジャーナル、チェックポイントの本体） | メモリの版、同期済みのチェックポイント、書いて同期していないチェックポイント、読み手が固定した版、書き込み中の出力（Flush、Compaction、取り込みの `pending_outputs`）、commit 記録がそれらの版のジャーナルにある取り込み表（F5） | L1（版から空きを導く。空きの一覧は持たない） |
| MVCC の旧版・削除マーカー | 読み取りの pin、MVCC 版を保持する保持者（§3.2）、未 Flush の MemTable と Flush 前の取り込みの表（§5.5 条件 4） | L2 の `gc_safe_point`、L1 の版 |
| 旧物理 ID のデータ | 旧世代を読む読み手と保持者（G2 の commit_ts と `gc_safe_point`） | L6 が判断し、L1 が回収する |
| 論理差分ログ | Changefeed の checkpoint（§3.2） | L2 の `changelog_floor` |
| 旧形式の名前（`X.alopex.d/`、`X.alopex.lock`）と巻き戻し用のジャーナル | 旧形式を採ることがまだ確定していないこと（`lsm.wal` かジャーナルが残っている）、旧版のバイナリがロックを持っていること（O4〜O10） | 開く手順と close |

規則:

- **表明は削除の前に永続化されているか、表明する持ち主が生きている間だけ揮発で持つ。** 揮発の表明（読み取りの pin、読み手の版、`pending_outputs`、書いて同期していないチェックポイント）は、プロセスが終われば持ち主もいない。永続の表明（同期済みのチェックポイント、保持者、ジャーナル上の commit 記録）は、回復の後に復元してから再利用を始める。
- 削除・再利用を実行する層は、表明の中身を解釈しない。受け取るのは「この時刻・この位置までは誰も必要としない」という境界の値か、使っているブロックの集合だけである。

ある層の判断が別の層の事実に依存する箇所では、事実を持つ層が証拠を渡し、許可する層を 1 つに決める。

| 判断 | 証拠を渡す層（証拠） | 許可する層 | 実行する層 |
|---|---|---|---|
| 取り込みを含む commit を確定する | L1（`IngestReady`: 全ブロックの内容の同期、大きさと CRC、削除マーカーを含まないこと） | L2 | L2 |
| 取り込んだブロックを版に入れる | L2（確定済みの commit 記録と commit_lsn） | L2 | L1 |
| Flush で `flushed_lsn` を進める | L2（`applied_lsn`: 全部の適用が終わった連続した最後の位置。停止状態でないこと） | L1（版の書き手） | L1 |
| 移行の段階・バッチを確定する | L3（世代キー）、クラスタでは `OwnerGrant`（lease の取得時に受け取った token と capability epoch） | L2（commit 条件で現在値と照合） | L6 |
| 外部時刻で読み取りを始める | クラスタ層（`RangeReadRequirement` の `min_applied_index` と `required_write_ts`） | L2 | L2 |
| Changefeed の保持を始める・再開する | L2（`changelog_gc_floor`） | L2 | L2 |
| 再送された要求を処理する | L2（要求記録） | L2（commit 条件） | L7 |
| 保持者を外す | 保持者の種別ごとの証拠（§3.2） | 種別ごとの所有者 | L2 |

### 3.5 原子単位

1 つの変更が「確定した」と言えるのは、次の表の **1 つの記録が耐久化されたとき**だけである。部分的に書かれた状態は、回復で必ず捨てられる。

| 変更 | 確定する記録（原子単位） | 部分的に書かれた状態の扱い | 規則 |
|---|---|---|---|
| 論理 commit（行、スキーマ世代、索引、カタログ、ジョブ状態と再開点、論理差分、要求記録、保持者、`FileIngest` の参照） | ジャーナルのブロックに書いて同期した commit 記録 1 件（lsn、epoch、内容、チェックサム） | 回復は、チェックポイントの `flushed_lsn` + 1 から、epoch が一致し lsn が連続し、チェックサムが合う記録だけを再生し、最初に合わない記録で止まる | F1、F2、F8 |
| 取り込んだ表の版への導入 | 上の commit 記録（導入はその完了作業） | 回復が再生した commit 記録の取り込み表は、回復が版に戻す（写さない）。commit 記録が再生されなければ、表はどの版にもないので空きになる | 差分 D3 |
| 物理変更（Flush、Compaction、Reclaim）と回復の結果 | 古い方のスロットに書いて同期したチェックポイント | 書いている途中のスロットは、チェックサムが合わないので使われない。もう一方のスロットが前の状態を持つ | F6、F8 |
| 旧形式の単一ファイルをその場で採る | 稼働中のサイドカーがあれば、`lsm.wal` の削除と `X.alopex.d/` の同期。なければ、巻き戻し用のジャーナルの削除と親ディレクトリの同期 | 確定点の前に止まれば、次の書き込み用の open がジャーナルから先頭のセクタの単位と長さを元に戻す（O7 (e)）。後なら新しい形式の `X.alopex` が正本で、残りの手順を次の書き込み用の open が終える（O7 (d)）か、残った名前を close が消す（O8） | 差分 D2 |
| ディレクトリだけの旧形式を写す | `lsm.wal` の削除と `X.alopex.d/` の同期（rename と親ディレクトリの同期の後） | 確定点の前ならサイドカーが正本で、次の書き込み用の open が写し直す（O7 (f)）。rename が見えていても、その後の親ディレクトリの同期が失敗していても同じである。後なら新しい `X.alopex` が正本（O7 (d)） | 差分 D2 |

**1 つの commit が複数の場所に跨がる場合。** 取り込みを含む commit は、ブロック（L1）、commit 記録（L2）、版（L1）に跨がる。原子単位は commit 記録 1 件だけで、ブロックは commit 記録より**前**に書いて同期しておく前提、版への導入は commit 記録より**後**の完了作業である（§5.3）。

### 3.6 手本と差分

永続化の手順は、自分で組み立てず、実運用で使われている手順をそのまま採る。ファイルの形とチェックポイントとブロックの再利用は SQLite の LSM1 拡張、途中で止まった書き換えの巻き戻しとセクタの単位の扱いは SQLite のジャーナル、チェックポイントの根と本体の分け方とヘッダーの書き直しは DuckDB、形式を変えるときの古いデータの扱いと取り込んだ表の時刻は DuckDB と RocksDB、回復の Flush は RocksDB、異常終了の後の起動時の同期は PostgreSQL、サイドカーの退役は v0.8.17 自身の手順に従う。表の形式、MemTable、Compaction は alopex の既存の実装（v0.8.17 の `crate::lsm`）をそのまま使う。手本と違う手順は要件が求める 4 か所だけで、それを差分 D1〜D4 として書く。

#### 3.6.1 手本から採る手順と不変条件

LSM1 は SQLite 3.50.0 の `ext/lsm1/`（[sqlite/sqlite `3f523613`](https://github.com/sqlite/sqlite/tree/3f523613528194d3487853ed6e5367c6f215ec4f/ext/lsm1)）を固定して読んだ。SQLite の pager は [sqlite/sqlite `b0bd9841`](https://github.com/sqlite/sqlite/blob/b0bd9841a570a7548fe027cecb06ade67664dafd/src/pager.c)、DuckDB は [duckdb/duckdb `91843abe`](https://github.com/duckdb/duckdb/blob/91843abe6b86244aefe63c4820602215a456c309/src/storage/single_file_block_manager.cpp)、RocksDB の表の版は [facebook/rocksdb `85799958`](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/include/rocksdb/table.h) を固定して読んだ。

| # | 採る手順と不変条件 | 手本（固定したコミットの該当行） | 本書の規則 |
|---|---|---|---|
| S1 | **2 つのスロットに交互に書く。** チェックポイントは、今のものと違う方のスロットに書く。その前に、チェックポイントが参照するブロックを同期し、書いた後にもう一度同期する | LSM1 [`lsm_shared.c` L952–L962](https://github.com/sqlite/sqlite/blob/3f523613528194d3487853ed6e5367c6f215ec4f/ext/lsm1/lsm_shared.c#L952-L962)（`lsmFsSyncDb` → `lsmCheckpointStore(iMeta)` → `lsmFsSyncDb`） | F6 |
| S2 | **開くときは、読めるスロットのうち世代の大きい方を使う。** 大きい方が読めなければ、もう一方を使う | LSM1 [`lsm_ckpt.c` L809–L836](https://github.com/sqlite/sqlite/blob/3f523613528194d3487853ed6e5367c6f215ec4f/ext/lsm1/lsm_ckpt.c#L809-L836)（`lsmCheckpointRecover`） | F8 |
| S3 | **ブロックの再利用は、同期済みのチェックポイントと読み手が使わなくなってから。** 再利用してよいのは、今の読み手と、回復で使われる同期済みのチェックポイントのどちらも参照しないブロックだけである | LSM1 [`lsm_shared.c` L795–L809](https://github.com/sqlite/sqlite/blob/3f523613528194d3487853ed6e5367c6f215ec4f/ext/lsm1/lsm_shared.c#L795-L809)（`lsmBlockAllocate` の `iInUse`） | F5 |
| S4 | **ジャーナルは、チェックポイントの位置から、チェックサムの合う記録だけを再生する。** 合わない記録で止まる | LSM1 [`lsm_log.c` L974–L1071](https://github.com/sqlite/sqlite/blob/3f523613528194d3487853ed6e5367c6f215ec4f/ext/lsm1/lsm_log.c#L974-L1071)（`lsmLogRecover`。`logReaderCksum` が合わなければ `bEof`） | F8 |
| S5 | **close は、木を Flush し、チェックポイントを書いてからジャーナルを片づける。** | LSM1 [`lsm_shared.c` L278–L310](https://github.com/sqlite/sqlite/blob/3f523613528194d3487853ed6e5367c6f215ec4f/ext/lsm1/lsm_shared.c#L278-L310)（`lsmFlushTreeToDisk` → `lsmCheckpointWrite` → `lsmFsCloseAndDeleteLog`） | O8 |
| S6 | **ロックは DB のファイル自体に取る。** | LSM1 [`lsm_unix.c` L316–L334](https://github.com/sqlite/sqlite/blob/3f523613528194d3487853ed6e5367c6f215ec4f/ext/lsm1/lsm_unix.c#L316-L334) | O1、O2 |
| S7 | **回復の Flush。** 回復で再生した内容は、書き込みを受け付ける前に Flush して確定する | RocksDB [`include/rocksdb/options.h` L1601](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/include/rocksdb/options.h#L1601)（`avoid_flush_during_recovery = false` が既定）、[`db/db_impl/db_impl_open.cc` L1942–L1943](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl_open.cc#L1942-L1943) | F8 |
| S8 | **表、MemTable、Compaction、読み手の版は alopex の既存の実装を使う。** 表の形式は v0.8.17 の SSTable のまま変えない。読み手は表を、ファイルの中の位置と長さで、その場で読む。変えるのは、書き手が表を `<id>.sst` という名前のファイルに書く代わりに、`X.alopex` の空きのブロックに書くことだけである | 手本ではなく alopex の既存の実装。v0.8.17 の読み手は表を名前で開く（[`sstable.rs` L952](https://github.com/alopex-db/alopex/blob/62e890258a775a33f1e7d1fb823a6ac621938a88/crates/alopex-core/src/lsm/sstable.rs#L952)）。単一ファイルの中の表をその場で読む読み手は `perf/920-read-opt` にある（[`sstable.rs` L840](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/crates/alopex-core/src/lsm/sstable.rs#L840)、[L1117](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/crates/alopex-core/src/lsm/sstable.rs#L1117)） | F4、F7 |
| S9 | **同期の失敗は致命。** 同期が失敗したら、それ以降の書き込みを拒否し、再オープンでだけ再開する | fjall [`src/db.rs` L349–L361](https://github.com/fjall-rs/fjall/blob/cfcdce3ef8425c1877e45e9b3ab88ed667132d92/src/db.rs#L349-L361) | F1、F6、§6.1 |
| S10 | **取り込みのファイル。** ファイルの内容を同期してから、それを参照する記録を確定する | RocksDB [`db/external_sst_file_ingestion_job.cc` L393–L413](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/external_sst_file_ingestion_job.cc#L393-L413)（リンクしたファイルを `SyncFile` で同期する。ファイルシステムが同期に対応しない `NotSupported` は無視する）、[L442–L446](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/external_sst_file_ingestion_job.cc#L442-L446)（写したファイルは `CopyFile` が同期する）、[`db/db_impl/db_impl.cc` L9328–L9336](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl.cc#L9328-L9336)（その後に `LogAndApply`）。alopex は同期の成功を必須とし、`NotSupported` も失敗として扱う（S9） | §5.3 |
| S11 | **途中で止まった書き換えは、巻き戻し用のジャーナルで元に戻す。** ファイルをその場で書き換える前に、元の内容をジャーナルに書いて同期する。ジャーナルの削除が確定点である。開くときにジャーナル（hot journal）が残っていれば、元の内容を書き戻し、ファイルを元の長さに切り詰めてから使う | SQLite [`pager.c` L5196–L5225](https://github.com/sqlite/sqlite/blob/b0bd9841a570a7548fe027cecb06ade67664dafd/src/pager.c#L5196-L5225)（`hasHotJournal`）、[L2893](https://github.com/sqlite/sqlite/blob/b0bd9841a570a7548fe027cecb06ade67664dafd/src/pager.c#L2893)（`pager_playback`）と [L2985](https://github.com/sqlite/sqlite/blob/b0bd9841a570a7548fe027cecb06ade67664dafd/src/pager.c#L2985)（その中の `pager_truncate`）、[L2177](https://github.com/sqlite/sqlite/blob/b0bd9841a570a7548fe027cecb06ade67664dafd/src/pager.c#L2177)（commit でのジャーナルの削除。`extraSync` を立てると削除の後に親ディレクトリを同期する） | O4、O7 |
| S12 | **形式の版を上げるときは、データを同期してからヘッダーだけを書き直す。** 古い版の形式のファイルはその場で読み、データは書き直さない | DuckDB [`single_file_block_manager.cpp` L1460–L1461](https://github.com/duckdb/duckdb/blob/91843abe6b86244aefe63c4820602215a456c309/src/storage/single_file_block_manager.cpp#L1460-L1461)（ヘッダーを書く前に同期する）、[L1464–L1466](https://github.com/duckdb/duckdb/blob/91843abe6b86244aefe63c4820602215a456c309/src/storage/single_file_block_manager.cpp#L1464-L1466)（版 64 から 65 への更新で `RewriteMainHeader` を呼ぶ）、[L887–L895](https://github.com/duckdb/duckdb/blob/91843abe6b86244aefe63c4820602215a456c309/src/storage/single_file_block_manager.cpp#L887-L895)（ヘッダーをオフセット 0 に書いて同期する）。O4 はヘッダーの前の同期を省く。DuckDB はジャーナルを持たないのでヘッダーの前に同期するが、O4 では、ヘッダーと後ろに足した領域のどちらが先に媒体に届いても、確定点（O4 (5)、(6)）の前ならジャーナルで巻き戻せる。確定点の前の同期（O4 (4)）は省かない（`no_sync_before_commit` の反例） | O4 |
| S13 | **新しい表の形式は、新しく書く表にだけ使う。** 既存の表は、表ごとに持つ版のとおりに読む。古い表は Compaction が書き直していく | RocksDB [`table.h` L823–L824](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/include/rocksdb/table.h#L823-L824)（新しい形式は新しく書く表にだけ効き、既存の表の版は footer から読む）、[L813–L815](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/include/rocksdb/table.h#L813-L815)（古い版から上げるには全量の Compaction を走らせる） | §5.7、§12 |
| S14 | **異常終了の後の起動では、前のプロセスが書いて同期していないかもしれないものを、読んで使う前に同期する。** | PostgreSQL [`src/backend/access/transam/xlog.c` L5508–L5528](https://github.com/postgres/postgres/blob/6304632eaa2107bb1763d29e213ff166ff6104c0/src/backend/access/transam/xlog.c#L5508-L5528)（正常に止まっていなければ、回復の前にデータディレクトリ全体を同期する。理由は、同期していない以前の書き込みが、この後の電源断で消えうるため）、[`src/backend/storage/file/fd.c` L3520–L3544](https://github.com/postgres/postgres/blob/6304632eaa2107bb1763d29e213ff166ff6104c0/src/backend/storage/file/fd.c#L3520-L3544)（`SyncDataDirectory`）。PostgreSQL はこの同期の失敗を記録するだけだが、alopex は open を失敗させる（S9） | F8、O10 |
| S15 | **破損しうる単位を丸ごと扱う。** その場で書き換えるときは、書き換える位置を含むセクタの単位全体を巻き戻し用に退避する。追記のジャーナルは、同期する記録のまとまりをセクタの境界で終え、次のまとまりを新しいセクタから始める | SQLite [`pager.c` L6231–L6276](https://github.com/sqlite/sqlite/blob/b0bd9841a570a7548fe027cecb06ade67664dafd/src/pager.c#L6231-L6276)（`pagerWriteLargeSector`。ページがセクタより小さければ、同じセクタのページをすべてジャーナルに書く）、[`wal.c` L4300–L4335](https://github.com/sqlite/sqlite/blob/b0bd9841a570a7548fe027cecb06ade67664dafd/src/wal.c#L4300-L4335)（commit の最後のフレームを、次のセクタの境界まで繰り返して書いてから同期する） | F1、O4、O7 |
| S16 | **チェックポイントは、固定の位置の小さな根と、ブロックに置く本体に分ける。** 根は本体の先頭のブロックを指す。本体を同期してから根を書く | DuckDB [`single_file_block_manager.cpp` L283–L286](https://github.com/duckdb/duckdb/blob/91843abe6b86244aefe63c4820602215a456c309/src/storage/single_file_block_manager.cpp#L283-L286)（ヘッダーは `meta_block` と `free_list` のブロック番号だけを持つ）、[L361–L364](https://github.com/duckdb/duckdb/blob/91843abe6b86244aefe63c4820602215a456c309/src/storage/single_file_block_manager.cpp#L361-L364)、[L1460–L1461](https://github.com/duckdb/duckdb/blob/91843abe6b86244aefe63c4820602215a456c309/src/storage/single_file_block_manager.cpp#L1460-L1461)（ヘッダーの前に同期する） | §5.1、F6 |
| S17 | **取り込んだ表の時刻は、表ごとに版の記録に持つ。** 表のバイト列は書き換えず、読むときに版の記録の時刻を当てる | RocksDB [`table/meta_blocks.cc` L38–L95](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/table/meta_blocks.cc#L38-L95)（`GetGlobalSequenceNumber`。取り込んだ表の global seqno を、MANIFEST が表ごとに持つ largest_seqno から求める） | §5.1、§5.3 |
| S18 | **サイドカーの退役。** v0.8.17 は、単一ファイルを同期して置いた後、`lsm.wal` を消して `X.alopex.d/` を同期する。これより後は、そのサイドカーは稼働中でない。その後の残りの削除は、止まって残っても害がない | v0.8.17 [`container.rs` L591–L605](https://github.com/alopex-db/alopex/blob/62e890258a775a33f1e7d1fb823a6ac621938a88/crates/alopex-core/src/lsm/container.rs#L591-L605)（`prune_sidecar`）、[`lsm/mod.rs` L831–L865](https://github.com/alopex-db/alopex/blob/62e890258a775a33f1e7d1fb823a6ac621938a88/crates/alopex-core/src/lsm/mod.rs#L831-L865)（`lsm.wal` を持つサイドカーを単一ファイルより先に使う） | O4、O6、O7 |

#### 3.6.2 差分

| # | 差分 | なぜ必要か（要件） | 保つ手本の不変条件 | 本書の場所 |
|---|---|---|---|---|
| D1 | **ジャーナルをファイルの中に置く。** LSM1 はジャーナルを別のファイル（`-log`）に置き、close で消す。本書はジャーナルを `X.alopex` の中のブロックに置き、ブロックはチェックポイントが列挙する。記録には epoch を持たせる | LSM1 の形では、異常終了の後に `-log` のファイルが残る。依頼者の要件は「プロセス終了後に単一ファイル」で、異常終了も終了である。ブロックは再利用されるので、前の epoch の記録が lsn の続きに見えることがある。epoch はそれを区別する（`no_epoch` の反例。§13.6） | S1〜S4（ジャーナルのブロックも、表のブロックと同じ再利用の規則に従う） | F1〜F3、F8 |
| D2 | **旧形式をその場で採る。** 旧形式の単一ファイルは、表を動かさず、後ろにチェックポイントを足してヘッダーを書き直す。巻き戻し用のジャーナルには、SQLite と違って、ファイルの inode と、セクション索引とフッターのバイト列も書き、同じファイルの同じ中身だけを巻き戻す。稼働中のサイドカーがあれば、確定点は v0.8.17 自身と同じ `lsm.wal` の退役にする。コンテナを持たない旧形式は `X.alopex.new` に写して rename する | 旧版（v0.8.17 以前）で保存したデータを読めて、新しい配置へ滑らかに置き換えられること。対象の大きさ（約 1 TB）で、open がデータ量に比例しないこと（§0.3）。ジャーナルが残っている間に、旧版が `X.alopex` を別のファイルに置き換えうる（旧版は close で一時ファイルを `X.alopex` へ rename する。[`container.rs` L290–L296](https://github.com/alopex-db/alopex/blob/62e890258a775a33f1e7d1fb823a6ac621938a88/crates/alopex-core/src/lsm/container.rs#L290-L296)）。置き換わったファイルは同じ inode 番号を再び使いうるので、inode だけでは区別できない（`no_journal_ident` の反例。§13.6）。旧版は `lsm.wal` を持つサイドカーを単一ファイルより先に使う（S18）ので、ジャーナルを消しただけでは旧版がサイドカーから書き込みを再開できる（r11 の穴。§0.4） | S11（巻き戻しは、退避した先頭のセクタの単位と長さを元に戻してから使う）、S12（ヘッダーの前の同期を省く理由は §3.6.1）、S15、S18。確定点の前は、元の長さの中の旧形式のバイト列を先頭のセクタの単位以外変えない | O4〜O7、O10、§5.7 |
| D3 | **取り込みの確定点を commit 記録に置く。** RocksDB は版の反映を取り込みの確定点にするが、本書はジャーナルの commit 記録を確定点にし、表を版に入れるのはその後の完了作業にする。取り込んだ表は、commit 記録がどれかの版のジャーナルにある間は再利用しない。表の一覧に入るのは次の Flush のときで、それまでは MemTable と同じく `flushed_lsn` より後の変更として扱う | 取り込みを、行・索引・カタログ・論理差分と同じ 1 つのトランザクションで確定する（§3.1）。RocksDB の取り込みは、重なる MemTable だけを Flush し、それより前の WAL の書き込みを同期しない（[`db_impl.cc` L9159–L9210](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl.cc#L9159-L9210)）。alopex では取り込みも commit の順の中にあるので、取り込んだ表を先に表の一覧に入れると、電源断の後に、それより前の応答していない commit がなく、取り込みだけがある状態になる（`ingest_early_tabs` の反例） | S10（表の内容を、参照する記録より前に同期する）、S17（表の時刻は版の記録に持つ） | §5.3 |
| D4 | **旧版のバイナリと同時に動かない。** 旧形式の名前が残っている間は、v0.8.17 と同じ `X.alopex.lock` もロックする。新しい形式になり稼働中のサイドカーがなければ、close がこのファイルを、ロックを待たずに取れたときだけ消す | v0.8.17 は `X.alopex.lock` だけをロックし、`X.alopex` をロックしない。v0.8.17 はロックファイルを消さない（[`lock.rs` L163–L164](https://github.com/alopex-db/alopex/blob/62e890258a775a33f1e7d1fb823a6ac621938a88/crates/alopex-core/src/lsm/lock.rs#L163-L164)）が、残すと「プロセス終了後に単一ファイル」を満たさない。消してよい理由は §5.7。取れないときは、v0.8.17 が close の間に動き出している。そのときは消さずに残す（§3.3 の「close が約束すること」） | 旧版が読める名前がある間は、旧版のロックを必ず取る（`no_legacy_lock` の反例）。新しい版どうしは `X.alopex` のロックで締め出し合い、ロックファイルに頼らない | O8、O9、§5.7 |

D1 と D3 はファイルの中の手順で、F1〜F8 のモデル（FM-STORAGE-001）が扱う。D2 と D4 は O1〜O10 のモデル（FM-STORAGE-002）が扱う。D2 で足した領域の中身（最初のチェックポイント）は、同期した後は FM-STORAGE-001 のファイルとして扱う。

## 4. レイヤーと責務

```text
L7 公開面            SQL / Rust API / alopex-py / HTTP / CLI
L6 ジョブ            行配置の移行ジョブ / 保守ワーカー（どちらも背景で実行し、状態を永続化）
L5 派生インデックス   二次インデックス / FTS / HNSW とその共有キャッシュ
L4 行コーデック       (表, スキーマ世代, 主キー) ↔ 行ハンドル ↔ 物理キー / アクセス計画
L3 スキーマ世代       表ごとの世代 / 物理 ID の割り当て / SchemaSnapshot / 依存の登録
L2 MVCC              commit パイプライン（唯一の論理確定点）/ ReadView / 保持の契約 / 外部時刻
L1 ファイルと版      チェックポイント（物理変更の確定点）/ ジャーナル / 取り込んだ表 / ブロックの再利用 / 回復 / 開く手順とロック / 旧形式を採ること / ブロックファイルと耐久化
```

| レイヤー | 所有する責務 | そのレイヤーだけが保証する不変条件 | 上位へ渡すもの | 主なモジュール（現行） |
|---|---|---|---|---|
| L1 | `X.alopex` のブロックの割り当て・耐久化・再利用、チェックポイント、ジャーナル、回復、ロック、旧形式を採ること、開いている表 | 有効なブロックはメモリの版と同期済みのチェックポイントだけが決める。物理変更は論理内容を変えない。版にある表が読めなければ open は失敗する。プロセスの終了後に残る名前は `X.alopex` だけ | 不変の `Version`、`SuperVersion` | `alopex-core/src/lsm/`、`compaction/`、`storage/` |
| L2 | `commit_ts` と `commit_lsn` の採番、可視性の公開、競合検出、保持の下限、論理差分ログ、要求記録 | 論理変更は commit 記録の同期で確定し、適用の後に `visible_ts` を進めて一度に見える。保持者の表明が外れていない版と差分は回収されない | `ReadView`、`gc_safe_point`、論理差分ログ | `alopex-core/src/lsm/snapshot.rs`、`txn/`、`kv/` |
| L3 | 表・インデックス・行配置の定義と、表ごとの世代、物理 ID | 定義は読み取り点で解決する。古い世代で書いた変更は commit できない | `SchemaSnapshot` | `alopex-sql/src/catalog/`、`alopex-embedded/src/catalog*.rs` |
| L4 | 行ハンドルと物理キー・外部 ID の対応、主キー条件のアクセス計画 | 同じ行は、同じ世代ならどの公開面から書いても同じ物理キーになる | `RowCodec`、`KeyAccessPlan` | `CanonicalRowKey`、`alopex-sql/src/storage/key.rs` |
| L5 | 派生インデックスと共有キャッシュ | 共有キャッシュには確定済みの内容だけを置き、利用者の読み取り点に合わないものは返さない | 行ハンドルでの検索結果 | `alopex-sql` の索引、`alopex-embedded/src/hnsw_cache.rs`、FTS |
| L6 | 長い変換と保守の状態、再開点、実行時期 | 移行は世代の commit で段階ごとに確定する。保守の要求は失敗・再起動後も再発見できる | ジョブ状態 | `migrate_row_keys` と同期 `compact_all` を置き換え |
| L7 | 利用者に見せる結果の形 | ID 変換は L4 だけを通す。計測は公開 API だけを使う | API の結果 | `alopex-embedded`、`alopex-server`、alopex-py、alopex-cli |


## 5. L1 ファイルと版

### 5.1 `X.alopex` の配置

`X.alopex` は、LSM1 と同じく、固定の大きさのブロックの並びである（S1〜S4）。

| 位置 | 中身 | 書き換え |
|---|---|---|
| ヘッダー（ブロック 0 の先頭 64 バイト） | 旧形式と同じ 64 バイトの配置と識別子。版は 0.3.0。旧形式で 0 だった予約領域（40〜63 バイト目）に、ブロックの大きさ、セクタの単位、チェックポイントの枠の位置を置く | 作った後は変えない。旧形式を採るときだけ、先頭のセクタの単位をジャーナルに退避した後に 1 回書き直す（O4） |
| チェックポイントの枠 0 と 1 | チェックポイントの根（下）とチェックサム。根は固定の大きさで、本体の先頭のブロックを指す。新しく作ったファイルではブロック 1 と 2、旧形式を採ったファイルでは元の長さの後ろ | 交互に書く（F6） |
| チェックポイントの本体 | 表の一覧、ジャーナルのブロックの一覧。表の数に比例して大きくなるので、データブロックに置き、ブロックどうしを先頭からつなぐ（S16） | 空きのブロックにだけ書く。根を書く前に同期する（F6） |
| データブロック | 表（alopex の SSTable のバイト列）、ジャーナル、チェックポイントの本体、または空き | 空きのブロックにだけ書く。使っているブロックは書き換えない（F5） |
| 旧形式の領域（旧形式を採ったファイルだけ） | v0.8.8〜v0.8.17 のコンテナのバイト列。その中の SSTable セクションを表としてその場で読む | 書き換えない。どの表も触れなくなったブロックから空きになる |

ヘッダーの配置と識別子を変えないのは、旧版（v0.8.8〜v0.8.17）が新しい形式のファイルを開こうとしたとき、ヘッダーの版の検査で止まり、ファイルを壊さずにエラーを返すためである。旧版はヘッダーを最初に読み、版が自分の上限（0.2.0）より新しければ、ほかを読まずに失敗する（[`format/mod.rs` L147–L151](https://github.com/alopex-db/alopex/blob/62e890258a775a33f1e7d1fb823a6ac621938a88/crates/alopex-core/src/storage/format/mod.rs#L147-L151)、[L165–L168](https://github.com/alopex-db/alopex/blob/62e890258a775a33f1e7d1fb823a6ac621938a88/crates/alopex-core/src/storage/format/mod.rs#L165-L168)、[`reader.rs` L140](https://github.com/alopex-db/alopex/blob/62e890258a775a33f1e7d1fb823a6ac621938a88/crates/alopex-core/src/storage/format/reader.rs#L140)）。旧形式のヘッダーにはチェックサムがないので、新しい形式でもヘッダーにはチェックサムを置かず、正しさはチェックポイントのチェックサムで確かめる。ヘッダーの 64 バイトは媒体の上ではセクタの単位の一部なので、書き直す途中の電源断ではセクタの単位全体が壊れうる。旧形式を採るときは、その単位全体をジャーナルに退避してから書く（S15、O4）。

```rust
/// チェックポイントの根。枠に置く固定の大きさの記録（S16）
pub struct CheckpointRoot {
    pub db_uuid: [u8; 16],       // DB の識別子。作ったとき、または旧形式を採ったときに決める
    pub generation: u64,         // 書くたびに 1 増える。大きい方が新しい（S2）
    pub body: BlockId,           // 本体の先頭のブロック
    pub body_len: u64,           // 本体のバイト数
    pub body_crc: u32,           // 本体のチェックサム。合わなければこの枠は使えない
    pub flushed_lsn: u64,        // これ以下の commit は表にある
    pub epoch: u64,              // 今のジャーナルの記録が持つ epoch
    pub last_commit_ts: u64,     // 応答した commit の時刻の最大。開いた後の時刻はこれより大きくする（§6.1）
    pub block_count: u64,        // ファイルのブロック数（これより後は空き）
}

/// チェックポイントの本体。データブロックに置く。根と合わせて版の全量で、これだけで物理状態を復元できる
pub struct CheckpointBody {
    pub tables: Vec<TableMeta>,  // 表ごとの位置、レベル、キー範囲、CRC、形式の版、取り込みの時刻
    pub journal: Vec<BlockId>,   // ジャーナルのブロック（書く順）
}

pub struct TableMeta {
    pub id: TableId,
    pub extent: Extent,          // 表のバイト列の位置。旧形式の表はブロックの境界に揃わない
    pub level: u32,
    pub key_range: (Key, Key),
    pub crc: u32,                // 新しく書いた表は表全体の CRC32。旧形式の表は v0.8.17 がセクション索引に記録した値をそのまま使う
    pub format: TableFormat,     // 表ごとの形式の版。読み手はこれに従って読む（S13）
    pub ingest_ts: Option<u64>,  // 取り込んだ表だけ。表の中の行の時刻の代わりに読み手が使う（S17）。Compaction で書き直すまで持つ
}

pub struct Extent { pub offset: u64, pub len: u64 }
```

ブロックが使われているかは、どれかの表の `extent`、ジャーナル、チェックポイントの本体、チェックポイントの枠がそのブロックに少しでもかかるかで決める。ブロック 0 はヘッダーがあるので空きにならない。

読み手は、不変の版（メモリの `Version`）を参照カウント付きで持つ（alopex の既存の実装のまま。S8）。メモリの版は、同期済みのチェックポイントに、その後の Flush、Compaction、ジャーナルのブロックの予約を加えたものである。確定した取り込みの表は、次の Flush まで、表の一覧とは別に MemTable と並べて持つ（§5.3）。

`last_commit_ts` は、v0.8.17 がマニフェストに `next_timestamp` を持つのと同じ目的で持つ（[`container.rs` L360–L367](https://github.com/alopex-db/alopex/blob/62e890258a775a33f1e7d1fb823a6ac621938a88/crates/alopex-core/src/lsm/container.rs#L360-L367)）。Flush で MemTable が表になると、削除マーカーだけの commit などで、表から最後の時刻を復元できないことがある。

### 5.2 永続化の規則 F1〜F8

ファイルの中の手順は、次の 8 つの規則だけで決まる。TLA+ のモデル `SingleFileStore`（FM-STORAGE-001）は、各規則を同じ名前の動作として持つ（§5.9）。

| # | 規則 | 手本・差分 |
|---|---|---|
| F1 | commit は、記録（lsn、epoch、id、内容、チェックサム）を、予約済みのジャーナルのブロックの次の位置に書く。lsn は 1 ずつ増える。同期するまとまりはセクタの単位の境界で終え、次のまとまりは新しいセクタの単位から書く。同期済みの記録があるセクタの単位には、二度と書かない | D1、S15 |
| F2 | commit の応答は lsn の順に返す。返してよいのは、記録が同期され、そのブロックを同期済みのチェックポイントが同じ epoch で列挙しているとき、または記録の行が同期済みのチェックポイントの表にあるときだけである | D1、S9 |
| F3 | ジャーナルのブロックは空きから予約し、チェックポイントが列挙した後にだけ、F2 の応答に使える。書き手は、予約済みで列挙済みのブロックを先に用意しておく | D1、S3 |
| F4 | Flush は MemTable の全体を空きのブロックの表に書き、その表が持つ lsn までのジャーナルの位置をメモリの版から外す | S8 |
| F5 | ブロックが空きなのは、メモリの版、同期済みのチェックポイント、書いて同期していないチェックポイント、読み手が固定した版、書き込み中の出力（`pending_outputs`）のどれもがそのブロックを使っていないときだけである。取り込んだ表は、その commit 記録がこれらの版のどれかのジャーナルにある間も使われている。空きは版から導き、空きの一覧は持たない | S3、D3 |
| F6 | チェックポイントは、列挙する表のブロックと本体のブロックを先に同期し、古い方のスロットに根を書いて、同期する。この同期が物理変更の確定点である | S1、S16 |
| F7 | 読み手は始めたときの版を持ち続ける。Compaction は空きのブロックに出力し、入力のブロックはメモリの版から外すだけで書き換えない | S3、S8 |
| F8 | 書き込み用に開くときは、まずファイルを同期する（O10）。前のプロセスがキャッシュに書いて同期していない記録やチェックポイントを、この後に読んで使うためである。次に、チェックサムの合うスロットのうち世代の大きい方を使い（なければもう一方）、ジャーナルを `flushed_lsn` + 1 から、epoch が一致し lsn が連続する記録だけ再生して、最初に合わない記録で止まる。再生した取り込みの記録は、その表を版に戻す（行を写さない）。再生した後は新しい epoch に進み、再生した行と取り込みの表を Flush し、チェックポイントを書いて同期してから書き込みを受け付ける | S2、S4、S7、S14、D1 |

**なぜこの 8 つで足りるか。** 確定点は 2 つしかない。論理変更は F2 の条件を満たした commit 記録、物理変更は F6 のスロットの同期である。電源断の後に開く手順（F8）が読むのは、同期済みのスロットと、それが列挙するブロックだけである。F5 は、その読むブロックを、書き換えられる前に再利用しないことを保証する。F3 は、応答した記録が F8 の読む範囲に入ることを保証する。F8 の新しい epoch は、再利用したジャーナルのブロックに残る古い記録を、続きの記録と取り違えないためにある。F8 の最初の同期は、強制終了（電源は落ちていない）の後に開いたとき、前のプロセスがキャッシュに残した記録を F8 が読んで応答済みとして扱い、その後の電源断でそれが消える穴をふさぐ（r11 の穴。§0.4）。F1 のセクタの単位は、同期済みの記録と同じ単位に次の記録を書く途中の電源断で、同期済みの記録まで壊れることを防ぐ。

**規則を 1 つ外すと何が起きるか。** モデルで規則を 1 つずつ外し、反例を確かめた（§13.6）。同期済みのチェックポイントが使うブロックを再利用すると（F5 違反）、電源断の後に応答済みの commit が消える。表を同期する前にチェックポイントを書くと（F6 違反）、電源断の後に開けなくなる。開くときに再生した行を Flush せずに書き込みを受け付けると（F8 違反）、次の電源断で応答済みの commit が消える。開くときにファイルを同期しないと（F8 違反）、強制終了の後に開いて応答した commit が、次の電源断で消える。取り込んだ表を、commit 記録がジャーナルにある間に再利用すると（F5 違反）、応答済みの取り込みが消える。取り込んだ表を同期せずに commit 記録を書くと（S10 違反）、応答済みの取り込みが消える。取り込みの時刻をチェックポイントに持たないと（S17 違反）、開いた後に取り込んだ行の時刻が分からず、commit の順が崩れる。取り込んだ表を Flush の前に表の一覧に入れると（D3 違反）、電源断の後に commit の順が崩れる。ジャーナルのブロックをチェックポイントが列挙する前に応答に使うと（F3 違反）、応答済みの commit が消える。epoch を見ずに再生すると（F8 違反）、捨てたはずの commit が戻る。読み手の版が使うブロックを再利用すると（F5 違反）、読み手の読む内容が変わる。

### 5.3 取り込み（論理変更に属するブロック、差分 D3）

一括投入（CSV / Parquet の整列済み SST）、列セグメント、大きなトランザクションの overflow は、論理変更の一部として L2 が確定する。原子単位は commit 記録で（§3.5）、表の同期はその前提、表を版に入れるのはその完了作業である。

1. **予約。** L1 が空きのブロックを取り、書き込み中のトランザクションの `pending_outputs` に登録する（F5）。
2. **内容の同期。** 各表をそのブロックに書いて同期する。同期の失敗は取り込みの失敗である（S9、S10）。版にないので読み手からは見えない。表の中の行の時刻は仮の値（0）で、実際の時刻は確定時に決まり、版の記録の `ingest_ts` に持つ（S17）。表のバイト列は書き換えない。
3. **入口の検証と証拠。** L1 は全ブロックについて、同期が成功したこと、大きさと CRC、**削除マーカーと範囲削除を含まないこと**を確かめ、`IngestReady { tables: [(blocks, kind, key_range, size, crc)] }` を L2 に渡す。1 つでも欠ければ証拠を出さず、トランザクションは失敗する。
4. **確定。** L2 は commit パイプラインの中で `IngestReady` を確かめ、取り込むキー範囲の全体を**範囲の読み取り**として読み取り集合に入れて競合を検証する（§6.1）。`commit_ts` と `commit_lsn` を採番し、`FileIngest`（`IngestReady` の内容）を含む commit 記録を F1、F2 のとおりに書く。**ここで確定する。**
5. **版に入れる（完了作業）。** 同じパイプラインの中で、L1 の版の書き手が、表をメモリの版の「取り込み済みで Flush 前の表」に `ingest_ts = commit_ts` で加え、`pending_outputs` から外す。読み手は MemTable と同じ扱いでこれを読む。公開時刻を進めるのはこの後なので（§6.1）、それより前に始まった読み手からは見えない。
6. **表の一覧に入れる。** 次の Flush が、MemTable と一緒に、これらの表を L0 の表の一覧に移す。Flush が進める `flushed_lsn` は、取り込みの `commit_lsn` 以上になる。こうして、チェックポイントの表の一覧には、`flushed_lsn` 以下の commit の結果しか入らない（F4、F8 と同じ境界）。

取り込みの記録だけを先に表の一覧に入れない理由は、commit の順である。commit 記録が同期されていても、それより前の lsn の commit 記録が同期されていなければ、電源断の後の回復はその手前で再生を止める（F8）。そのとき取り込んだ表が表の一覧にあれば、前の commit がなく取り込みだけがある、という順の崩れた状態になる（`ingest_early_tabs` の反例。§13.6）。

- 止まった後の扱いは、回復が再生した記録（F8）だけで決まる。
  - **再生した記録に `FileIngest` がある**（`commit_lsn > flushed_lsn`）。表は手順 2 で同期済みで、手順 1 から先は F5 で再利用されない（commit 記録がジャーナルにある間も含む）。回復は表を、行を写さずに、記録の `commit_ts` で「Flush 前の表」に戻す。回復の Flush（F8）がこれを表の一覧に移す。大きさや CRC が合わなければ破損（`IngestMissing`）として open を失敗させる。
  - **`commit_lsn <= flushed_lsn`**。表はチェックポイントの表の一覧にあるか、Compaction が置き換えている。記録の通常の書き込みだけを再生する。
  - **記録が再生されない**（書く前に止まった、または F8 の再生がその手前で止まった）。どの版も表を参照しないので、ブロックは空きになる。この commit は応答していない（応答は手順 5 の後。§6.1）。
- 取り込んだ表の時刻（`ingest_ts`）は、Compaction がその表を読んで書き直すまで、チェックポイントの `TableMeta` に持つ。Compaction は、読むときに `ingest_ts` を行の時刻として当て、出力の表には実際の時刻を書く。

**費用。** 通常の commit は変わらない。`FileIngest` を含む commit だけは、手順 4 から手順 5 が終わるまで commit パイプラインを占め、その間ほかの commit は待つ。手順 5 はメモリの版の変更だけで、Flush もチェックポイントも待たない。RocksDB の取り込みは、取り込む範囲と重なる MemTable を先に Flush する（[`db_impl.cc` L9159–L9210](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl.cc#L9159-L9210)）。本書は取り込んだ表を MemTable より新しいものとして並べるので、この Flush はいらない。

索引への登録（L5）、カタログの更新（L3）、論理差分（§6.5）も同じトランザクションに含める。表だけが見えて索引がない、という途中状態は存在しない。

**モデル。** 取り込みは FM-STORAGE-001 に入れた（r12）。手順 2 の同期、手順 4 の commit 記録、手順 5 と 6 の版の扱い、F5 の取り込みの保持、回復で表を戻すこと、チェックポイントの `ingest_ts` を動作として持つ。モデルにないのは、取り込む範囲の競合の検証（L2）と、索引・カタログの同じトランザクションへの包含である（§13.6）。

### 5.4 版の書き手と物理変更

版を変える操作（Flush、Compaction、Reclaim、ジャーナルのブロックの予約、取り込んだ表を版に入れること）は、1 つの書き手が 1 つずつ、直前の版に対して前提を検証してから反映する（Pebble の `logLock`、RocksDB の `LogAndApply` の書き手の列と同じ）。ロック順は「commit の直列化区間 → 版の書き手」の 1 つだけである。

1. 計画を、その時点の版（`base_version`）に対して立てる。出力に使うブロックを `pending_outputs` に登録する（F5）。
2. 出力を空きのブロックに書く。版の書き手は、自分より前に反映されたすべての変更の結果に対して次を検証してから、メモリの版に反映する。
   - 入力の表がすべて今の版に残っている（並行した Compaction に取られていない）。
   - 削除マーカーや旧版を**実際に除去した** Compaction では、次の 3 つを**すべて**満たす表 f が版にあれば、反映を拒否する（§5.5）。(1) f は計画の後に版へ加わった。(2) f のキー範囲が、**入力の表のキー範囲の和**と重なる。(3) f の `smallest_ts` が、除去した版の最大の時刻以下である。
   - 変更の `requires_lsn` が今の版の `flushed_lsn` 以下である。満たさなければ反映せず、Flush を求めてから並び直す。Reclaim の `requires_lsn` は、旧物理 ID を使わなくなった世代の切り替えと `gc_safe_point` の前進を記録した commit の位置、削除マーカーや旧版を除去する Compaction の `requires_lsn` は、使った `gc_safe_point` を記録した commit の位置である。
   - Flush では、それより古い immutable MemTable がすべて反映済みである（§5.5 条件 4）。新しい版の `flushed_lsn` は L2 から受け取った `applied_lsn` 以下である。L2 が停止状態なら反映しない。
   - 検証に失敗したら反映せず、出力を `pending_outputs` から外し、計画を立て直す。出力のブロックは、どの版も使っていないので空きに戻る。
3. 反映した後、`pending_outputs` から外す。物理変更が電源断の後にも残るのは、次のチェックポイントを同期したときである（F6）。それまでに電源断があれば、前のチェックポイントの状態に戻り、ジャーナルの再生で同じ論理内容になる。物理変更は論理内容を変えないので、どちらに戻っても読める内容は同じである。

チェックポイントは、Flush の後、Compaction の後、ジャーナルの予約済みのブロックが少なくなったとき、close のときに書く。書く間隔は性能の調整で、正しさには関わらない（F6 は、いつ書いても成り立つ）。

`X.alopex` の空きが足りないときは、ファイルを伸ばしてブロックを足す。伸ばした長さはファイルを同期してから、次のチェックポイントの `block_count` に書く。Compaction で後ろのブロックがすべて空いたときに縮めるかどうかは、実装の段階で決める。伸ばすこと・縮めることはモデルにない（§13.6）。

### 5.5 削除マーカーと旧版の除去条件

Compaction は、キー `k` の版のうち、`gc_safe_point`（§3.2）以下で最新のものより古い版を捨ててよい。削除マーカー（時刻 `t`）自体を捨ててよいのは、`k` について `t` より古い版を持ち得る**すべての源**に版がないと示せるときだけとする。

| 源 | 条件 |
|---|---|
| 1. 読み手と保持者 | `t <= gc_safe_point`。`t` より前の時刻で読む読み手・保持者がいない |
| 2. 版にある表 | 計画の基準の物理状態で、**入力以外のすべての表**（レベルを問わない）のキー範囲が `k` を含まない。現行の [`compact.rs:327-347`](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/crates/alopex-core/src/lsm/compact.rs#L327-L347) と同じ条件で、「出力レベルより下だけ」には緩めない |
| 3. 計画後に版へ加わる表 | 確定時に §5.4 手順 2 の検査（入力のキー範囲の和で調べる）が通る |
| 4. 未 Flush の MemTable と Flush 前の取り込みの表 | 次の不変条件で、`t` より古い版はすでに版にある表にある |

条件 4 の論証:

- commit パイプラインは直列で、`commit_ts` と `commit_lsn` は同じ区間で採番されるので、どちらも同じ順に増える。MemTable への適用も commit 順で、MemTable の切り替えは commit の間でしか起きない。したがって、古い MemTable ほど小さい時刻の版だけを持つ。
- immutable MemTable の Flush は作られた順にだけ版へ導入する（FIFO。§5.4 手順 2 で検証）。削除マーカー `t` が表にあるなら、それを含んでいた MemTable と、それより古いすべての MemTable はすでに導入済みである。`t` より新しい MemTable には `t` より大きい時刻の版しかない。
- 取り込んだ表は commit 時に `ingest_ts` を受け取り、その commit は版に入れるまで次の commit を通さない。Flush 前の取り込みの表は MemTable と同じく Flush で表の一覧に移る。取り込んだ表は削除マーカーと範囲削除を含まない（§5.3 手順 3 で拒否する）ので、古い版を残したまま削除マーカーだけが先に表へ入る経路は Flush だけで、それは FIFO で順序づけられる。ジャーナルの再生は回復の中で、保守ワーカーの開始より前に終わる（F8）。旧形式を採って作る版は最初の版である（§5.7）。
- 移行のバックフィルや再送された要求も通常の commit なので、新しい時刻を受け取る。過去の時刻で版を書く経路はない。

既存の方式設計 [alopex-db-design-spec.md §3.1.2](../concepts/alopex-db-design-spec.md) にある「最下層では削除マーカーを即時除去する」は、この 4 条件を満たすときだけに改める（§16）。

### 5.6 リーダー資源

```rust
/// 開いているファイルの上限付きキャッシュ。起動時も運転中も同じ上限に従う
pub struct TableCache {
    capacity: usize,
    readers: Mutex<LruCache<TableId, Arc<TableReader>>>,
}

impl TableCache {
    /// 必要時に開き、上限を超えたら使われていないリーダーから閉じる
    pub fn get(&self, meta: &TableMeta) -> Result<Arc<TableReader>>;
}
```

open 時は各表のメタデータと CRC を確認したら閉じ、全リーダーを保持しない。リーダーは `X.alopex` の 1 つの記述子を共有し、表のブロックを位置指定で読む（`pread`）。上限に達して開けない場合は、使われていないリーダーを閉じて再試行し、それでも開けなければエラーを返す。

### 5.7 旧形式（差分 D2、D4）

v0.8.17 以前の公開版が書いたデータは、旧形式の名前（`X.alopex`、`X.alopex.d/`、`X.alopex.lock`）にある。読み取り専用の open は、旧形式をその場で旧規則で読み、ファイルの中身を何も書かない。最初の書き込み用の open は、旧形式を新しい形式にする。表の中身は書き直さない。

| 旧形式 | 集合を表すもの | 配置を表すもの | 新しい形式にする方法 |
|---|---|---|---|
| 単一ファイル単体（v0.8.8〜v0.8.17） | 単一ファイルのマニフェストが列挙する SSTable セクション（中身は `<id>.sst` のバイト列そのもの。[`container.rs` L17–L21](https://github.com/alopex-db/alopex/blob/62e890258a775a33f1e7d1fb823a6ac621938a88/crates/alopex-core/src/lsm/container.rs#L17-L21)） | すべて L0（下の「配置」） | その場で採る（O4） |
| 稼働中のサイドカーと単一ファイル | サイドカーだけ。`X.alopex.d/lsm.wal` があれば、v0.8.17 は単一ファイルを使わずサイドカーを開く（[`lsm/mod.rs` L822](https://github.com/alopex-db/alopex/blob/62e890258a775a33f1e7d1fb823a6ac621938a88/crates/alopex-core/src/lsm/mod.rs#L822)）。集合は `X.alopex.d/sst/*.sst` の列挙と WAL の再生である | すべて L0 | その場で採る（O4）。単一ファイルのセクションは、サイドカーの表と同じ id で同じバイト列のときだけ、その場の `extent` で使う。それ以外のサイドカーの表と WAL を再生した表は、後ろに足す。どの表にも使われない単一ファイルのセクションは空きになる |
| サイドカーだけ（単一ファイルがない、または v0.8.7 以前の 0 バイトの印） | `sst/*.sst` の列挙 | 同上 | 写して rename する（O6） |

**配置。** 旧形式の表は、すべて L0 に置く。v0.8.17 自身も、開いたときにサイドカーの表をすべて L0 に置き（[`lsm/mod.rs` L2199–L2241](https://github.com/alopex-db/alopex/blob/62e890258a775a33f1e7d1fb823a6ac621938a88/crates/alopex-core/src/lsm/mod.rs#L2199-L2241)）、マニフェストの `level` を復元に使わない。退役した表を見分ける印（`compaction.obsolete`、ALXOBS01）は `#920` の未公開ブランチの仕組みで、公開版の形式ではないので使わない（§14 決定 8）。公開版が残したものだけから集合を決め、層を整えるのは採った後の Compaction に任せる。

**その場で採る手順（O4）。** 書き込み用の open が、O1〜O3、O9、O10 の後に行う。

1. 旧規則で、選んだ方の集合を読む。選んだのがサイドカーなら、旧形式の WAL の checkpoint より後の記録も、旧版と同じ読み方で読む（旧版は checkpoint を越える記録を再生する。[`lsm/mod.rs` L674–L706](https://github.com/alopex-db/alopex/blob/62e890258a775a33f1e7d1fb823a6ac621938a88/crates/alopex-core/src/lsm/mod.rs#L674-L706)）。単一ファイルの表は、セクション索引、footer、各表の索引ブロックとそのチェックサムだけを確かめる（下の「確かめる範囲」）。
2. 巻き戻し用のジャーナル `X.alopex-journal` に、元の長さ L、ヘッダーを含む先頭のセクタの単位全体、ファイルの識別（inode 番号と、L の手前にあるセクション索引と footer のバイト列）、稼働中のサイドカーがあるかを書き、チェックサムを付ける。ジャーナルと親ディレクトリを同期する（S11、S15）。
3. L をブロックの大きさに切り上げた位置から後ろに、チェックポイントの 2 つの枠と、最初のチェックポイント（根と本体）を書く。最初のチェックポイントは、上の集合の表を列挙する。サイドカーを選んだときは、後ろに足す表と、WAL を再生して Flush した表もここに書く。`epoch` = 1、`flushed_lsn` は採った最後の位置、`last_commit_ts` は旧形式のマニフェストの `next_timestamp` から決める（[`container.rs` L360–L367](https://github.com/alopex-db/alopex/blob/62e890258a775a33f1e7d1fb823a6ac621938a88/crates/alopex-core/src/lsm/container.rs#L360-L367)）。
4. 先頭に新しいヘッダーを書き、ファイルを同期する。(3) と (4) の間に同期を置かないのは §3.6.1 S12 のとおりで、ヘッダーと足した領域のどちらが先に媒体に届いても、確定点の前ならジャーナルで巻き戻せるからである。
5. 稼働中のサイドカーがあれば、`X.alopex.d/lsm.wal` を消して `X.alopex.d/` を同期する。**ここで確定する。** v0.8.17 自身が単一ファイルを置いた後にサイドカーを退役させる手順と同じである（S18）。
6. ジャーナルを消す。稼働中のサイドカーがなければ**ここで確定する**。
7. `X.alopex.d/`、`X.alopex.new`、`X.alopex.tmp` を消し、ロックを持ったまま `X.alopex.lock` の名前を消して（D4）、親ディレクトリを同期する。ここから書き込みを始める。

- 元の長さ L の中のバイト列は、先頭のセクタの単位以外変えない。確定点の前に止まれば、次の書き込み用の open がジャーナルから先頭のセクタの単位を書き戻し、ファイルを L に切り詰める（O7 (e)）。切り詰めないと、旧版は footer をファイルの末尾から読む（[`reader.rs` L141](https://github.com/alopex-db/alopex/blob/62e890258a775a33f1e7d1fb823a6ac621938a88/crates/alopex-core/src/storage/format/reader.rs#L141)）ので、後ろに足した領域を footer と読んで失敗する（[`footer.rs` L124–L126](https://github.com/alopex-db/alopex/blob/62e890258a775a33f1e7d1fb823a6ac621938a88/crates/alopex-core/src/storage/format/footer.rs#L124-L126)。`no_truncate` の反例。§13.6）。ヘッダーの 64 バイトだけを退避すると、ヘッダーを書く途中の電源断で同じセクタの単位にある旧形式のバイト列が壊れたとき、元に戻せない（`journal_header_only` の反例）。
- 確定点の後に止まれば、新しい形式の `X.alopex` が正本である。稼働中のサイドカーがあったときは、`lsm.wal` が消えていることでジャーナルが確定済みと分かり、次の書き込み用の open が (6) から続ける（O7 (d)）。残った旧形式の名前は close が消す（O8）。
- 稼働中のサイドカーがあるときにジャーナルの削除を確定点にすると、確定の後でも `lsm.wal` が残り、v0.8.17 はそれを見て単一ファイルを使わずにサイドカーから書き込みを再開できる。v0.8.17 のサイドカーは新しい形式のヘッダーを検査しない。これがレビューで指摘された r11 の穴で、モデルは 16 状態で再現した（§0.4、§13.6）。
- ジャーナルを書かずに、または同期せずにヘッダーを書き直すと、途中で止まったファイルが旧形式でも新しい形式でも読めなくなる（`no_journal`、`no_journal_sync` の反例）。確定点の前にファイルを同期しないと、新しいヘッダーが指すチェックポイントがない（`no_sync_before_commit` の反例）。確定点の前に旧形式の名前を消すと、データを読めない時点ができる（`drop_legacy_early_adopt` の反例）。ジャーナルの削除の後、親ディレクトリを同期せずに旧形式の名前を消すと、ジャーナルの削除が電源断で戻り、戻ったジャーナルで巻き戻す先の旧形式がない（`no_dir_sync` の反例）。
- ジャーナルにファイルの識別を書き、同じファイルだけを巻き戻すのは、ジャーナルが残っている間に旧版が `X.alopex` を別のファイルに置き換えうるためである。旧版は close で一時ファイル `X.alopex.tmp` を作って同期し、`X.alopex` へ rename する（[`container.rs` L290–L296](https://github.com/alopex-db/alopex/blob/62e890258a775a33f1e7d1fb823a6ac621938a88/crates/alopex-core/src/lsm/container.rs#L290-L296)）。置き換わったファイルは、消えた元のファイルの inode 番号を再び使いうる。inode だけで照合すると、置き換わったファイルを同じファイルと見て、確定済みと誤って続ける、または古いヘッダーを書き戻して壊す（`no_journal_ident` の反例。35 状態で応答済みのデータを失う）。中身（セクション索引と footer）まで同じなら、旧版が同じ表の集合を書き直しただけで、巻き戻しても読める内容は変わらない。
- ジャーナルが読めない（I/O エラー）ときに消して進むと、巻き戻すべきファイルを新しい形式とも旧形式とも読めないまま残す（`delete_unreadable` の反例）。

**確かめる範囲（約 1 TB の対象）。** 採るときに旧形式の表のバイト列を全部読むと、open がデータ量に比例する。v0.8.17 は表ごとにセクションのチェックサム（[`section.rs` L52–L71](https://github.com/alopex-db/alopex/blob/62e890258a775a33f1e7d1fb823a6ac621938a88/crates/alopex-core/src/storage/format/section.rs#L52-L71)）、footer のチェックサム（[`footer.rs` L11–L29](https://github.com/alopex-db/alopex/blob/62e890258a775a33f1e7d1fb823a6ac621938a88/crates/alopex-core/src/storage/format/footer.rs#L11-L29)、[L118](https://github.com/alopex-db/alopex/blob/62e890258a775a33f1e7d1fb823a6ac621938a88/crates/alopex-core/src/storage/format/footer.rs#L118)）、データブロックごとの CRC32 を持つ。そこで採るときは、セクション索引、footer、各表の索引ブロックだけを読んで確かめ、データブロックの CRC32 は読むときに確かめる（v0.8.17 の SSTable の読み手と同じ。[`sstable.rs` L1048–L1051](https://github.com/alopex-db/alopex/blob/62e890258a775a33f1e7d1fb823a6ac621938a88/crates/alopex-core/src/lsm/sstable.rs#L1048-L1051)）。表全体のチェックサム（[`sstable.rs` L828–L899](https://github.com/alopex-db/alopex/blob/62e890258a775a33f1e7d1fb823a6ac621938a88/crates/alopex-core/src/lsm/sstable.rs#L828-L899)）は、Compaction がその表を入力として全部読むときに確かめる。`TableMeta.crc` には v0.8.17 がセクション索引に記録した値をそのまま使い、新しく計算し直さない。読むバイト数は表の数に比例し、§13.4 でデータ量と分けて測る。

**費用。** その場で採る手順は、表のバイト列を読まず、動かさない。書くのはジャーナル、チェックポイントの 2 つの枠と、表の一覧の大きさのチェックポイント、64 バイトのヘッダーである。時間は表の数（メタデータの大きさ）と、サイドカーにだけある表・WAL の大きさで決まり、DB の大きさ（約 1 TB まで）にはよらない（§0.3、§13.4）。

**運転しながら移す。** 採った後、旧形式の表は、表ごとの形式の版（`TableMeta.format`）のとおりにその場で読む。新しい形式は新しく書く表にだけ使い、旧形式の表は通常の Compaction が入力として読み、出力を新しい形式で書くことで少しずつ置き換わる（S13）。利用者が全量の Compaction を走らせれば、一度に置き換えられる。旧形式の領域のブロックは、どの表もかからなくなったものから空きになる（§5.1）。表の配置を用途別に変えること（§12）も、この Compaction の出力として行う。

**写して rename する手順（O6）。** コンテナを持たない旧形式は、その場で採るファイルがないので、新しい形式のファイルを `X.alopex.new` に作る。サイドカーの表と WAL を再生した表を書き、最初のチェックポイントを書いてファイルと親ディレクトリを同期し、`X.alopex.new` を排他でロックする。ジャーナルに「写している」ことを書いて同期し、`X.alopex` へ rename して、親ディレクトリを同期する。`X.alopex.d/lsm.wal` を消して `X.alopex.d/` を同期する。**ここで確定する**（S18）。その後、ジャーナルを消し、`X.alopex.d/` と `X.alopex.lock` を消す。rename を確定点にしないのは、rename と親ディレクトリの同期が別の操作で、rename が見えた後に同期が失敗すると、どちらが正本か決まらないためである。確定点を `lsm.wal` の削除に置けば、それまではサイドカーが正本で、次の open は写し直せばよい（O7 (f)。`no_rename_sync` の反例）。費用はサイドカーの大きさに比例し、v0.8.17 の close が単一ファイルを作るときと同じである（[`container.rs` L290–L296](https://github.com/alopex-db/alopex/blob/62e890258a775a33f1e7d1fb823a6ac621938a88/crates/alopex-core/src/lsm/container.rs#L290-L296)）。`X.alopex.new` を先にロックしないと、rename の直後に別のプロセスが新しい `X.alopex` を開いて書き始め、書き手が 2 つになる（`no_lock_new` の反例）。確定点の前に `X.alopex.d/` を消すと、データを読めない時点ができる（`drop_legacy_early` の反例）。

**旧版のバイナリとの関係（D4）。** v0.8.17 は `X.alopex.lock` だけを `flock` でロックし、`X.alopex` をロックしない（[`lock.rs` L24](https://github.com/alopex-db/alopex/blob/62e890258a775a33f1e7d1fb823a6ac621938a88/crates/alopex-core/src/lsm/lock.rs#L24)）。そこで、旧形式の名前が残っている間は、新しい版も `X.alopex.lock` を同じ種類でロックする（O9）。これがないと、旧版が動いている DB を新しい版が採ってしまう（`no_legacy_lock` の反例）。

`X.alopex.lock` を消してよいのは、新しい形式になり、稼働中のサイドカーがないときだけである。その後に旧版が `X.alopex.lock` を作り直してロックしても、新しい版は `X.alopex` のロックで締め出し合うので、旧版のロックとは関係しない。旧版の open は、ロックを取った後、まず単一ファイルからの復元を試みる（[`lsm/mod.rs` L632–L639](https://github.com/alopex-db/alopex/blob/62e890258a775a33f1e7d1fb823a6ac621938a88/crates/alopex-core/src/lsm/mod.rs#L632-L639)）。稼働中のサイドカーがなければ `X.alopex.d/` を作り（[L854](https://github.com/alopex-db/alopex/blob/62e890258a775a33f1e7d1fb823a6ac621938a88/crates/alopex-core/src/lsm/mod.rs#L854)）、単一ファイルを開いてヘッダーの版を検査し（[`container.rs` L422](https://github.com/alopex-db/alopex/blob/62e890258a775a33f1e7d1fb823a6ac621938a88/crates/alopex-core/src/lsm/container.rs#L422)、[`reader.rs` L140](https://github.com/alopex-db/alopex/blob/62e890258a775a33f1e7d1fb823a6ac621938a88/crates/alopex-core/src/storage/format/reader.rs#L140)）、新しい版のファイルなので失敗する。旧版が残すのは `X.alopex.lock` と空の `X.alopex.d/` だけで、`X.alopex` には何も書かない。この 2 つは、新しい版の次の close が消す（O8）。close がロックを待たずに取れなければ、旧版が動いているので消さない（`keep_old_lock` の反例は、消さないと単一ファイルに戻らないことを示す。逆に旧版のロックを無視して消すと、旧版が作り直したロックファイルの上で旧版と新しい版が同時に動ける）。v0.8.17 はロックファイルを意図して消さない（[`lock.rs` L163–L164](https://github.com/alopex-db/alopex/blob/62e890258a775a33f1e7d1fb823a6ac621938a88/crates/alopex-core/src/lsm/lock.rs#L163-L164)）。その理由は、ロックファイルを消すと別のプロセスが新しい inode をロックできることにある。新しい版は、ロックファイルの名前を消す前に必ず `X.alopex` の排他のロックを持ち、ロックの後に名前の先を確かめ直す（O3）ので、この問題は起きない。旧版の open がヘッダーの検査で止まるまでの間はモデルの外で、ここで論じた。

v0.8.7 以前の版は単一ファイルを作らず、新しい版の `X.alopex` を見ないので、同時に動くことを締め出せない（§17）。

- 旧規則で集合に入るファイルが読めない場合は、何も書かず何も消さずに open を失敗させ、どのファイルが読めないかをエラーに含める。v0.8.17 はサイドカーの読めない `.sst` を警告して飛ばす（[`lsm/mod.rs` L2217–L2222](https://github.com/alopex-db/alopex/blob/62e890258a775a33f1e7d1fb823a6ac621938a88/crates/alopex-core/src/lsm/mod.rs#L2217-L2222)）が、消さない。採る手順は (7) で `X.alopex.d/` を消すので、飛ばすとそのファイルを失う。そのため旧版より厳しくする。
- 旧形式を採ったことの正しさは、旧規則の読み手が返す行と、採った後の `X.alopex` が返す行が一致することで確かめる。期待値は旧規則の読み手から独立に作り、採る手順から作らない。欠けた行と、選ばなかった方から余分に現れた行の両方を検出する（§13.1）。
- `#920` の未公開ブランチ（`perf/920-read-opt`）が書いた表プロパティ `int_pk` / `int_pk_migrating` は公開版の形式ではないため、互換の対象にしない（§14 決定 8）。

### 5.8 ブロックファイルの境界と失敗の扱い

L1 の中に、`X.alopex` への読み書きの唯一の入口となる trait を置き、本番とテストで同じコードを通す。表の書き手は、表をこの入口が渡すブロックの範囲（`extent`）に書き、ファイルの名前を持たない（S8）。読み手は `extent` の位置から読む。

```rust
pub trait BlockFile: Send + Sync {
    /// ブロックの範囲を読む（pread）
    fn read_at(&self, block: BlockId, offset: u32, buf: &mut [u8]) -> Result<(), FileError>;
    /// ブロックの範囲に書く（pwrite）。同期はしない
    fn write_at(&self, block: BlockId, offset: u32, data: &[u8]) -> Result<(), FileError>;
    /// ファイルの内容を同期する（fdatasync）
    fn sync(&self) -> Result<(), FileError>;
    /// ファイルを伸ばし、同期する（§5.4）
    fn grow(&self, blocks: u64) -> Result<(), FileError>;
}

pub enum FileError {
    /// 何も変えていないことが分かっている失敗
    NotApplied(io::Error),
    /// 書いた範囲のどこまで届いたかが分からない失敗
    Partial(io::Error),
    /// 同期の失敗。何が耐久化されたかが分からない
    Durability(io::Error),
}

/// テスト用: 各 write_at と sync の前後で、失敗・部分書き込み・強制終了・電源断を注入し、
/// 同期していないブロックごとに「古い」「新しい」「途中まで」を選んで残す
pub struct FaultInjectingFile<F: BlockFile> { /* ... */ }
```

名前の操作（ロック、巻き戻し用のジャーナルの作成と削除、`X.alopex.new` の rename、`lsm.wal` の削除、ディレクトリの同期、旧形式の名前の削除）は、開く手順と閉じる手順（O1〜O10）だけが行う。運転中の書き込みは名前を変えない。

| 失敗 | 扱い（手本） |
|---|---|
| ジャーナルの書き込みの `Partial`、同期の `Durability` | L2 を停止状態にし、以後ジャーナルに書かない（S9、§6.1）。壊れたブロックの後ろに次の記録を書くことはない。再オープンの F8 が、チェックサムの合う最後の記録までを使う |
| 表のブロック・チェックポイントの書き込みか同期の失敗 | 版の書き手を停止状態にする。再試行しない（S9）。前のチェックポイントはそのまま残っている（F6 は古い方の枠にだけ書く）ので、再オープンはそこから続ける |
| Flush・Compaction の出力の書き込みの失敗 | 出力を版に入れない。出力のブロックは `pending_outputs` から外れて空きに戻る（F5） |
| ファイルの伸長（`grow`）の失敗 | 版の書き手を停止状態にする。伸ばした部分はどのチェックポイントにも載っていないので、再オープンは前の `block_count` で読む |
| 開く手順（O1〜O7、O9、O10）の失敗 | open を失敗させる。確定点（O4 (5) か (6)、O6 (5)）の前なら旧形式がそのまま正本で、次の書き込み用の open がジャーナルから元に戻すか、写し直す（O7 (e)、(f)）。後なら新しい `X.alopex` が正本で、次の書き込み用の open が残りの手順を終える（O7 (d)）。O6 の rename の後の親ディレクトリの同期の失敗も、確定点の前の失敗として扱う |
| ジャーナルを読む I/O エラー、O10 の同期の失敗 | open を失敗させ、何も消さない（O7 (a)、O10）。ジャーナルを壊れたものとして消すと、巻き戻すべきファイルを残す（`delete_unreadable` の反例） |
| close のチェックポイントの失敗 | close を失敗させ、ハンドルを停止状態にする。ファイルは前のチェックポイントとジャーナルで正しく開ける（F8）。ロックはプロセスの終了で外れる。`X.alopex.lock` が残っていれば、次の close が消す（O8） |

同期の失敗の後に再試行して成功を返すことはしない（S9。fjall は同期の失敗の後の書き込みを拒否する）。停止状態の部品は、再オープンでだけ元に戻る。

### 5.9 障害モデルと規則の検証

設計の正しさは、TLA+ のモデルで確かめる（§13.6）。モデルは、この節の障害の下で、§5.2 の F1〜F8 と §3.3 の O1〜O10 を遷移として実行し、到達できるすべての状態で不変条件が成り立つことを TLC で調べる。

**障害モデル。** r11 は K を P の特別な場合として含めたが、それでは「強制終了の後に開き、その途中で電源断」という順序を作れなかった（レビュー指摘。§0.4）。r12 は K と P を別の遷移にし、どの順にも何回でも（上限まで）起こせる。

| 記号 | モデル | 停止後に残るもの | モデルでの扱い |
|---|---|---|---|
| K | プロセスの強制終了 | 完了したシステムコールの結果はすべてページキャッシュに残る。同期していないものは媒体にはまだない | `Kill`（SingleFileStore）、`Crash`（SingleFileOpen）。メモリの状態だけを失い、キャッシュと媒体の区別は残す |
| P | 電源断・OS の停止 | 同期済みのブロックは残る。同期していないブロックは、ブロックごとに独立に、古い内容・新しい内容・途中まで（チェックサムが合わない）のどれかになる。チェックポイントの枠も同じ。名前の操作（作成、削除、rename）は、ディレクトリを同期していなければ、前の状態か後の状態のどちらかになる | `Crash`（SingleFileStore）、`PowerLoss`（SingleFileOpen）。同期していないブロックと名前の組み合わせをすべて探索する |
| W | 書き戻しの失敗 | 同期が失敗を返し、何が耐久化されたかが分からない | モデルにはない。S9 により部品を止め、以後その状態で書かない。止まった後の状態は P と同じ扱いで再オープンする |
| R | 読み取りの I/O エラー（ジャーナル） | 何も変わらない | `JournalReadError`（SingleFileOpen）。open を失敗させる |

前提は 1 つで、あるブロックへの書き込みが、同期の有無にかかわらず、**他のブロックの内容を変えない**ことである。媒体が壊しうる単位はセクタの単位なので、ブロックはセクタの単位の倍数にし、ジャーナルの同期のまとまりと旧形式の先頭の書き直しは、セクタの単位で扱う（F1、O4。S15）。この前提は本書が置くもので、§13.1 の前提の試験で環境ごとに確かめる。

**規則とモデルの対応。** 各規則を 1 つ外した構成（`formal/tla/storage/unsafe/`）で TLC を走らせると、下の不変条件の反例が出る。規則がどれも、どれかの性質に必要であることの確認である。

| 規則 | モデルの遷移 | 外したときに破れる不変条件 | 外した構成 |
|---|---|---|---|
| F2 応答の条件（同期済み・チェックポイントに載ったブロック） | `Ack` | `AckedSurvive` | `ack_unreserved` |
| F3 ジャーナルのブロックの予約 | `Reserve` | `AckedSurvive` | `ack_unreserved` |
| F5 版に載ったブロックを再利用しない | `Write`、`Flush`、`Compact` の空き | `AckedSurvive` | `reuse_durable` |
| F5 書いて同期していないチェックポイントのブロックを再利用しない | `Checkpoint` と `SyncMeta` の間の `Compact`、`Flush` | `AckedSurvive` | `reuse_pending` |
| F5・F7 読み手の版のブロックを再利用しない | `ReaderOpen`、`Compact` | `ReaderStable` | `reuse_reader` |
| F5 取り込んだ表を、commit 記録がジャーナルにある間は再利用しない | `IngestCommit`、`Flush`、`Compact` | `AckedSurvive` | `ingest_unheld` |
| F6 表を同期してからチェックポイントを書く | `Checkpoint`、`SyncMeta` | `RecoverOpens` | `table_unsynced` |
| F8 再オープンで Flush とチェックポイントを書いてから書き込みを受ける | `Restart` | `AckedSurvive` | `no_open_flush` |
| F8 再オープンでまずファイルを同期する | `Restart` | `RecoverOpens`、`AckedSurvive` | `no_open_sync`、`no_open_sync_acked` |
| F1・F8 記録の epoch | `Restart`（`Replay`） | `NoResurrection` | `no_epoch` |
| S10 取り込んだ表を同期してから commit 記録を書く | `IngestStage`、`IngestCommit` | `AckedSurvive` | `ingest_unsynced` |
| S17 取り込みの時刻をチェックポイントに持つ | `Checkpoint`、`Restart` | `CommitOrderPrefix` | `no_ingest_ts` |
| D3 取り込んだ表は次の Flush で表の一覧に入れる | `IngestCommit`、`Flush` | `CommitOrderPrefix` | `ingest_early_tabs` |
| O3 ロックの後に名前の先を確かめ直す | `Recheck` | `OneWriter` | `no_recheck` |
| O4 ヘッダーを書き直す前にジャーナルを書く | `Adopt` | `DataReachable` | `no_journal` |
| O4 ジャーナルと親ディレクトリを同期する | `Adopt` | `DataReachable` | `no_journal_sync` |
| O4 先頭のセクタの単位全体を退避する | `Adopt`、`PowerLoss`、`Rollback` | `DataReachable` | `journal_header_only` |
| O4 確定点の前にファイルを同期する | `Adopt` | `DataReachable` | `no_sync_before_commit` |
| O4 稼働中のサイドカーがあれば `lsm.wal` の削除を確定点にする | `Adopt` | `NoStrandedSidecar`（確定の後に旧版が再開できるサイドカーが残る。r11 の穴） | `journal_commit` |
| O4・O6 `lsm.wal` を消した後に `X.alopex.d/` を同期する | `Adopt`、`Copy` | `NoStrandedSidecar` | `no_side_sync` |
| O4 ジャーナルを消した後に親ディレクトリを同期してから旧形式を消す | `Adopt` | `AckedSurvive` | `no_dir_sync` |
| O4 確定点の後に旧形式を消す | `Adopt` | `DataReachable` | `drop_legacy_early_adopt` |
| O4 稼働中のサイドカーがあれば、単一ファイルの行を集合に入れない | `Adopt` | `NoResurrection` | `keep_container_rows` |
| O5 書き込み用の open で、移行の残りの `X.alopex.new` を消す | `Clean` | `SingleFileAtRest` | `keep_leftover` |
| O6 `X.alopex.new` をロックしてから rename する | `Copy` | `WriterHoldsLock` | `no_lock_new` |
| O6 rename の後に親ディレクトリを同期してから確定する | `Copy` | `DataReachable` | `no_rename_sync` |
| O6 確定点の後に旧形式を消す | `DropEarly` | `DataReachable` | `drop_legacy_early` |
| O7 巻き戻しでファイルを元の長さに切り詰める | `Rollback` | `DataReachable` | `no_truncate` |
| O7 ジャーナルの識別（inode と中身）が同じファイルだけを扱う | `Decide`、`Rollback` | `AckedSurvive` | `no_journal_ident` |
| O7 読めないジャーナルを消さない | `JournalReadError` | `DataReachable` | `delete_unreadable` |
| O8 close でロックファイルの名前を消す | `Close` | `SingleFileAtRest` | `keep_old_lock` |
| O9 旧形式の名前がある間は `X.alopex.lock` もロックする | `Recheck`、`LockLegacy` | `OldAlone` | `no_legacy_lock` |
| O10 書き込み用の open で、判断の前に同期する | `OpenSync` | `NoStrandedSidecar` | `no_open_sync` |

F4（Flush）と F7（読み手が版を持つ）は、モデルの遷移そのもので、外した構成は作らない。F5 のうち `pending_outputs` の守りはモデルにない。モデルでは出力を書くことと版に入れることが 1 つの遷移で、その間がないからである（§13.6）。O1、O2（ロックの対象と種類）は `OneWriter`、`NoReaderBesideWriter` の正常系で確かめる。O5 は r12 の途中で一度外したが、旧形式を採った後の片付けの途中の電源断で `X.alopex.new` が戻る経路をモデルが見つけたので、戻した（§0.4）。

## 6. L2 MVCC とトランザクション

### 6.1 commit パイプライン（唯一の論理確定点）

すべての論理変更は、L2 の commit パイプラインを通って一度だけ確定する。

```text
commit(txn):
  直列化区間に入る
    1. 読み取り集合と書き込み集合の競合を検証する。読み取り集合には、スキーマ世代キー（§7.3）、
       要求記録キー（§6.4）、取り込むキー範囲（範囲の読み取り。§5.3）、
       クラスタでは capability epoch と所有者キー（OwnerGrant との照合。§10.1）を含む。
       取り込みを含む commit は、L1 の IngestReady を確かめる（§5.3）
    2. commit_ts と commit_lsn を採番する（外部時刻が与えられていればそれを検証して使う、§6.4）
    3. commit 記録をジャーナルに書いて同期する（F1、F2）   ← ここで確定
       { commit_lsn, commit_ts, TxnKind, 書き込み集合（論理差分ログ §6.5 と要求記録を含む）,
         FileIngest[], 適用位置[] }
    4. MemTable に適用し、FileIngest があれば L1 の版の書き手が取り込みの版を永続化する（§5.3）
    5. applied_lsn を commit_lsn に進め、公開時刻 visible_ts を commit_ts に進める
  直列化区間を出て、応答する   ← 取り込みも導入の後に応答する（§5.3）
```

- **可視条件は `commit_ts <= read_ts` である。** 新しい読み手の `read_ts` は `visible_ts` 以下から取る。`visible_ts` は手順 4 がすべて終わってから進むので、適用途中の状態はどの読み手にも見えない。
- 手順 3 より前に失敗した場合、何も見えず、何も確定していない。
- **手順 3 の追記が部分的に書かれて失敗した場合、全部届いたかが分からない失敗の場合、同期が失敗した場合、または手順 4 が失敗した場合**、その commit は確定している可能性がある（§5.8 の `FileError::Partial` と `FileError::Durability`）。L2 は停止状態になり、`visible_ts` を進めず、以降の commit を受け付けない（読み取りは `visible_ts` 以下で続けられる）。再試行で成功扱いにはしない（S9）。再オープンの回復がジャーナルを再生し、回復の Flush とチェックポイントで状態を揃える（F8）。呼び出し元には「結果不明」を返し、要求記録（§6.4）で後から結果を確かめられるようにする。**停止状態の間はジャーナルに書かない。** 壊れた記録の後ろに次の commit を書いて応答すると、再起動時に壊れた記録で再生が止まるので、応答済みの commit が消える。末尾を確立し直すのは再オープンだけで、回復は壊れた記録の前までを再生し、新しい epoch で Flush とチェックポイントを書いてから commit を受け付ける（F8）。
- 二次インデックス、FTS、HNSW の確定済みの内容、カタログ、ジョブ状態、再開点、論理差分、要求記録はすべて書き込み集合に含まれる。L5 の索引登録が失敗したら commit 自体を失敗させ、表だけが見える状態は作らない。
- **範囲の読み取り。** 読み取り集合のキー範囲は、読んだ時点にあったキーだけでなく、その範囲に後から確定したすべての書き込みと競合する（phantom を防ぐ）。取り込みは取り込むキー範囲の全体を範囲の読み取りとして入れるので、並行した INSERT との順序が必ず決まる。
- **`applied_lsn`。** L2 は、手順 4 まで終わった commit の連続した最後の位置を `applied_lsn` として L1 に渡す。Flush の版は `flushed_lsn <= applied_lsn` でなければ反映しない（§5.4）。手順 3 が終わって手順 4 が終わっていない commit を、Flush が「反映済み」として扱うことはない。
- **停止状態での物理変更。** 停止状態の間は、Flush、Compaction、取り込んだ表を版に入れること、チェックポイント、ジャーナルのブロックの再利用をすべて行わない。適用が途中の commit を含む MemTable を表に書くことも、その commit の記録があるジャーナルのブロックを再利用することもない。close は何も書かずに失敗を返す（§5.8）。状態を揃えるのは再オープンの回復だけである。
- 物理変更（§5.4）はこのパイプラインを通らない。物理変更は論理内容を変えないので、可視性の判断に関わらない。

### 6.2 ReadView の取得

読み取りの開始は 1 つの操作で、読み取り時刻と、その時刻で読むべき MemTable と版の組、必要なら Range の適用位置をまとめて取得する。

```rust
pub struct ReadView {
    pub read_ts: u64,
    pub pin: SnapshotPin,             // Drop で解除する
    pub sv: Arc<SuperVersion>,        // { memtables, immutables, version }
    pub applied: Vec<AppliedPosition>,// { range_id, epoch, applied_index, closed_ts }。単一ノードでは空
}

/// v0.9 のための予約: follower read などで、読む前に満たすべき Range の適用位置
pub struct RangeReadRequirement {
    pub range_id: u64,
    pub epoch: u64,
    pub min_applied_index: u64,
    /// 読み手が見なければならない更新（min_applied_index の commit）の commit_ts
    pub required_write_ts: u64,
}

pub enum ReadError {
    BelowSafePoint,                                // read_ts < gc_safe_point。上位は失敗を返す
    ReadTsTooOld { range_id: u64, epoch_start_ts: u64 }, // read_ts がこの Range の現 epoch の開始より前。再試行しても変わらない
    ReadTsBelowRequiredWrite { required_write_ts: u64 }, // 固定した read_ts では必要な更新が見えない。待っても直らない
    NotYetApplied { range_id: u64, applied: u64 }, // 適用位置が足りない。上位は待つ
    NotYetVisible { visible_ts: u64 },             // read_ts > visible_ts。上位は待つ
    EpochMismatch { range_id: u64, current: u64 }, // 上位は経路を引き直す
}

impl Mvcc {
    /// SuperVersion の切り替え（Flush の導入）と同じロックの下で、
    /// 時刻の採番・pin の登録・SuperVersion の取得を行う
    pub fn begin(&self) -> ReadView;
    /// 外部から読み取り時刻を指定する（§6.4）。gc_safe_point との比較と pin の登録、
    /// 適用位置の照合を同じロックの下で行う
    pub fn begin_at(&self, read_ts: u64, ranges: &[RangeReadRequirement]) -> Result<ReadView, ReadError>;
    /// 適用の進み具合だけを待つ。可視性は約束しない（ReadView を返さない）
    pub fn wait_applied(&self, range_id: u64, epoch: u64, index: u64) -> Result<AppliedPosition, ReadError>;
}
```

- Flush は、新しい SSTable を含む版と、Flush 済みの MemTable を除いた MemTable 群を、新しい `SuperVersion` として同じロックの下で入れ替える（RocksDB の SuperVersion と同じ）。読み手が「古い版」と「Flush 後の MemTable」という食い違った組を持つことはない。
- 適用位置は、適用したエントリの内容と同じ commit 記録で KV に書かれる（§6.4）。`begin_at` は `visible_ts` 時点の適用位置を同じロックの下で読むので、照合した位置と読む状態が食い違うことはない。
- **`begin_at` は、必要な更新の時刻・読み取り時刻・閉じた時刻の 3 つを照合する。** 必要な更新が読み手に見えるには、`required_write_ts <= read_ts <= closed_ts` の両方が要る。r4 は `closed_ts >= min_commit_ts` だけを見たので、`read_ts` が必要な更新の時刻より古いと、適用位置の検査には通っても必要な更新が見えなかった（W6）。`begin_at` は次の順に検査する。
  1. epoch が違えば `EpochMismatch`（上位は経路を引き直す）。
  2. `read_ts` が現 epoch の開始より前なら `ReadTsTooOld`、`required_write_ts > read_ts` なら `ReadTsBelowRequiredWrite`。どちらも待っても直らない。上位は新しい read_ts で始め直すか、失敗を返す。
  3. `read_ts > visible_ts` なら `NotYetVisible`、適用位置が `min_applied_index` に達していないか、適用済みの位置の `closed_ts` が `read_ts` より小さければ `NotYetApplied`。どちらも上位は待つ。
- **適用の進み具合と可視性を別の API にする。** index まで適用されたことだけを知りたい呼び出し（複製の追い付きの確認など）は `wait_applied` を使う。`wait_applied` は `ReadView` を返さず、ある時刻での可視性を約束しない。CockroachDB の follower read も、比較の対象は要求する読み取りの上限の時刻である（[replica_follower_read.go L53–L66](https://github.com/cockroachdb/cockroach/blob/11147ab57483aac4cbd8bf18193ff0492f409db6/pkg/kv/kvserver/replica_follower_read.go#L53-L66)）。
- `closed_ts` は、leader がその index までのエントリに付けて送る「これ以下の commit_ts の commit は、この index より後には出さない」という時刻で（CockroachDB の closed timestamp、TiKV の resolved ts と同じ）、適用位置と同じ commit 記録で KV に書く。L2 は、1 つの Range の中で `closed_ts` が単調に進むことと、適用するエントリの `commit_ts` が直前の `closed_ts` より大きいことを適用時に検証し、違反したエントリは適用せずに停止状態にする。したがって `closed_ts >= read_ts` の位置まで適用していれば、read_ts 以下の commit はすべて含まれている。
- `ReadView` は、それを使う最後のイテレータやキャッシュのロードが終わるまで保持する。`SnapshotPin` の Drop で pin が外れる。
- L1 は `ReadView` の中身を知らない。L1 が受け取るのは `gc_safe_point` の数値と、`Version` の参照カウントだけである。

### 6.3 保持の契約

§3.2 の契約を L2 の API にする。

```rust
pub enum RetentionHolder {
    ReadPin,                                    // 揮発。ReadView ごと
    Changefeed { feed_id: u64 },                // 永続。論理差分ログと MVCC 版
    DistributedTxn { txn_id: u128 },            // 永続。MVCC 版
    RangeReplica { range_id: u64, epoch: u64 }, // 永続。MVCC 版と適用位置以降
    Backup { backup_id: u64 },                  // 永続。MVCC 版
}

pub enum ReleaseEvidence {
    CheckpointAdvanced { ts: u64 },      // Changefeed
    GapRecorded { from_ts: u64 },        // Changefeed のみ
    TxnResolved { decision_key: Key },   // DistributedTxn: 永続化された commit / abort の決定
    TxnFenced { fencing_token: u64 },    // DistributedTxn: fencing 済みの abort
    TransferDone,                        // RangeReplica
    EpochRemoved { epoch: u64 },         // RangeReplica
    OwnerAborted,                        // Backup / RangeReplica
}

impl RetentionRegistry {
    /// gc_safe_point より古い ts は、比較と登録を同じロックの下で行って拒否する
    pub fn hold(&self, holder: RetentionHolder, ts: u64) -> Result<RetentionGuard, HoldError>;
    pub fn advance(&self, holder: &RetentionHolder, ts: u64) -> Result<()>;
    /// 種別ごとに受け付ける証拠が決まっている。合わない証拠は拒否する
    pub fn release(&self, holder: &RetentionHolder, evidence: ReleaseEvidence) -> Result<()>;
    pub fn mvcc_floor(&self) -> u64;
    pub fn changelog_floor(&self) -> u64;
    /// mvcc_floor まで回収を許可し、その値を永続化してから返す。単調にしか進まない
    pub fn authorize_gc(&self) -> u64;
    /// 回収済みの差分の境界（永続値）
    pub fn changelog_gc_floor(&self) -> u64;
    /// changelog_floor まで差分の回収を許可する。削除と changelog_gc_floor の更新を 1 つの commit にし、
    /// その commit と hold(Changefeed) の比較・登録を同じロックで直列化する
    pub fn authorize_changelog_gc(&self) -> u64;
}

pub enum HoldError {
    BelowSafePoint { gc_safe_point: u64 },          // MVCC 版がもうない
    ChangelogTruncated { available_from: u64 },      // Changefeed: 差分がもうない。所有者は gap を記録する
}
```

- 永続的な保持者の `hold` / `advance` / `release` は、KV の `__retention__/` への書き込みとして commit パイプラインを通す。証拠の検証（決定キーが確定済みか、fencing token が現行か）は、その commit の読み取り集合に入れて行う。
- `authorize_gc` が返した値だけが L1 と L6 に渡る。再起動後は、永続的な保持者の復元が終わるまで `authorize_gc` と `authorize_changelog_gc` は前回の永続値を返す（進めない）。
- `hold(Changefeed, ts)` は、`ts < changelog_gc_floor` なら `ChangelogTruncated` を返す。MVCC 版の下限（`gc_safe_point`）と差分の下限は別なので、どちらか一方の比較では足りない。
- v0.9 で使う保持者の実装はそれぞれの issue が所有する。単一ノードで最初に保持者を持つのは [#508](https://github.com/alopex-db/alopex/issues/508)（単一サーバーの Changefeed の checkpoint と retention）である。保持の上限を超えたときの扱いは §3.2 の表のとおりで、Changefeed だけが gap を記録して外せる（#508 の「retention 超過時は gap を明示」）。

### 6.4 外部時刻・Range の適用位置・要求記録（v0.9 のための予約）

クラスタ層の実装は本書の範囲外だが、次の境界を L2 に予約し、単一ノードの実装でも型として持つ。

| 境界 | 内容 | 使う issue |
|---|---|---|
| 外部時刻 | `begin_at(read_ts, …)` と `commit_at(commit_ts)`。時刻の供給元（Chirps の HLC / TSO）は L2 の外にあり、L2 は単調性と `gc_safe_point` 以上であることだけを検証する | #187、#274 |
| 適用位置 | Raft で適用したエントリの `(range_id, epoch, applied_index)` を、そのエントリが書いた内容と**同じ commit 記録**に含める。再適用は `applied_index` 以下を捨てることで冪等になる。読み手は `RangeReadRequirement` で必要な位置と時刻を渡し、未適用・未公開・epoch の不一致・古すぎる read_ts を区別して受け取る（§6.2） | alopex-db/alopex#440、#274 |
| 要求記録 | 下の契約で、再送された要求の二重実行を防ぐ | [#504](https://github.com/alopex-db/alopex/issues/504)、#275 |
| 移行の権限 | 段階の変更とバッチの commit 条件で、lease の取得時に受け取った `OwnerGrant` と現在の所有者キー・capability epoch を照合する（§10.1） | #187 |
| 保持者 | §6.3 の `Changefeed`、`DistributedTxn`、`RangeReplica` | #441、#508、#187、alopex-db/alopex#440 |

**順序の領域の契約。** commit パイプラインは、`commit_ts` と `commit_lsn` の採番、`visible_ts` の前進、MemTable と FIFO の Flush（§5.5 条件 4 の論証）、`gc_safe_point`、論理差分ログの `commit_ts` 順（§6.5）を、1 つの**順序の領域**の中で共有する。v0.9 では次のように決める。

- **1 つの L2 は 1 つの順序の領域である。** 領域の中では `commit_ts` が単調に増える順にだけ適用する。L2 は、直前に適用した `commit_ts` 以下の `commit_ts` を持つ適用を、外部時刻（`commit_at`）でも拒否し（`OutOfOrderApply`）、適用しない。したがって §5.5 の旧版除去の論証と、§6.5 の「ある時刻まで読んだ後に、それより前の時刻の差分が加わらない」ことは、Range の数によらず成り立つ。
- **複数の Range を 1 つの L2 に同居させる方式は、本設計では実現しない。** 同居させると、Range A の時刻 30 の後に Range B の時刻 20 が届く場合がある（Range ごとの index と `closed_ts` の条件は満たしても、領域の単調性を破る）。同居の方式は [#440](https://github.com/alopex-db/alopex/issues/440)（Multi-Raft の配置）で決める。その設計が満たすべき契約を、ここで固定する。
  1. 単調性は順序の領域ごとに保つ。領域をまたいで時刻の順を仮定する読み手（論理差分の購読、GC）は、各領域の安全な上限の最小値までしか進まない。
  2. 1 つの領域の中の適用は FIFO で、§5.5 条件 4 の前提（古い MemTable ほど小さい時刻）を保つ。
  3. 論理差分ログから安全に読み出せる上限は、その領域に属するすべての Range の `closed_ts` の最小値である。それより後は、より小さい時刻の差分が加わり得るので配らない。
- **契約試験。** 時刻が逆順に届く 2 つの Range を 1 つの L2 に適用すると、後の適用が `OutOfOrderApply` で拒否され、MemTable にも論理差分ログにも入らないことを確かめる（§13.2）。同居を実現する設計は、この試験を、上の 3 つを満たす形に置き換えて通す。

**要求記録の契約。** 要求のキーは `__requests__/<principal>/<db>/<request_id>`、値は `{ payload_hash, outcome, commit_ts, expires_at }` とする。

- 要求を実行するトランザクションは、要求キーを**読み取り集合と書き込み集合の両方**に入れる。初回と再送が同時に「未登録」を読んでも、両方が同じキーを書くので、後から commit する方は §6.1 手順 1 で競合になる。再試行した側は登録済みの記録を読む。
- 記録がない: 変更を実行し、同じ commit で記録を書く。
- 記録があり、`payload_hash` が一致: 変更を実行せず、記録した `outcome` を返す。commit 後に応答を失った場合もこれで結果を受け取れる。
- 記録があり、`payload_hash` が不一致: `PayloadMismatch` を返す。
- `expires_at` を過ぎた要求 ID: 記録は保持期間の後に回収されるので、要求 ID に含まれる発行時刻が保持期間より古いものは `RequestExpired` として拒否する（記録がないことを「未実行」と取り違えない）。
- 記録は KV のデータなので、Range とともに複製され、別の leader に再送しても同じ記録を読める。

### 6.5 論理差分ログ（CommitDelta）と Changefeed

Changefeed（[#507](https://github.com/alopex-db/alopex/issues/507) / #508 / #441）が再生する差分は、ジャーナルから後で作るのではなく、**commit と同じ確定点で論理差分ログに書く**。ジャーナルは物理状態の再生のためのもので、差分の履歴の保持には使わない。

| 責務 | 層 |
|---|---|
| 1 トランザクションの差分の内容を作る（論理表、行の論理 ID、before / after、DDL） | L4（実行器の書き込みバッファから、commit 要求の時に作る） |
| 差分を commit と原子的に永続化し、commit 順に並べ、保持と回収を行う | L2（中身は解釈しない） |
| どこまで読んだかを持ち、保持を宣言する | Changefeed の所有者（§3.2） |

- **差分の正規形。** L4 は、トランザクションの中で同じ行に起きた変更を 1 件にまとめる。before は、そのトランザクションが読み取り集合に入れて読んだ確定版で、§6.1 の競合検証により commit 直前の確定版と一致する。after は最終状態である。INSERT → UPDATE → DELETE のように before も after も「なし」になる行は出さない。DDL は文の順に、行の差分とは別の種類として出す。
- **書き込み先。** L2 は差分を `__changelog__/<commit_ts>` に、commit 記録の書き込み集合の一部として書く。1 トランザクションは 1 エントリで、エントリの境界がトランザクションの境界になる。位置は `commit_ts`（とエントリ内の順序）で、commit 順に並ぶ。
- **取り込み。** 一括投入のトランザクションは、取り込むキー範囲にある既存の行を読み取り集合に入れる。L4 はその before と、取り込むファイルの行を after として差分を作る。既存の行がない範囲なら INSERT だけになる。ファイル番号とキー範囲だけから差分を推定することはしない。
- **出さないもの。** `TxnKind::Reorganization`（移行のバックフィル、旧物理 ID の回収）は差分を出さない。移行中の二重書きでは、L4 が論理行として 1 件だけ出す。Flush、Compaction、close は commit 記録を作らないので差分に現れない。
- **保持。** 差分ログは KV のデータなので、Flush・Compaction を通って `X.alopex` の表に入る。ジャーナルのブロックを再利用しても、close しても、`changelog_floor` より新しい差分は残る。L2 は `changelog_floor` より古いエントリだけを、`changelog_gc_floor` の更新と同じ commit で削除する（§6.3）。

## 7. L3 スキーマ世代

### 7.1 世代付きカタログ

- 世代は**表ごと**に持つ。DB 全体の単一世代にはしない（無関係な表の DDL で他の表の書き手が競合にならないように）。
- 表の定義（列、インデックス、行配置、移行の段階）は `__catalog__/table/<table_id>` に、世代は `__catalog__/table/<table_id>/version` に KV として保存する。DDL と移行の段階の切り替えは、世代キーを書く論理変更として commit パイプラインを通す。
- L3 は、表の行配置ごと、インデックスごとに**物理 ID**（`u32`、再利用しない）を割り当てる。v0.8.x で作られた表の既存の `table_id` と `index_id` は、そのまま最初の世代の物理 ID になる（データの変換はない）。

```rust
pub struct TableDef {
    pub table_id: TableId,             // 論理 ID。公開面から見える
    pub version: u64,
    pub layouts: Vec<PhysicalLayout>,  // 移行中だけ 2 つ（§10.1）
    pub migration: Option<MigrationState>,
    /* 列、インデックス定義など */
}

pub struct PhysicalLayout {
    pub physical_id: u32,              // 行キーの table_id 位置に入る値
    pub kind: RowLayout,               // RowId（採番）| IntPk（主キー順）
    pub role: LayoutRole,              // Read | WriteOnly | ReadWrite
    pub indexes: Vec<(IndexId, u32)>,  // 論理インデックス → 物理インデックス ID
}
```

### 7.2 SchemaSnapshot

```rust
/// トランザクションが見る定義: 読み取り点で解決した各表の世代 + 自分の未確定 DDL
pub struct SchemaSnapshot {
    read_ts: u64,
    resolved: Mutex<HashMap<TableId, Arc<TableDef>>>,  // 初めて触れたときに read_ts で解決
    overlay: CatalogOverlay,
    deps: Mutex<HashSet<TableId>>,                      // 依存した表（§7.3）
}
```

- SQL の実行、キー変換（L4）、派生インデックス（L5）はすべて `SchemaSnapshot` を受け取り、共有カタログを直接見ない。
- 表の定義を解決したら、その表を `deps` に登録する。0 件の UPDATE / DELETE、SELECT … FOR UPDATE、INSERT … SELECT の参照先も、解決した時点で登録される。

### 7.3 commit 時の検証（世代キーを競合検出に含める）

- commit パイプラインの手順 1（§6.1）で、`deps` の各表の世代キー `__catalog__/table/<id>/version` を読み取り集合に加えて検証する。読み取り時刻より後に世代キーを書いた commit があれば、通常の書き込み競合として再試行できる競合を返す。0 件更新の成功は返さない。
- 検証と commit 記録の追記は同じ直列化区間で行うので、「検証の後、適用の前に DDL が確定する」順序は存在しない。
- DDL は世代キーを書くので、同じ表に依存して並行している DML とは、後に commit する方が競合になる。
- この競合の形は、v0.9 のクラスタ層で世代の不一致を返す契約（#187）と揃える。

### 7.4 同時に存在する世代の数

- **読み手が使う世代の数に上限はない。** 読み手は `read_ts` でカタログを読んで世代を解決するので、何世代前の定義でも MVCC で読める。読み手が見る旧世代のデータは `gc_safe_point` が保持する（§6.3）。
- **書き手が commit できるのは現在の世代だけ。** 古い世代で書いた変更は §7.3 で競合になるので、世代の数を制限して書き手を守る必要はない。
- 共有カタログキャッシュの容量は性能のための上限で、正しさに関係しない。追い出された世代は、必要になったら `read_ts` で読み直す。
- 複数ノードで「同時に有効な世代は隣り合う 2 つまで」を保証する仕組み（CockroachDB の descriptor lease と `WaitForOneVersion`、F1 の 2 状態規則）は v0.9 のクラスタ層の責務とし、本書では DDL の commit がその待機を挟める位置（§6.4 の外部時刻と同じく L2 の外からの要求）だけを予約する。

## 8. L4 行コーデック

### 8.1 キー体系

物理キーの形式は現行の `CanonicalRowKey` を維持し、`table_id` の位置に**物理 ID**を入れる。

```text
Row key:   0x01 | physical_id (u32 BE) | handle (u64 BE)
Index key: 0x02 | physical_index_id (u32 BE) | encoded_value(s) | handle (u64 BE)
```

| 行配置 | handle の値 | 順序 |
|---|---|---|
| `RowId`（v0.8.x） | 採番した RowID | 挿入順 |
| `IntPk` | 整数主キーの符号ビットを反転した値 | 主キー順 |

- 新旧の配置は物理 ID が異なるので、別の行のキーが同じ handle の値になっても衝突しない。例えば旧配置で RowID 5 の行 A と、新配置で主キーが −9223372036854775803（handle 5）の行 B は、`0x01|旧ID|5` と `0x01|新ID|5` になる。旧世代の読み手は旧 ID の空間だけを読むので、B を A と取り違えることはない。
- 現行の移行が行っている、同じ物理キー空間の中での付け替えの連鎖・循環の処理は不要になる。
- TiDB の tablecodec も、物理的な表（パーティション、TRUNCATE 後の表）ごとの ID をキーの一部にしている。

### 8.2 API

```rust
/// (表, 世代, 主キー) と行ハンドル・物理キー・外部 ID の対応を決める唯一のモジュール
impl RowCodec {
    /// 書き込み先。移行中は Write 役割の全配置を返す（§10.1）
    pub fn write_targets(s: &SchemaSnapshot, t: TableId, row: &[SqlValue]) -> Result<Vec<RowKey>>;
    /// 読み取り元の配置（Read 役割の 1 つ）
    pub fn read_layout(s: &SchemaSnapshot, t: TableId) -> Result<&PhysicalLayout>;
    /// 主キー条件をアクセス計画に変換する（境界の加減算はここだけ）
    pub fn plan_pk(s: &SchemaSnapshot, t: TableId, pk: PkRange, order: Order) -> Result<KeyAccessPlan>;
    /// 行ハンドル → 公開する ID
    pub fn external_id(s: &SchemaSnapshot, t: TableId, h: RowHandle) -> Result<ExternalRowId>;
    /// 公開した ID → 行ハンドル（旧配置で採番済みの handle も含む）
    pub fn handle_for_external(s: &SchemaSnapshot, t: TableId, id: &ExternalRowId) -> Result<RowHandle>;
}

pub enum KeyAccessPlan {
    /// IntPk 配置: 主キー順 = 物理順。降順 LIMIT もこの範囲の逆走査で押し込める
    Direct(RowKeyRange),
    /// 主キーの一意インデックスがある: インデックスを引いて行を読む
    ViaIndex { index: u32, range: IndexKeyRange },
    /// RowId 配置でインデックスがない: 全走査して絞り込み・整列する
    ScanFilter { range: RowKeyRange },
}

pub enum ExternalRowId {
    Pk(SqlValue),     // 表に属する行の主キー
    RowId(u64),       // 主キーのない表の RowID
    Raw(Vec<u8>),     // 表に属さない HNSW（直接 API）の任意バイト列。L4 は変換しない
}
```

- すべての関数が `SchemaSnapshot` を必須引数にとり、確定済みカタログを直接見る経路を持たない。`flip_row_key_sign` と配置の判定は RowCodec の内部に移し、alopex-embedded と alopex-server からの直接呼び出しは削除する。
- `RowId` 配置では主キー順と物理順が一致しない（主キー 30、10、20 の順に挿入すると RowID は 1、2、3）。そのため `plan_pk` は `Direct` を返さず、`ViaIndex` か `ScanFilter` を返す。実行器は計画の種類を見て、降順 LIMIT を物理走査に押し込めるかを決める。
- 表に属さない HNSW の直接 API（[`lib.rs:1482-1507`](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/crates/alopex-embedded/src/lib.rs#L1482-L1507)）のキーは `ExternalRowId::Raw` として素通しし、行配置の移行の影響を受けない。

## 9. L5 派生インデックス

### 9.1 行ハンドルでの記録

二次インデックス、FTS、HNSW は、行の参照を行ハンドルで、物理インデックス ID ごとに記録する。公開面に返すときの ID 変換は RowCodec（L4）に任せ、FTS の内部 `row_id` などを公開しない。インデックスの更新は、行の変更と同じトランザクションで commit パイプラインを通る（§6.1）。

### 9.2 共有キャッシュの公開条件

```rust
pub struct DerivedCacheKey {
    pub physical_index_id: u32,
    pub content_ts: u64,   // このインデックスを最後に変更した commit の commit_ts
}
```

- `content_ts` は、読み手の `read_ts` で読んだインデックスのメタデータ（最後に変更した commit の時刻）から決まる。同じ `content_ts` のグラフは、どの読み手から見ても同じ確定済みの内容である。
- **共有キャッシュに置けるのは確定済みの内容だけ。** トランザクションの中で変更したグラフ（未確定の upsert を含む）はトランザクションローカルに持ち、共有キャッシュには登録しない。rollback したトランザクションのグラフは捨てる。T1 がローカルで変更して rollback し、T2 が同じインデックスを読む場合、T2 は確定済みの `content_ts` のグラフだけを見る。
- 時間のかかるロードは、開始時に解決した `content_ts` で登録する。ロード中に新しい commit があっても、ロード結果は元の `content_ts` にだけ登録され、新しい `content_ts` の読み手には使われない。
- 現行の `hnsw_cache_epoch`、`hnsw_cache_gate`、`table_info_cache_epoch` による個別の無効化は、このキーに置き換える。[トランザクションローカルな HNSW キャッシュの公開](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/docs/hnsw-transaction-cache-publication.md)の条件（commit 済みの内容だけを公開する）はこの規則に含まれ、維持する。
- hnswlib のラベル表は外部ラベルと内部ノードの対応づけの参考にするが、MVCC の公開条件は上の規則で決める。

### 9.3 行ハンドルが変わるとき

行配置の移行で行ハンドルが変わる場合、新しい配置には新しい物理インデックス ID を割り当て、インデックスの内容を新しい ID の下に作る（§10.1）。旧 ID のインデックスとキャッシュは旧世代の読み手だけが使い、旧物理 ID の回収と一緒に回収する。キャッシュ済みのグラフに新しい変換を当てる経路はない。

## 10. L6 ジョブと保守

### 10.1 行配置の移行ジョブ

移行の各段階は、表の世代として commit する（F1 のオンラインスキーマ変更の中間状態、TiDB の DDL reorg と同じ考え方）。

| 段階 | 世代 | 読み取り元 | 書き込み先 | 移る条件 |
|---|---|---|---|---|
| 開始前 | G0 | 旧 | 旧 | 移行の開始（DDL と同じ論理変更）で、新しい物理 ID を割り当て G1 を commit |
| 二重書き（Backfilling） | G1 | 旧 | 旧 + 新 | バックフィルの再開点が範囲の終わりに達し、それが commit されている |
| 切り替え（Switched） | G2 | 新 | 新 | `gc_safe_point` が G2 の commit_ts を越える（旧を読む読み手と保持者がいない） |
| 回収（Cleanup） | G3 | 新 | 新 | 旧物理 ID の範囲を回収し、G3 を commit |
| 完了 | G3 | 新 | 新 | — |

- **旧形式の書き手を止める時点は G1 の commit である。** G0 で書き始めたトランザクションは、G1 の commit の後に commit しようとすると、世代キーの競合（§7.3）で失敗する。G1 の書き手は RowCodec の `write_targets` に従い、INSERT、UPDATE、DELETE、主キーの変更（旧ハンドルの削除と新ハンドルの挿入）を新旧両方に反映する。
- **バックフィルのバッチは通常の論理変更（`TxnKind::Reorganization`）である。** バッチは旧配置の範囲を読み取り集合に入れて読み、新配置へ書き、インデックスの内容と再開点を同じ commit で書く。読んだ後に通常の書き手が同じ行を変更して先に commit していれば、バッチは競合になって読み直す。新配置にすでにある行（G1 の書き手が書いたもの）は、旧配置の版より新しいので上書きしない。
- **切り替えの前提は全範囲の完了である。** 再開点が範囲の終わりに達していなければ G2 を commit しない。
- **旧物理 ID の回収は、旧を見る読み手と保持者がいなくなってからである。** L6 は `gc_safe_point` で時期を判断し、L1 に `Reclaim`（`dropped_physical_ids` を加えた版）を依頼する。L1 は旧 ID の範囲を含むファイルを、Compaction の中で読み捨てる（範囲の削除）。
- ジョブの状態と再開点は KV に永続化する。強制終了の後は、open 時にジョブ状態を読んで再開点から続ける。

- **移行の権限（v0.9 のための予約）。** 所有権は lease を取得した時点で受け取る `OwnerGrant { job_id, token, capability_epoch }` で表す。段階の変更とバックフィルのバッチは、表の世代キーと、移行ジョブの所有者キー `__jobs__/<job_id>/owner` と capability epoch のキーを読み取り集合に入れ、L2 の commit 条件で**現在の所有者キーの token と capability epoch が、手元の `OwnerGrant` と一致すること**を照合する。一致しなければ `FencedOut` を返して commit しない。
  - 所有者キーを commit の時に読み直して、その値を自分の権限として使うことはしない。r3 は「読んだ token が現在値と一致すること」を条件にしていたため、所有権を移された古い所有者が新しいトランザクションで新しい token を読むと通ってしまった（W7）。
  - `OwnerGrant` は lease の取得でだけ作られ、再試行や読み直しでは更新されない。`FencedOut` を受けた所有者はジョブを止め、lease の取得からやり直す。
  - 所有者を移すときは新しい token を書く commit を行う。capability epoch（#187 の capability intersection を確定した結果）も同じ方法で照合し、新形式の書き込みの前に capability が確定していることを commit 条件にする。
  - 単一ノードでは所有者はローカルの 1 つで、capability は常に満たされる。lease の実装は #187 に残す。

### 10.2 保守ワーカー

- Compaction と回収の要否は、L1 の保守ワーカーが**版の状態から**判断する（レベルの大きさ、削除マーカーの密度、`legacy_excluded` と `dropped_physical_ids` の有無）。要求を別に記録しなくても、再起動後に版を見れば同じ要求が再発見される。
- 移行ジョブは Compaction を呼ばない。上位レイヤーが渡すのは「進めてよい」というヒントだけである。
- Compaction の失敗はワーカーが記録して再試行する。表のブロックとチェックポイントの書き込み・同期の失敗（§5.8）だけは再試行せず、停止状態にする。

### 10.3 同期 API との関係

- 移行ジョブと保守ワーカーは背景のワーカーで実行し、`flush` / `close` などの同期 API の中でバッチを実行しない。同期 API に時間枠を与えて「残り時間で次のバッチを始めるか」を判断する方式は、1 回の同期で枠を超えうるため採らない。
- `flush` は自分の MemTable の耐久化（Flush の版の永続化）だけを待つ。
- `close` は実行中のバッチを中止（トランザクションの abort）して待ち、Flush とチェックポイントを書いてロックを外す（O8）。中止したバッチは次の open で再開点から続く。`close` の所要時間は、MemTable の Flush と abort の時間で決まり、DB の大きさにも移行の残量にも依存しない。

## 11. レビュー指摘との対応

§11.1〜§11.5 の節番号と記号（Op、Cl、Rc、W など）は、それぞれのレビューを受けた版のものである。各版の本文はこの PR のコミット履歴にある。

### 11.1 #920 の実装レビュー（[issuecomment-7719794003](https://github.com/alopex-db/alopex/issues/920#issuecomment-7719794003)）

| ID | 再現された事象 | 起こり得なくする規則 |
|---|---|---|
| B1 | 廃棄記録の書き込み失敗後、削除した値が再オープンで戻る | §5.1 版記録だけが有効集合を決める、§5.2 確定は 1 回で計画時と確定時の版を検証、§5.4 削除マーカーは入力以外の全ファイルと `gc_safe_point` で判断、§5.7 正本は通番で決める |
| B2 | 移行前に始めたトランザクションで行が 1 → 0 件、UPDATE / DELETE が 0 件で成功 | §7.2 SchemaSnapshot と依存の登録、§7.3 世代キーを競合検出に含める、§8.1 新旧は別の物理 ID、§10.1 段階は世代 |
| B3 | ファイル記述子の上限が低いと open が成功し、キーが欠ける | §5.5.1 版にあるファイルが読めなければ open 失敗、§5.6 起動時も TableCache の上限に従う |
| B4 | 移行前に検索した HNSW が移行後に誤った主キーを返す | §9.2 共有キャッシュは確定済みの内容と `content_ts` で識別、§9.3 新しい配置は新しい物理インデックス ID |
| B5 | 同じトランザクション内で作った HNSW に別のキーが混ざる | §8.2 RowCodec は SchemaSnapshot（未確定 DDL を含む）を必須とする |
| High | 最後の `compact_all` が最大 542 ms、失敗しても再試行されない | §10.2 保守は版から再発見する背景ワーカー、§10.3 同期 API でバッチを実行しない |
| M1 | 破損検出テストが 5/5 で失敗 | 原因は未確定（仮説: 破損位置と走査範囲の対応が偶然に依存）。§13.3 の適合試験で原因を切り分ける |
| M2 | ベンチが旧版にない API を呼ぶ、5 ms 未満の flush で終了判定、200 文中の最後だけ照合 | §13.4 計測は公開 API だけ、旧版データの生成を分離、ジョブ状態で完了判定、全文の値と件数を照合 |
| Low | clippy `chunks_exact_to_as_chunks` 2 件 | §13.5 品質ゲート |

### 11.2 r1〜r5 の設計レビュー

r1〜r5 の指摘と、各版での直し方の表は、それぞれの版のコミットの本書 §11 にある。r7 は回復と版管理の方法を変えたので（§0.2）、それらの表の規則（R1〜R5、直列路、スロット、写し、入場券）は本書から外した。各指摘の扱いは、r6 のレビューで残ったものを §11.3 で分類し直した。

| 版 | レビュー | 件数 | その版で直した主なもの | 指摘と直し方の表 |
|---|---|---|---|---|
| r1 | [PR #60](https://github.com/alopex-db/docs/pull/60) | 17 | 確定点を 1 つにする、保持の契約、物理 ID、世代キー | [`180b182`](https://github.com/alopex-db/docs/blob/180b182/design/storage-layer-boundaries-design.md) |
| r2 | [review 6344108822](https://github.com/alopex-db/docs/pull/60#pullrequestreview-6344108822) | 12 | 削除と退役の契約、取り込みの確定点 | [`bb04063`](https://github.com/alopex-db/docs/blob/bb04063/design/storage-layer-boundaries-design.md) |
| r3 | [review 6344318441](https://github.com/alopex-db/docs/pull/60#pullrequestreview-6344318441) | 11 | 停止点の表、原子単位 | [`7946ba4`](https://github.com/alopex-db/docs/blob/7946ba4/design/storage-layer-boundaries-design.md) |
| r4 | [review 6344585191](https://github.com/alopex-db/docs/pull/60#pullrequestreview-6344585191) | 13 | 版の直列路、依存の前の耐久化、状態モデル | [`8c98ea3`](https://github.com/alopex-db/docs/blob/8c98ea3/design/storage-layer-boundaries-design.md) |
| r5 | [review 6345997448](https://github.com/alopex-db/docs/pull/60#pullrequestreview-6345997448) | 15 | 証拠の由来、書き直し、版の全量、結果の三分類 | [`84ba6be`](https://github.com/alopex-db/docs/blob/84ba6be/design/storage-layer-boundaries-design.md) |

r1 のレビューは #920 の実装に対する指摘（§11.1）と同じ観点で、確定点、保持、世代、物理 ID の規則は r7 でもそのまま使う（§3.1、§3.2、§7、§8）。r2〜r5 の指摘は、ほとんどが回復と版管理の自前の手順から出ていた。

### 11.3 r6 の再レビュー（[PR #60 review 6347137504](https://github.com/alopex-db/docs/pull/60#pullrequestreview-6347137504)）

レビューは不可（Blocker 2 件、High 11 件、Medium 7 件）。20 件の内訳は設計・停止点表が 13 件、モデル・テストが 7 件である。r7 は 20 件を個別に塞がず、方法を変えた（§0.2）。各指摘を次の 3 つに分類する。

- **手本の不変条件で閉じる。** 指摘の原因だった自前の手順を手本の手順（§3.6.1 の A1〜A11）に置き換え、手本の不変条件で起こらなくなるもの。
- **差分の規則で閉じる。** 手本と違う手順（§3.6.2 の D1〜D3）の規則で起こらなくなるもの。多くは、原因になった記録や手順そのものがなくなった。
- **非目標。** 本書が約束しない使い方で、§17 に書いたもの。

| # | 重大度 | 指摘の要点 | 原因 | 分類 | r7 での扱い |
|---|---|---|---|---|---|
| B1 | Blocker | 強制終了の後、コンテナの最終名が耐久化される前に、新しい配置へ依存できる | 運転中にコンテナを置き換え、その名前の耐久化を別のディレクトリの同期に頼った | 手本の不変条件（A2） | 運転中にコンテナを置き換えない（D1）。作業領域の中では、名前を耐久化してから `CURRENT` で依存する（A2、§5.9.3 Vp1〜Vp4）。close の単一ファイルは、作業領域を退役させる（Cl6）前に Cl5 で耐久化する |
| B2 | Blocker | 利用状態のスロットの交互書きが、最後の有効なスロットを壊せる | 自前の記録（スロット）を回復の中で書き直した | 差分の規則（D1） | スロットを削除した。正本は名前で決まり（§3.3）、回復は単一ファイルに何も書かない |
| H1 | High | 壊れた WAL の末尾が、回復が新しいセグメントを作ると「末尾以外の破損」に変わる | 回復が WAL の写しを、版を進める前に作った | 手本の不変条件（A6、A7） | 写しを削除した。回復は、読んだ最大のセグメント（壊れた末尾を含む）の番号 + 1 を `wal_floor` にした版を耐久化してから、新しいセグメントを作る（Rc6）。壊れた末尾は `wal_floor` より小さくなり、Garbage になる |
| H2 | High | 退役名が見えるだけで中身を消すと、親の rename が戻って中身のない正式名が現れる | 退役名への rename の耐久化を待たずに中身を消した | 手本の不変条件（A5 の順） | 退役名の中身は、親ディレクトリを同期して退役名を耐久化してから消す（§3.3、§5.9.8 Cl7） |
| H3 | High | attach 済みの組を複製すると、同じ識別子で別の履歴を作れる | 運転中のファイルの複製を、対応する使い方のように扱った | 非目標 | 運転中の作業領域を写して使うことは対応しない（§17）。写しを作るのは export か、close 済みの単一ファイルの複製である。作業領域の隣の `X.alopex` の `closed_run_id` が合わなければ `AmbiguousRun` で止める |
| H4 | High | 初回の収束の前の旧コンテナには、回復がスロットを書く場所がない | 旧形式のファイルに自前の記録を書こうとした | 差分の規則（D2） | スロットを削除した。旧形式のファイルは変えずに作業領域へ移すだけで、close まで何も書かない（§5.5.2） |
| H5 | High | 収束と export が書く全量が、移った先の版として定義されていない | 運転中の収束で、セクションの位置が変わる版を書いた | 差分の規則（D1） | 運転中の収束を削除した。close と export は固定した V のすべてのファイルを、新しいファイルのセクション（`Location::Base`）として書き、その版を Metadata セクションに書く（§5.7） |
| H6 | High | 置き換えの結果が不明なとき、最終名を開けば決まるとは言えない | 開いたファイルの置き換え（ReplaceFile）を使った | 差分の規則（D1） | 置き換えの rename を使わない。close は空いている名前へ rename するだけである（§3.3、§5.8） |
| H7 | High | 公開の後に export を中止して再試行すると、宛先と衝突する | 収束が export を中止させた | 差分の規則（D1、A11） | 収束を削除したので、export を中止させる手順はない。宛先へは置き換えずに rename し、固定はどの経路でも外す（§5.7 Ex1〜Ex6） |
| H8 | High | 写しの epoch が上がらない（モデル） | WAL の写しと epoch | 手本の不変条件（A6） | 写しと epoch を削除した。モデルも作り直した（§13.7） |
| H9 | High | 回復の後の書き込み先が封印した写しのままになる（モデル） | 同上 | 手本の不変条件（A6） | 回復は、回復の版の後に新しいセグメントを作り、そこを現用にする（Rc6）。モデルは回復の後の commit を探索する |
| H10 | High | 末尾以外の欠落を受理し、後の正常な記録を捨てる（モデル） | 連続性の検査が隣どうしの比較だけだった | 手本の不変条件（A7） | `flushed_lsn + 1` からの連続を全記録で確かめ、最後のセグメントの末尾だけを捨てる（Rc3）。WAL の中身は手本の手順なのでモデルには入れず（§13.7）、実装では §13.1 の「WAL の末尾と連続性」で、欠落を末尾以外に置いた試験をする |
| H11 | High | 回復が単一ファイルの状態を無条件に書き換える（モデル） | スロットを回復で書き直した | 差分の規則（D1） | スロットを削除した。モデルは、正本の規則を不変条件として直接検査する（§13.7） |
| M1 | Medium | 入場券の排出中に、export の目標がもう一度古くなる | export が Flush の後の版を追いかけた | 差分の規則（A11） | export は V と L を同時に固定し、V の後の WAL の記録を L まで一緒に書く。追いかけない（§5.7） |
| M2 | Medium | Reclaim の前の照合で旧形式の値と比べると、正常な更新が Reclaim を止める | 旧形式を消す前に照合する手順を置いた | 差分の規則（D2） | 照合の手順を削除した。旧形式のファイルは close まで変えず、作業領域ごと消す（§5.5.2） |
| M3 | Medium | 「モデルで実行」の行でも、到達しない障害がある | モデルの遷移と障害の組を確かめていなかった | 差分の規則（モデル） | モデルが到達した（手順、障害）の組を記録し、試験で、§13.7 に書いたモデルの行がすべて K と P で到達したことを確かめる。同期の行は W も確かめる |
| M4 | Medium | §13.7 の不変条件の 1 つを検査していない | 不変条件をまとめて 1 つの関数で見た | 差分の規則（モデル） | 不変条件を 1 つずつ別の関数にし、それぞれに、その不変条件だけを壊す負の対照を置く |
| M5 | Medium | 負例のエラー文字列だけでは、記載した割り込み順を確かめられない | 負例の照合が文字列だけだった | 差分の規則（モデル） | 固定した実行順を再生する関数を置き、モデルが扱う §13.6 の割り込み順（W27、W28）を試験にする |
| M6 | Medium | S4 の「最終名でも Garbage」は、正本を切り替える rename に当てはまらない | 共通の手順を正本の切り替えにも使った | 差分の規則（D1） | S1〜S7 は後の記録が参照するファイルだけに使い、正本を切り替える rename（Vp3、Op4、Op6、Cl4、Cl6、Ex4）はそれぞれの行で書く（§5.9.0） |
| M7 | Medium | 回復を途中で止めてやり直したとき同じ結果を求められるのは、採用を耐久化した後だけ | 回復の再実行の期待値を一律に「同じ結果」にした | 手本の不変条件（A6） | Rc6 の前に止まった場合の期待値は「応答済みの commit をすべて含む」にし、「同じ結果」は Rc6 の後に限った（§5.5.1、§5.9.10、§13.1） |

**レビュー担当が r6 で閉じていないとした旧スレッドと r5 の指摘。**

| 対象 | r6 のレビューでの判定 | r7 での扱い |
|---|---|---|
| W13（manifest の再作成と prune） | 閉じていない（B2、H2） | manifest とスロットと prune を削除した。B2・H2 の行のとおり |
| W20（置き換えの後の巻き戻し） | 条件付き（B1、H6、H7） | 置き換えと収束を削除した。B1・H6・H7 の行のとおり |
| A1・M4・P7・F1a など | 条件付き（H2、M6） | H2・M6 の行のとおり |
| r5-1 書き戻しの失敗 | 閉じていない（B1、B2） | 書き直しの手順を削除した。回復は自分の書いた SST と版の同期の後にだけ依存する（Rc5〜Rc6、§5.9.10） |
| r5-2 由来の衝突 | 条件付き（H3） | H3 の行のとおり（非目標） |
| r5-4 attach と prune の途中 | 閉じていない（H2） | attach と prune を削除した。open と close は根の規則で続きを決める（§5.9.6、§5.9.8） |
| r5-5 置き換えの後の巻き戻し | 条件付き（B1、H6） | B1・H6 の行のとおり |
| r5-6 export の進行 | 条件付き（M1、H7） | M1・H7 の行のとおり |
| r5-8 旧形式 | 条件付き（H4、M2） | H4・M2 の行のとおり |
| r5-9 全量の版 | 条件付き（H5） | H5 の行のとおり。版ファイルは常に全量である（A1） |
| r5-13 停止点と検証範囲 | 閉じていない（H9、H11、M3、M6、M7） | 各行の検証の種類を §13.7 の対応表に書き、モデルの行は到達を試験で確かめる（M3） |
| r5-14 障害の粒度 | 条件付き（H1、M3） | モデルは、同期していない WAL を記録の任意の前半で残し、その他のファイルは壊れた内容も含めて残す。記録の途中の断片は手本 A7 の扱いなので、実装で §13.1 の「WAL の部分書き込み」として注入する |
| r5-15 検査と負例 | 閉じていない（H8〜H11、M4、M5） | 規則ごとの負例と、不変条件ごとの負の対照と、固定の実行順の再生を置いた（§13.7） |

### 11.4 r7 の再レビュー（[PR #60 review 6363732739](https://github.com/alopex-db/docs/pull/60#pullrequestreview-6363732739)）

レビューは不可（Blocker 4 件、High 10 件、Medium 4 件）。r6 の 20 件の再判定は、閉じた 9 件、条件付きで閉じた 9 件、閉じていない 2 件（r6 の H7 は今回の M4、r6 の M5 は今回の M3 として続く）だった。r8 は方法を変えず、指摘の原因を次の 3 つに分けて閉じた。新しい記録や状態は足していない。

- **手本の写し損ね。** 手本の手順を写すときに、順序や扱いを変えてしまったもの。手本の行（§3.6.1）と引用元を 1 行ずつ照らし合わせて直した。
- **差分の穴。** 差分 D1〜D3 の規則が、ある停止や並行の組み合わせで足りなかったもの。差分の規則を足して閉じた。
- **モデルと試験。** モデルが前提を強く置きすぎていた、または試験が期待値を手順から作っていたもの。

| # | 重大度 | 指摘の要点 | 原因 | 分類 | r8 での扱い |
|---|---|---|---|---|---|
| B1 | Blocker | `CURRENT` を置き換えないので、2 回目の版を公開できない | lsm-tree の `rewrite_atomic` は既存の `CURRENT` を置き換えるのに、置き換えを禁じた | 手本の写し損ね（A1） | `CURRENT` は一時名から既存の名前への置き換えの rename で書き換える（§5.1、§5.8 の `replace_current`、§5.9.3 Vp3）。作業領域の中で置き換えるのはこれだけ（§3.3）。モデルの `atomic_current_replace`、§13.6 W25 |
| B2 | Blocker | 途中で止まって残った版ファイル `v8` で、回復が永久に止まる | lsm-tree の `persist_version` は版ファイルを作り直して上書きするのに、置き換えない公開で書いた | 手本の写し損ね（A1） | 版の番号は `CURRENT` の番号 + 1 とし、同じ名前の残骸は作り直して上書きする。ファイル番号は版の番号と別に持つ（§5.1、§5.9.3 Vp1）。モデルの `reuse_orphan_version`、§13.6 W33 |
| B3 | Blocker | Cl8 でロックファイルを消すと、ロックが 2 つに割れる | RocksDB は close でロックファイルを消さないのに、消した | 手本の写し損ね（A12） | DB のロックは作業領域の中の `LOCK`（close された DB では `X.alopex`）で、close では消さない。根の名前は親ディレクトリの根のロックの下でだけ調べて動かす（§5.7、D1）。実際の `flock` で全実行順を確かめ、r7 の方式では書き手が 2 つになることを再現した（§13.7、§13.6 W34） |
| B4 | Blocker | Op4 の続きには準備中の作業領域の同期が要る。ディレクトリごとに前から残るという前提がそれを隠した | 続きを Op5 の同期で足りるとし、モデルの P も操作の前半だけを残した | 差分の穴（D1）とモデル | 続きでは、元を移す前に準備中の作業領域を同期する（§3.3、§5.7、§5.9.6 Op4）。モデルの P は任意の部分集合を残すように変えた（§5.9 の障害モデル、§13.7）。モデルの `resume_sync`、§13.6 W30 |
| H1 | High | A6 の順序が逆。セグメント 0 本、記録 0 件の扱いが決まっていない | RocksDB は新しい WAL を作ってから回復の版を書くのに、逆に書いた | 手本の写し損ね（A6） | Rc5 で新しい WAL を作って同期し、Rc6 の Flush、回復の版の順にした。`MissingWal`、不完全なヘッダーの扱い、連続性を WAL の規則として決めた（§5.5.1）。モデルの `wal_before_version`、§13.6 W26 |
| H2 | High | 最後のヘッダーが壊れると、導入済みの取り込みを失う。`TailBelowIngest` が要る | 末尾の扱いを A7 のまま広く取り、導入済みの取り込みとの関係を見ていなかった | 差分の穴（D3） | 導入済みの取り込みより手前で WAL が終われば `TailBelowIngest` で、何も消す前に失敗させる。A7 は RocksDB の `kTolerateCorruptedTailRecords` より厳しいと書き直した（§3.6.1、§5.5.1） |
| H3 | High | 作業領域を読み取り専用で開くと、同期していない内容を返す | 読み取り専用の open が、回復をメモリの上で行った | 差分の穴（D1） | 作業領域か準備中の作業領域があれば何も読まず、`Locked` か `RecoveryRequired` を返す。close された `X.alopex` だけを共有のロックで読む（§3.3、§5.7）。モデルの `ro_refuses_run` |
| H4 | High | Cl6 の失敗を close の成功にしてはいけない | §5.8 の失敗の表が、Cl6 と Cl7 を 1 行にまとめた | 差分の穴（D1） | Cl6 の rename か親ディレクトリの同期の失敗は close の失敗（結果は不明）で、何も消さず、ハンドルを停止状態にする。成功にするのは Cl7 の失敗だけ（§5.7、§5.8）。モデルの `cl6_failure_fails`、§13.6 W27 |
| H5 | High | `Y.alopex.run/` があるときに `Y` へ export できる | 宛先の `Y.alopex` だけを見た | 差分の穴（D1、A11） | 宛先の親ディレクトリの根のロックの下で、5 つの根の名前がないことを確かめてから公開する（§5.7 Ex4）。モデルの `dest_roots_checked`、§13.6 W32 |
| H6 | High | close が export の固定を追い越す | close が export を待たなかった | 差分の穴（D1、A11） | close は Cl1 で新しい固定を断り、進行中の export を待つ。export は close 中なら `Closed`（§5.7、§5.9.11 Q7）。モデルの `close_waits_pins`、§13.6 W31 |
| H7 | High | 導入済みの `FileIngest` に元のファイルを求めてはいけない | 回復が、導入済みかどうかに関係なく元のファイルを確かめた | 差分の穴（D3） | `commit_lsn <= max_ingest_lsn` なら導入済みで、元のファイルを求めず通常の書き込みだけを再生する。close と export も同じ（§5.3、§5.5.1 Rc4）。モデルの `installed_skips_file` |
| H8 | High | モデルが In4 で応答している。導入の印、In5、In6 の応答が要る | モデルが取り込みの版の永続化を省いた | モデルと試験 | モデルは In4 の後に版の Vp1〜Vp4 を行い、In6 で応答する。導入済みかどうかは版の `max_ingest_lsn` で決める（§13.7） |
| H9 | High | 旧形式の取り込みで初期データを失っても検出できない。独立した期待値、WAL にだけある更新、`X.alopex.d/` だけの形式が要る | 試験の期待値を取り込みの結果から作った | モデルと試験（D2） | 期待値を旧規則の読み手から独立に作る。WAL にだけある行と `X.alopex.d/` だけの形式をモデルのシナリオと §13.1 の試験に入れた（§5.5.2）。モデルの `legacy_wal_copied` |
| H10 | High | export の出力が固定の状態を写している。版と L 以下の WAL から作るべき | export が固定したメモリの状態を書くとしていた | 差分の穴（A11） | export は固定した V のファイルと WAL から読んだ L 以下の記録だけから作り、MemTable は使わない。期待値は独立に作る（§5.7 Ex2）。モデルの `export_bounded` |
| M1 | Medium | 取り込みの費用の説明と計測がない | 費用を書いていなかった | 差分の穴（D3） | 通常の commit は変わらず、取り込みの commit だけが版の永続化まで直列化区間を占める（RocksDB も書き込みを止める。A13）。§13.4 に計測を加え、測るまで目標値を決めない（§5.3） |
| M2 | Medium | W25 は Vp3 の前、Vp3〜Vp4、Vp4 の後に分けるべき。Op3 も同じ | 停止の位置ごとの期待値を書き分けていなかった | モデルと試験 | W25 を 4 つの停止位置の表にし、W30 を `CURRENT` の rename の前後と続きの同期で書き分けた。どちらも固定の手順として再生する（§13.6、§13.7） |
| M3 | Medium | W27・W28 の再生で、P が残すものを選べるようにすべき | 再生の P が 1 通りだけだった | モデルと試験 | 再生の手順の中で、P で残す操作を述語で指定できるようにし、W27、W28 を両方の分岐で再生する（§13.7） |
| M4 | Medium | export の結果を 3 つに分け、`export_id` で確かめ、`link` と `unlink` の途中の停止を試験すべき | export の結果が成功と失敗の 2 つだった | 差分の穴（A11） | `NotPublished`、`Unknown { export_id }`、`Done` の 3 つにし、`verify_export` を置いた。`link` の後の停止をモデルのシナリオと再生に入れた（§5.7、§5.8） |

r6 の 20 件のうち、条件付きで閉じた 9 件は、括弧の今回の番号で閉じた。B1（B4）、H1（H1）、H5（H7）、H9（H1）、H10（H2）、M3（H8）、M4（H9、H10）、M7（M2）。H3 は非目標（§17）のままで、作業領域の隣の `X.alopex` の `closed_run_id` が合わなければ `AmbiguousRun` で止めることだけを約束する。閉じていない 2 件は、r6 の H7 を M4 で、r6 の M5 を M3 で閉じた。

### 11.5 r8 の再レビュー（[PR #60 review 6364430321](https://github.com/alopex-db/docs/pull/60#pullrequestreview-6364430321)）

レビューは不可（Blocker 2 件、High 10 件、Medium 8 件）。r7 の 18 件の再判定は、閉じた 8 件、条件付きで閉じた 9 件、閉じていない 1 件（r7 の H1。今回の B2、M1、M2 として続く）だった。指摘の多くは、削除してよいかを決める場所と、WAL の末尾を決める場所が複数あったことから出ていた。r9 は規則を足すより、決める場所を 1 つにして閉じた。新しい記録や状態は足していない。

| # | 重大度 | 指摘の要点 | 原因 | r9 での扱い |
|---|---|---|---|---|
| B1 | Blocker | 根のロックの外の Cl7 が、次の世代の退役名を消せる | 退役名の削除を、それを作った世代の権限の外（根のロックの外）で行った | Cl4〜Cl7 をすべて根のロックの中で行い、ロックを外すのは退役名を消して親を同期した後にした（§3.3、§5.7、§5.9.8）。ロックの検証に、Cl4 の後で止まった close と次の世代の組み合わせを加え、r8 の方式では別の close の退役名を消すことを再現した（§13.6 W28、§13.7） |
| B2 | Blocker | 回復が繰り返し止まると、許していた WAL の末尾が破損になる。断片と複数回の停止の fixture が要る | 末尾を「最後のセグメント」で決め、回復が作る空のセグメントで最後が動いた | 末尾を「記録のある最後のセグメント」で決め、その後ろの記録のないセグメントは許す。新しいセグメントは末尾 + 1 に作り、同じ名前は作り直す（§5.5.1 の WAL の規則、Rc6）。モデルは、切れた記録を持つ WAL で回復を複数回止める（§13.6 W26、§13.7 の `reuse_orphan_wal`） |
| H1 | High | ディレクトリの同期が失敗した後の再同期の扱い | 前提を書いていなかった | 前提 3 として書き（§3.6.1）、§13.1 で環境ごとに試験する。ファイルの同期は失敗の後の再試行に依らない（A9）。モデルの W はすべての同期の呼び出しに入り、ディレクトリでは操作を未確定のまま残す（§5.9 の障害モデル、§13.7） |
| H2 | High | `X.alopex.d/` だけの旧形式に DB のロックの対象がない。ロックの検証が `X.alopex` からしか始まらない | DB のロックの対象を `X.alopex` だけにした | 対象は `X.alopex`、なければ `X.alopex.d/`（ディレクトリの fd に `flock`）とした（§5.7）。ロックの検証に、`X.alopex.d/` だけから始まる組み合わせを加えた（§13.7） |
| H3 | High | Rc7 が `LOCK` を残す分類がない | 回復の削除の分類に `LOCK` を書いていなかった（手本 A12 の写し損ね） | `LOCK` を Rc7 の残す集合に入れた（§5.5.1、A12）。モデルの Rc7 と、ロックの検証の回復の手順も同じ集合を使う |
| H4 | High | close が同じプロセスの ReadView とイテレーターを待たない | Cl1 が待つものを export だけにした | Cl1 は版の新しい参照（ReadView、イテレーター、export）を断り、すでにある参照がすべて外れるのを待つ（§5.7、§13.1） |
| H5 | High | `verify_export` が、公開した宛先に対して `NotPublished` を返し得る | 宛先がないことから「出していない」と結論した | `verify_export` は `Done` か `Unknown` だけを返す。宛先がなければ `Unknown` のままで、新しい `export_id` でやり直してよい（§5.7） |
| H6 | High | export の宛先が DB の作業領域の中にあり得る | 宛先の場所を確かめなかった | Ex1 で宛先の親ディレクトリの実パスを確かめ、DB が持つディレクトリの中なら `InvalidDestination`。以後はそのディレクトリの fd に対する相対名で公開する（§5.7、§5.9.9） |
| H7 | High | In4 と In6 の間の停止で、取り込みの記録が一部だけ適用され得る | 応答前に確定した変更の全部か無しかを、不変条件で検査していなかった | 1 つの記録の行が全部見えるか 1 つも見えないことを不変条件 `record_atomic` にした。回復が取り込みの記録の通常の更新を落とすと反例になる（§13.7 の `ingest_record_whole`。レビューが追加で試した欠落を検出する） |
| H8 | High | セグメントの欠番（`wal_floor` = 2 で 3 だけ、2 が空で 3 がなく 4 に記録）が通る | 番号の連続を検査していなかった | `wal_floor` のセグメントがなければ `MissingWal`、欠番があれば `CorruptWal`（§5.5.1）。モデルの作った状態で両方の例を試験する（§13.7） |
| H9 | High | 旧形式の期待値が `X.alopex` と `X.alopex.d/` の和になっている。選択で決めるべき | 元の場所と読む集合を分けていなかった | 読む集合を旧規則で 1 つ選び、選ばなかった方は移すが読まない（§5.5.2）。期待値も選択から作り、選ばなかった方の行が見えないことを不変条件 `unselected_absent` にした。両方向（欠落と復活）のシナリオを置いた（§13.7） |
| H10 | High | export の宛先が固定した状態と等しいことを検査していない | 不変条件が「含む」だけだった | `export_complete` を、宛先の行と固定の時点に見えていた行が等しいことにした（§13.7） |
| M1 | Medium | A6 の順序と WAL の番号付けが RocksDB と違う | Rc5 と Rc6 の順を逆に書き、番号付けの違いを書いていなかった | Rc5 を回復の Flush、Rc6 を新しい WAL にして手本の順に揃えた。番号付けは手本と違うことを A6 に書き、その理由（欠番の検出）を §5.5.1 に書いた |
| M2 | Medium | 再生する記録がない回復の後の版の値 | 値の決め方を書いていなかった | 再生した記録がなければ `flushed_lsn` と `max_ingest_lsn` は前の版の値のままにする（値は減らない。§5.5.1 Vp）。作った状態で試験する（§13.7） |
| M3 | Medium | §5.1 の「物理変更は commit の経路に入らない」が §5.3 と矛盾する | 通常の commit の話を全部に広げて書いた | 背景の物理変更は通常の commit の経路に入らず、取り込みを含む commit だけが版の書き換えを待つ、と書き分けた（§5.1） |
| M4 | Medium | ロックの検証の主張の範囲 | 検証したものを広く書いた | ロックの検証はロックの手順だけで、ファイルの内容と電源断は状態モデルが扱うと書いた（§5.7、§13.7） |
| M5 | Medium | `link` の代わりの手順で、停止の後の名前が 4 通りになる | 置き換えない rename がない環境に、別の公開手順を足した | `link` の手順を削除し、置き換えない rename がない環境では `Unsupported` にした（§5.7）。Ex4 は rename 1 回で、残るのは一時名か宛先の一方だけ。モデルでその 2 通りを試験する（§13.7） |
| M6 | Medium | W がすべての同期に入っていない | W を入れる行を選んでいた | W をすべての同期の呼び出し（ファイルとディレクトリ）に入れ、注入点の集合 `SYNC_IDS` と、探索で実際に W が入った集合が等しいことを試験する（§13.7） |
| M7 | Medium | 規則を外した反例は、規則の必要性ではなく検出力を示す。`poison` の反例の意味 | 「規則は必要」と書いた | 規則を外した反例は、モデルがその失敗を検出できることを示すものと書き直した（§13.7）。`poison` は、失敗した同期の後にもう 1 つ commit し、その応答が電源断で失われる反例にした。失敗した要求そのものには応答しない |
| M8 | Medium | W28 の再生は、退役名の削除の一部だけが残る P を選ぶべき | 再生の P が全部か無しかだった | W28 の再生で、`base.alopex` と WAL の削除だけが戻る P を選び、退役名にそれらが残ることを確かめる（§13.6 W28、§13.7） |

r7 の 18 件のうち、条件付きで閉じた 9 件と閉じていない 1 件は、括弧の今回の番号で閉じた。B3（B1、H3）、B4（H1）、H1（B2、M1、M2）、H5（H6）、H8（H7）、H9（H2、H9）、H10（H10）、M1（M3）、M3（M8）、M4（H5、M5）。H6 の残り（通常の読み手）は H4 で閉じた。


### 11.6 r9 から r10 への変更（レビュー前）

r9 はレビューに出していない。r10 は、r8 の指摘への対応を続けるのではなく、要件の読み違いを直して構造を変えた版である（§0.2）。r8 の指摘のうち、構造を変えたことで対象がなくなったものと、r10 でも残る論点を分ける。

| r9 までにあったもの | r10 での扱い |
|---|---|
| 作業領域 `X.alopex.run/`、準備中の作業領域、根の規則、`closed_run_id`、`AmbiguousRun`、`MissingBase` | なくした。DB は常に `X.alopex` 1 つで、開く手順は O1〜O6 だけ（§3.3） |
| close での単一ファイルへの書き出し（Cl1〜Cl8）、退役名、根のロック（親ディレクトリの `flock`） | なくした。close は Flush とチェックポイントを書いてロックを外すだけ（O6、LSM1 の close と同じ。S5） |
| export と `verify_export`、置き換えない rename | なくした。プロセスの終了後は `X.alopex` そのものが単一ファイルなので、写すだけで渡せる（閉じた後の写しは単体で開ける。§3.3） |
| 版ファイルと `CURRENT`、WAL のセグメント、`wal_floor`、`MissingWal`、`CorruptWal` | チェックポイントの 2 つの枠と、ファイルの中のジャーナルに置き換えた（§5.1、F1〜F8）。末尾の判定は「epoch と lsn が続き、チェックサムが合う最後の記録」の 1 つだけ（F8、LSM1 と同じ） |
| 回復のディレクトリの列挙と Garbage の分類（Rc7） | なくした。空きは版から導く（F5）ので、残骸のファイルがない |
| `AmbiguousLegacy`（v0.9 の `X.alopex` と旧形式の `X.alopex.d/` が並ぶ） | 取り込みの確定点の後に止まった状態だけになり、旧形式の残りとして消す（O5、§5.7） |
| r8 の B1（前の close が次の世代の退役名を消す） | 退役名がなくなったので対象がない |
| r8 の B2（回復の繰り返しで WAL の末尾が破損になる） | 回復は新しい epoch で書き、Flush とチェックポイントを書いてから書き込みを受けるので、古い末尾の後ろに記録が並ぶことがない（F8）。`no_open_flush` と `no_epoch` の反例で確かめた（§13.6） |
| r8 の H1（ディレクトリの同期の失敗の後の再同期） | 運転中にディレクトリを変えない。名前を変えるのは取り込みの rename だけで、その同期の失敗は open の失敗にする（§5.8） |
| r8 の H2（`X.alopex.d/` だけの旧形式のロック） | O1 で `X.alopex` がなければ `X.alopex.d/` をロックし、O3 で確かめ直す（§3.3）。`SingleFileOpen` の LegacyDir の構成で確かめた |
| Python の状態モデルとロックの試験（`scripts/verification/`） | TLA+ のモデル（alopex の `formal/tla/storage/`）に置き換え、削除した（§13.6） |

r8 の指摘のうち、論理層（§6〜§10）、破損検出（§13.3）、性能計測（§13.4）に関するものは、r10 でも同じ扱いのまま残る。

### 11.7 r10 から r11 への変更（レビュー前）

r10 はレビューに出していない。依頼者の 2 つの問い（最初の書き込み用の open で全量を書き直すのか、巨大なデータを考えたか。Polars と DuckDB が対象とする大きさを考えたか）で、r10 が対象の大きさを見ておらず、旧形式の表の形式を誤って捉えていたことが分かった（§0.3）。

| r10 | r11 |
|---|---|
| 最初の書き込み用の open で、旧形式の全体を新しい形式に 1 回書き直す。時間は DB の大きさに比例する | 旧形式の単一ファイルはその場で採る。表は動かさず、後ろにチェックポイントを足してヘッダーを書き直す（O4、§5.7）。時間は表の数で決まる。旧形式の表は Compaction が少しずつ置き換える（S13） |
| 表は lsm-tree の SST の内容（§5.1） | 表は alopex の既存の SSTable。旧形式の単一ファイルはそのバイト列をそのまま持つので、その場で読める（S8） |
| ロックは `X.alopex` だけ | 旧形式の名前がある間は、v0.8.17 と同じ `X.alopex.lock` もロックする（O9、D4） |
| ロックファイルは作らない | 旧形式を採ったとき（O4 手順 7）、開くとき（O5）、閉じるとき（O8）にロックファイルの名前を消す |
| ヘッダーに `db_uuid` | ヘッダーは旧形式と同じ 64 バイトの配置にし、`db_uuid` はチェックポイントに移す（§5.1） |

モデルを書く途中で、次の 4 つの穴が見つかり、規則に入れた。

1. ジャーナルを消した後、親ディレクトリを同期する前に電源が落ちると、ジャーナルが戻る。その前に旧形式の名前を消していると、戻ったジャーナルで巻き戻した旧形式のファイルから WAL の分が失われる。開くときに親ディレクトリを同期してから残りを消す（O5。`no_open_dir_sync` の反例）。
2. 旧形式を採る途中で止まった後、旧形式の名前（`X.alopex.d/`、`X.alopex.lock`）が残っている間に、新しい版のプロセスが旧版のロックを取らずに開ける。旧形式の名前が残っている間は `X.alopex.lock` もロックする条件を、ファイルの形式だけでなく名前の有無にも広げた（O9）。
3. 旧版は `X.alopex.lock` を作り直してロックできる。作り直したロックファイルは、新しい版の close が名前を消す（O8。`keep_old_lock` の反例）。モデルはロックファイルの世代を区別する。
4. 旧形式を採った後に `X.alopex.new` が残る経路がある。O4 手順 6 で消す。

また、v0.8.17 を読み直して、旧版が close で `X.alopex` を別のファイルに rename しうることを確かめた（[`container.rs` L290–L296](https://github.com/alopex-db/alopex/blob/62e890258a775a33f1e7d1fb823a6ac621938a88/crates/alopex-core/src/lsm/container.rs#L290-L296)）。そこで、巻き戻し用のジャーナルに inode を書き、同じファイルだけを巻き戻す（O7。`no_journal_ident` の反例）。

### 11.8 r11 の再レビュー（[設計書 PR #60 review 6387628651](https://github.com/alopex-db/docs/pull/60#pullrequestreview-6387628651)、[モデル PR alopex-db/alopex#1021 review 6387622115](https://github.com/alopex-db/alopex/pull/1021#pullrequestreview-6387622115)）

29 件を、§0.4 の 6 つの原因（R1〜R6）ごとにまとめて直した。指摘の番号は、インラインコメントの id の末尾 3 桁である。

**設計書（21 件）**

| 指摘 | 重さ | 内容 | 原因 | r12 で変えたこと |
|---|---|---|---|---|
| [266](https://github.com/alopex-db/docs/pull/60#discussion_r4959290266) | Blocker | 新しい形式の確定後も v0.8.17 が書ける | R1 | 確定点を、稼働中のサイドカーがあれば `lsm.wal` の削除にした（O4 (5)、O6 (5)、S18、決定 29）。`journal_commit` で外すと反例 |
| [277](https://github.com/alopex-db/docs/pull/60#discussion_r4959290277) | Blocker | 強制終了の後に見える内容を耐久済みとみなすと、回復中の電源断で応答済みの行が消える | R3 | 書き込み用の open は判断の前に同期する（F8、O10、S14、決定 30）。モデルは K と P を分けた |
| [285](https://github.com/alopex-db/docs/pull/60#discussion_r4959290285) | Blocker | 64 バイトの退避では、ブロック 0 の旧形式のバイト列を戻せない | R5 | 先頭のセクタの単位全体を退避する（O4 (0)、S15）。`journal_header_only` の反例 |
| [291](https://github.com/alopex-db/docs/pull/60#discussion_r4959290291) | Blocker | チェックポイントの前の取り込みの表が F5 の集合から落ちる | R4 | commit 記録がどれかの版のジャーナルにある間は表を守る（F5）。`ingest_unheld` の反例 |
| [298](https://github.com/alopex-db/docs/pull/60#discussion_r4959290298) | Blocker | チェックポイントだけから取り込みの表の時刻を戻せない | R4 | `TableMeta.ingest_ts` をチェックポイントに持つ（§5.1、S17）。`no_ingest_ts` の反例 |
| [311](https://github.com/alopex-db/docs/pull/60#discussion_r4959290311) | High | inode 番号は旧版の close をまたぐ識別にならない | R2 | inode と、セクション索引と footer のバイト列で照合する（O7 (c)）。`no_journal_ident` は inode の再利用で応答済みのデータを失う |
| [322](https://github.com/alopex-db/docs/pull/60#discussion_r4959290322) | High | ジャーナルが読めない理由によっては、消すと戻せない | R2 | I/O エラーなら open を失敗させ何も消さない（O7 (a)）。`delete_unreadable` の反例 |
| [334](https://github.com/alopex-db/docs/pull/60#discussion_r4959290334) | High | 同じジャーナルのブロックへの追記が、先に応答した記録を壊しうる | R5 | 同期のまとまりをセクタの単位の境界で終え、同期済みの記録がある単位に書かない（F1、S15）。モデルは 1 ブロック 1 記録なので §13.1 の試験で確かめる |
| [344](https://github.com/alopex-db/docs/pull/60#discussion_r4959290344) | High | 表を写さなくても、既存の検証で 1 TB 分を読む | R4 | 採るときはセクション索引、footer、索引ブロックだけを確かめ、データブロックの CRC は読むときに、表全体の CRC は Compaction のときに確かめる。`TableMeta.crc` は v0.8.17 の記録をそのまま使う（§5.7「確かめる範囲」、§13.4） |
| [352](https://github.com/alopex-db/docs/pull/60#discussion_r4959290352) | High | 全量のチェックポイントが固定の枠に収まらない | R4 | 根（枠）と本体（データブロック）に分けた（§5.1、F6、S16）。本体の分割はモデルにない（§13.6） |
| [359](https://github.com/alopex-db/docs/pull/60#discussion_r4959290359) | High | 稼働中のサイドカーを選んだ後の集合が単一ファイルの表に戻っている | R1 | 集合はサイドカーだけ。単一ファイルのセクションは同じ id で同じバイト列のときだけ位置を使う（§5.7）。`keep_container_rows` の反例 |
| [366](https://github.com/alopex-db/docs/pull/60#discussion_r4959290366) | High | 作ってから名前を消す方式には、名前が残る区間がある | R6 | `O_TMPFILE` だけを使い、使えなければメモリかキャッシュなし（C1、決定 3） |
| [376](https://github.com/alopex-db/docs/pull/60#discussion_r4959290376) | High | 移行の途中で止まった DB は `X.alopex` だけでは持ち出せない | R6 | 依頼者の判断事項として §14 に挙げた（推奨は受け入れ） |
| [386](https://github.com/alopex-db/docs/pull/60#discussion_r4959290386) | High | close がロックファイルを取れなくても正常に終わり、単一ファイルの約束を満たさない | R6 | close が約束することを「v0.8.17 が close の間に動き出さなければ `X.alopex` だけ」と分けた（§3.3、O8、D4）。モデルは旧版の open を段階に分け、close との競合を探索する |
| [396](https://github.com/alopex-db/docs/pull/60#discussion_r4959290396) | High | 「確定前なら旧版がそのまま開ける」という受け入れ条件は O4 と両立しない | R6 | 受け入れ条件を 3 つに分けた（§3.3、§13.1） |
| [406](https://github.com/alopex-db/docs/pull/60#discussion_r4959290406) | High | `flushed_lsn` だけでは最後の commit の時刻を戻せない | R4 | チェックポイントの根に `last_commit_ts` を持つ（§5.1）。モデルにない（§13.6） |
| [415](https://github.com/alopex-db/docs/pull/60#discussion_r4959290415) | Medium | v0.8.17 と #920 で表の配置と退役を決める入力が違う | R4 | 公開版が残したものだけを使い、旧形式の表はすべて L0 に置く（§5.7「配置」） |
| [427](https://github.com/alopex-db/docs/pull/60#discussion_r4959290427) | Medium | 「データを先に同期する」という S12 の説明と手順の順が違う | R5 | S12 との違いとその理由（ジャーナルで巻き戻せる）を書いた（§3.6.1） |
| [434](https://github.com/alopex-db/docs/pull/60#discussion_r4959290434) | Low | S10 の引用先がファイル本体の同期を示していない | R4 | 引用を L393–L413、L442–L446 に直し、同期の成功を必須とすることを書いた（§3.6.1） |
| [445](https://github.com/alopex-db/docs/pull/60#discussion_r4959290445) | High | O6 の rename と親ディレクトリの同期の間は、旧形式を正本と言い切れない | R1 | 確定点を `lsm.wal` の削除に移し、その前はサイドカーが正本で写し直す（O6、O7 (f)）。`no_rename_sync` の反例 |
| [460](https://github.com/alopex-db/docs/pull/60#discussion_r4959290460) | High | ヘッダーを検査しない設定の旧版も同じサイドカーの名前を使える | R6 | その状態を競合として open を失敗させ、何も消さない。設定は対応外（§3.3、§17） |

**モデル（8 件）**

| 指摘 | 重さ | 内容 | 原因 | r12 で変えたこと |
|---|---|---|---|---|
| [915](https://github.com/alopex-db/alopex/pull/1021#discussion_r4959284915) | Blocker | K を P の特別な場合に畳み込むと、回復中の P の反例を消す | R3 | `Kill` と `Crash`（`SingleFileStore`）、`Crash` と `PowerLoss`（`SingleFileOpen`）を別の遷移にした。r11 のモデルで 14 状態の筋を再現し、r12 では `no_open_sync_acked` が 11 状態で反例 |
| [925](https://github.com/alopex-db/alopex/pull/1021#discussion_r4959284925) | Blocker | 正常系でも確定後に旧版の open が成功し、旧版の応答が観測されない | R1 | `OldOnlyOnLegacy` と `OldAckedReadable` を入れた。r11 のモデルで 16 状態で再現（レビューと同じ）。r12 では正常系で反例なし |
| [930](https://github.com/alopex-db/alopex/pull/1021#discussion_r4959284930) | High | O6 の rename と親ディレクトリの同期が 1 つの遷移 | R1 | 別の段に分けた（`Copy` の 3 と 4） |
| [941](https://github.com/alopex-db/alopex/pull/1021#discussion_r4959284941) | High | 旧版の open が一瞬で失敗するので、O8 のロック取得の失敗を試せない | R6 | 旧版を `OldOpenLock`、`OldFlock`、`OldStart`、`OldWrite`、`OldClose`、`OldExit` に分けた |
| [950](https://github.com/alopex-db/alopex/pull/1021#discussion_r4959284950) | High | `no_journal_ident` は損傷を代入しており、照合の条件を検査していない | R2 | 旧版の close が同じ inode 番号を再び使う遷移と、中身の世代を入れた。外すと 35 状態で応答済みのデータを失う |
| [958](https://github.com/alopex-db/alopex/pull/1021#discussion_r4959284958) | Medium | `no_lock_new` の反例の途中で別のプロセスの `flock` が移る | R6 | ロックを記述ごとに持ち、終了したプロセスのロックだけを外すようにした |
| [971](https://github.com/alopex-db/alopex/pull/1021#discussion_r4959284971) | Medium | O2 の競合の結果が設計と逆 | R6 | 台帳とシナリオを「待たずに `Locked`」に直した |
| [981](https://github.com/alopex-db/alopex/pull/1021#discussion_r4959284981) | Medium | `CrashLeftovers` が、停止後に残ってよい名前の条件を検査していない | R6 | 名前ごとに作った理由を持つ幽霊変数を入れ、`LeftoversExplained` にした |

## 12. 用途別最適化の配置

| 用途 | 置くレイヤー | 守る契約 |
|---|---|---|
| 点検索・小口更新（主キー配置、Bloom フィルター、ブロックキャッシュ） | L4、L1 | 同じ世代の同じ行は同じ物理キー。キャッシュは `Version` に従属 |
| 範囲走査・全件走査・降順 LIMIT | L4（`KeyAccessPlan`）、L1（マージイテレータ） | 範囲の境界計算と押し込みの可否は L4 だけが決める |
| 列検索・集計 | L1（`TableKind::ColumnSegment`）、L5 | 列セグメントは取り込みとして commit 記録で確定し、版に載る |
| 全文検索 | L5 | 行ハンドルで記録、確定済みの内容だけを共有キャッシュに置く |
| ベクトル検索（グラフ領域と連続ベクトル領域の展開） | L5、L1（`TableKind::VectorSegment`） | 同上。表に属さない HNSW は `ExternalRowId::Raw` |
| 大きなトランザクション | L1（`TableKind::Overflow`）、L2 | overflow は取り込みとして commit 記録で確定する |
| CSV・Parquet の一括投入 | L1（整列済みの表の取り込み）、L5 | 取り込みと索引の登録を同じ commit で確定する |

運転中の一時ファイル・経路別に再配置した写し・キャッシュは、各レイヤーの内側で自由に使ってよい。置く場所はメモリか、作った直後に名前を外したファイルで（§3.3 C1）、プロセスがどう終わっても OS が回収する。チェックポイントにも commit 記録にも載らないので、読み手から見えない。


## 13. 共通適合試験（実装時の受け入れゲート）

### 13.1 障害注入

§13.6 のモデルが確かめるのは規則の組み合わせである。実装がその規則どおりに動くことは、次の試験で確かめる。各試験は、モデルのどの遷移と不変条件に対応するかを alopex の `formal/scenarios/FM-STORAGE-001.md` と `FM-STORAGE-002.md` の「Implementation evidence」の列に書く。

- **ブロックごとの電源断。** `FaultInjectingFile`（§5.8）で、各 `write_at` と `sync` の後に止め、同期していないブロックごとに「古い」「新しい」「途中まで」を選んで残す。小さな DB では全組み合わせ、大きな DB では無作為に選ぶ。再オープンの後の内容が、応答済みの commit をすべて含み、応答していない commit を含まず、lsn の前から連続していること（モデルの `AckedSurvive`、`NoResurrection`、`CommitOrderPrefix`、`OneRowPerLsn` と同じ判定を、モデルとは独立に実装の上で行う）。期待値は応答と同期の記録から作り、回復の出力から作らない。
- **チェックポイントの枠。** 2 つの枠の片方・両方を途中まで書いた状態、世代の大きい方が壊れている状態で開き、合う方の大きい世代から続くこと（F8、S2）。両方とも壊れていれば、何も書かずに open が失敗すること。
- **回復の繰り返し。** F8 の最初の同期の前後、新しい epoch の書き込み、Flush、チェックポイントの各書き込みの後に止め、回復を続けて複数回止めても、応答済みの commit がすべて残り、古い epoch の記録が新しい記録として読まれないこと（`no_epoch`、`no_open_flush` の反例の筋を実装で再現する）。**強制終了の後に開き、回復の途中で電源断**の順を必ず含める。強制終了ではページキャッシュの内容が残り、電源断では同期していない内容が消えるので、2 つを別の注入として持つ（`no_open_sync_acked` の反例の筋）。
- **ジャーナルのセクタの単位。** 同期済みの記録と同じセクタの単位に次の記録を書く途中で電源断を入れても、同期済みの記録が壊れないこと（F1。媒体のセクタの単位を 512 バイトと 4 KiB で変える）。モデルは 1 ブロックに 1 つの記録の粒度なので、この試験で確かめる。
- **書き戻しの失敗（W）。** すべての `sync` に失敗を注入し、(1) 同じ処理が再試行せず停止状態になり応答しないこと（S9）、(2) 停止の後に開き直して P を入れても、応答済みの集合が成り立つこと。
- **ジャーナルの部分書き込み。** commit の記録の書き込みを短い書き込みの後にエラーにし、次の要求がエラーになること、再オープン後の要求記録（§6.4）と応答済みの集合が一致すること。
- **再利用の境界。** 古い `Version` を持つ読み手、書いて同期していないチェックポイント、同期済みのチェックポイントのそれぞれが参照するブロックが再利用されないこと（F5。`reuse_reader`、`reuse_pending`、`reuse_durable` の反例の筋を実装で再現する）。`pending_outputs` にある出力のブロックが、版に入るまで再利用されないこと（モデルにないので、この試験で確かめる）。TableCache の上限を 1 にしてリーダーを追い出した後も、古い読み手が読めること。
- **取り込み。** `IngestReady` の後・commit 記録の前、記録の同期の後・メモリの版に入れる前、版に入れた後・次の Flush の前、Flush の後・次のチェックポイントの前で止め、取り込みが全件かゼロ件かであること、それより前の commit がすべて残っていること。取り込んだ表を Compaction で置き換えた後に開き直しても、元のブロックを求めずに行が読めること。同期が `NotSupported` を返すファイルシステムで、取り込みが失敗すること（§5.3）。
- **開く手順（O1〜O10）。** 実際のプロセスで、書き込み用の open 2 つ、書き込み用の open と読み取り専用の open、旧形式を採っている open と別の open、v0.8.17 の公開版のバイナリと新しい版を、ロックの取得の前後、ジャーナルの各手順の前後、rename の前後、`lsm.wal` の削除の前後、close のロックファイルの削除の前後で止めながら走らせ、書き手が 2 つにならないこと、書き手と読み手が同時にならないこと、旧版が動いている間に新しい版が読み書きしないこと（`SingleFileOpen` の `OneWriter`、`NoReaderBesideWriter`、`OldAlone`）。
- **旧形式を採ること（§5.7）。** 期待値は、v0.8.17 の公開版のバイナリで fixture を読んだ結果として、採る手順とは独立に作る。§5.7 の表の各形式、checkpoint より後の応答済みの記録が旧形式の WAL にだけある fixture（SST にない行の挿入と、SST にある行の更新）、`X.alopex.d/` だけの fixture で、O4 と O6 の各手順の後に止めて開き直し、旧版の読み手と全件が一致すること（欠落も、選ばなかった方からの復活もないこと）。O4 の確定点の前に止め、新しい版で開いて巻き戻した後は、`X.alopex` のバイト列が元と一致し、v0.8.17 のバイナリがそのまま開けること。確定点の前に止めて、新しい版で開く前に v0.8.17 のバイナリを走らせたとき、開けないことはあっても、`X.alopex` を書かず、データを失わないこと（§3.3 の受け入れ条件）。確定点の後、v0.8.17 のバイナリが版のエラーを返し、`X.alopex` を変えず、稼働中のサイドカーから書き込みを再開しないこと。O4 の各手順で、元の長さの中のバイト列が先頭のセクタの単位以外変わらないこと。O4 (3) と (4) の間で、先頭のセクタの単位を「途中まで」にした電源断を入れ、巻き戻した後に v0.8.17 が開けること。ジャーナルが残っている間に v0.8.17 が `X.alopex` を作り直し、元と同じ inode 番号になった fixture で、ジャーナルを使わずに消すこと（識別の照合）。ジャーナルの読み取りに I/O エラーを注入し、何も消さずに open が失敗すること。O6 で rename の後の親ディレクトリの同期に失敗を注入し、次の open が写し直すこと。読めない `.sst` がある fixture では、何も消さずに open が失敗すること。
- **プロセス終了後の単一ファイル。** close の後、強制終了の後、電源断の後のそれぞれで、DB の名前のディレクトリに `X.alopex` 以外のものが残らないこと（旧形式を採る途中の停止で残る `X.alopex-journal`、`X.alopex.new`、旧形式の名前と、旧版が新しい形式の DB を開こうとして残す `X.alopex.lock` と空の `X.alopex.d/` を除く。前者は次の書き込み用の open が、後者は次の close が消すこと。close の間に v0.8.17 を動かし、close がロックファイルを消さずに終わること）。運転中のキャッシュと一時ファイルが、`O_TMPFILE` で作られ名前を持たないこと。`O_TMPFILE` を使えない環境では、一時ファイルを作らずメモリに置くか、キャッシュを持たないこと（C1）。`X.alopex` を写したものが単体で開け、全件と論理差分ログが元の DB と一致すること。
- **ファイルの伸長。** 伸ばした直後、チェックポイントの前に止め、前の `block_count` で開けること。
- **前提の試験。** 対応する各ファイルシステムで、あるブロックへの書き込みを途中で止めても他のブロックが変わらないこと、rename が電源断の後に古い名前か新しい名前のどちらか一方になること、rename の後に親ディレクトリを同期すれば電源断の後に残ることを、電源断と I/O エラーを再現できる環境（dm-flakey、dm-dust など）で確かめる。媒体のセクタの単位（論理と物理）を確かめ、ヘッダーに置く値がそれ以上であること。前提が確かめられない環境は対応環境に含めない。
- **削除マーカー。** 保持と実際の除去を別の試験にする。出力が 0 件になる場合と、除去したキーが出力の範囲の外にある場合に、計画後・確定前に古い版を含む表が加わる順序を注入し、確定が拒否されること（§5.4）。
- 永続的な保持者を持つ DB を強制終了し、再オープン時に保持者の復元より前に回収が始まらないこと。`gc_safe_point` より古い `hold` と `begin_at` が拒否されること。
- Changefeed の有効なカーソルを保持したまま、変更 → Flush → close → 単体コピー → 再開を行い、カーソル以降の差分が順序とトランザクション境界を保って得られること。差分の回収後に、回収済みの位置からの保持が `ChangelogTruncated` になること。
- **判定の分離。** 次の 3 つを独立に判定する。(1) 応答済みの commit の集合がすべて残る。(2) 結果不明の commit は、全部見えるか全く見えないかのどちらか（取り込みのブロックと行が食い違わない）。(3) 版が参照するブロックがすべて読める。

### 13.2 並行性

- 移行の各段階（G0→G1、G1 のバックフィル中、G1→G2、G2→G3）と、INSERT、主キー更新、DELETE、0 件の UPDATE / DELETE、UPSERT、MERGE、COPY、HNSW の upsert を並行に走らせる。各トランザクションが開始時の世代で一貫した結果を得るか、再試行できる競合になること。旧世代の読み手が、新配置の行を読まないこと。
- 長い読み取り（pin）を保持したまま Flush・Compaction・移行の回収を進め、読み取りの結果が変わらないこと。
- HNSW を変更して rollback するトランザクションと、同じインデックスを読むトランザクションを並行に走らせ、後者が未確定のラベルを見ないこと。
- 整数の最小値・最大値、DECIMAL、NULL、降順 LIMIT の範囲境界と、`KeyAccessPlan` の 3 種類を RowCodec の単体試験で確認すること。
- HTTP、Python、CLI の各公開面で、同じ行が同じ ID で往復すること。
- **差分とスナップショットの照合。** 各 commit の `CommitDelta` を、commit 前後の `ReadView` の差と照合する。一括投入の範囲に並行して INSERT・UPDATE・DELETE を行い、取り込みが範囲の読み取りの競合で再試行になるか、差分とスナップショットの差が一致すること（W9）。
- **移行の所有者。** lease を移した後に、古い所有者が新しいトランザクションを始めて所有者キーを読み直しても、`FencedOut` になること（W7）。
- **follower 読み。** `NotYetApplied`、`NotYetVisible`、`ReadTsTooOld`、`ReadTsBelowRequiredWrite`、`EpochMismatch` が、それぞれの条件でだけ返ること（W6）。`wait_applied` が `ReadView` を返さないこと。
- **版の書き手とロック順。** Flush の反映で版の書き手を止めた状態で、取り込みを含まない commit が完了すること。取り込んだ表を版に入れること（§5.3 手順 5）が版の書き手を待つ間も、通常の commit と Flush が進み、相互待ちにならないこと。ロック順は「commit の直列化区間 → 版の書き手」の 1 つだけで、逆順に取る経路がないこと（§5.4）。
- **close の並行。** close が、進行中の Flush・Compaction・Reclaim の終わりを待ってから Flush とチェックポイントを書き、その後の commit を `Closed` で断ること。ReadView とイテレーターが残っている間は、close がそれらの版のブロックを再利用しないこと（F5）。
- **取り込みの終わり方。** 取り込みを、commit 記録の前に競合・中止・ジャーナルの書き込みの失敗で終わらせ、それぞれで `pending_outputs` から外れて出力のブロックが空きに戻ること。取り込みの応答が版に入れた後にだけ返ること（§5.3）。
- **順序の領域（r6）。** 時刻が逆順に届く 2 つの Range を 1 つの L2 に適用し、後の適用が `OutOfOrderApply` で拒否され、MemTable にも論理差分ログにも入らないこと（§6.4）。
- **依存の位置。** `requires_lsn > flushed_lsn` の Reclaim と GC Compaction の VersionEdit を版の書き手に渡すと、反映せずに Flush を求めること（§5.4）。

### 13.3 破損検出（M1）

M1 の失敗原因は仮説の段階なので、検査の時点が違う 2 つの試験と対照を分ける。`TableMeta.crc` は表のフッター・メタデータ・索引ブロックの CRC で、open（§5.6）と再オープン（F8）で検査する。データブロックはブロックごとの CRC を持ち、読むときに検査する。正常な対照で読んだブロックがキャッシュに残ると、破損させた後もディスクを読まずに正常な結果を返せるので、対照と各試験は**独立したコピーを別のプロセスで、ブロックキャッシュを共有せずに**行う。

1. **open 時の検査。** コピー A の、ある表の索引ブロックを破損させてから開く。open が失敗し、エラーに表の ID が含まれること。
2. **走査時の検査。** コピー B で、L1 の診断 API から固定したキーの表の ID・データブロック・オフセットを特定し、B を閉じてそのデータブロックのバイトを破損させる。B を別のプロセスで開き（open は成功する）、キーを読む。`FaultInjectingFile` の読み取り記録と CRC 検査の計数で、(a) 対象オフセットの実際の read が起きたこと、(b) CRC エラーが返ること、(c) 走査が早期に止まって対象に到達しなかった場合は、それが到達しなかったこととして区別して報告されること、をそれぞれ確認する。
3. **対照。** 破損させていないコピー C を別のプロセスで開き、同じキーを読み、2 と同じオフセットの read が起きて正しい値が返ること。

### 13.4 性能計測

- 比べるのは 3 つ: 公開版 v0.8.17、#920 の実装（`77cb4b6b`）、本設計による再実装。同じビルド条件（release、同じ Rust のバージョンと機能フラグ）、同じデータ、L7 の公開 API だけを使い、各文の結果の値と件数を正解集合とすべて照合する。
- 旧版データの生成は計測とは別の手順にし、各版が自分の形式で開く。移行の進み具合はジョブ状態で判定する。
- 用途ごとの指標と、退行の向き:

| 用途 | 指標 | 退行の向き | 1 回の計測（run）内の観測数 |
|---|---|---|---|
| 点検索 | p50 / p99 の遅延 | 大きいほど悪い | 100,000 回の検索 |
| 範囲走査・降順 LIMIT | rows/s、p99 の遅延 | rows/s は小さいほど悪い、遅延は大きいほど悪い | 1,000 回の走査 |
| 列検索 | 1 問合せの時間、読み取りバイト数 | 大きいほど悪い | 100 回の問合せ |
| 全文検索 | p50 / p99 の遅延、上位の順位の一致 | 遅延は大きいほど悪い、一致は 100% 必須 | 10,000 回の検索 |
| ベクトル検索 | p50 / p99 の遅延、recall@10、世代更新後の再ロード時間 | 遅延・時間は大きいほど悪い、recall は小さいほど悪い | 10,000 回の検索 |
| 大きなトランザクション | commit の時間 | 大きいほど悪い | 1（1 run 1 回） |
| 一括投入 | rows/s | 小さいほど悪い | 1（1 run 1 回） |
| 表の取り込み（§5.3） | 取り込み 1 回の時間（表の数 1、10、100 と版の大きさを変える）、チェックポイント 1 回の書き込みバイト数と同期の回数、同時に走る小さな commit の p99 の遅延 | 大きいほど悪い | 取り込みは 1（1 run 1 回）、小さな commit は 10,000 回 |
| 旧形式を採ること（§5.7） | 単一ファイルをその場で採る最初の書き込み用の open の時間と、読むバイト数（セクション索引、footer、索引ブロック）を分けて記録する（DB の大きさ 10 GB、100 GB、1 TB と表の数を変える。時間と読むバイト数が表の数で決まり、大きさによらないこと）。ディレクトリだけの旧形式を写す open の時間（1 GB、10 GB。v0.8.17 の close 1 回と比べる） | 大きいほど悪い | 1（1 run 1 回） |
| 旧形式の表の読み取り | 採った直後と、全量の Compaction の後の、点検索と範囲走査（上の行と同じ指標）。採った直後の読み取りは、データブロックの CRC32 を読むたびに確かめる費用を含む | 上の行と同じ | 上の行と同じ |
| close と open | close の時間、異常終了の後の open の時間（ジャーナルの長さを変える。O10 の同期の時間を分けて記録する） | 大きいほど悪い | 1（1 run 1 回） |

- 状態を分けて測る: 新規作成、移行中、移行後 / cold、warm / 単独、並行負荷あり、長い読み取りの保持あり。
- **反復と集計。** 10 回の run は互いに独立したプロセスで、準備 3 回の後に行う。分位点（p50 / p99）は各 run の中の観測から求め、10 run の値の中央値と、ブートストラップによる 95% 信頼区間を報告する。1 run の観測数が 1,000 未満の用途では p99 を判定に使わない（保留とする）。1 run 1 回の用途は 10 run の中央値と最小・最大だけを報告する。
- **許容幅。** 退行の向きに対して、再実装の中央値が #920 の中央値から 5% 以内、判定に使える p99 は 10% 以内であり、どちらも v0.8.17 より悪くないこと。信頼区間が許容幅の境界をまたぐ場合は合格にも不合格にもせず保留とし、run を増やして測り直す。許容幅を超える用途があれば、その用途の配置（§12）を直すまで #920 をマージしない。

### 13.5 品質ゲート

- 該当モジュールを含むすべての機能構成で、MSRV と最新の安定版 Rust の両方で `cargo clippy -- -D warnings` を通す。


### 13.6 TLA+ による規則の検査

規則 F1〜F8（§5.2）、取り込みの手順（§5.3）、O1〜O10（§3.3）は、設計の段階で TLA+ のモデルに書き、TLC で到達できるすべての状態を調べた。AlopexDB の他のモデルと同じく、alopex リポジトリの `formal/` に置く（[alopex-db/alopex#1021](https://github.com/alopex-db/alopex/pull/1021)）。モデルの遷移には、本書の規則と同じ名前を付けている。

| 台帳 | モデル | 確かめる性質（不変条件） |
|---|---|---|
| `formal/inventory/FM-STORAGE-001.md` | `formal/tla/storage/SingleFileStore.tla` | 停止の後も開ける（`RecoverOpens`）。応答済みの書き込みと取り込みが残る（`AckedSurvive`）。捨てた書き込みが戻らない（`NoResurrection`）。残るのは commit の順の前半（`CommitOrderPrefix`）。1 つの lsn に 1 行（`OneRowPerLsn`）。読み手の版のブロックが変わらない（`ReaderStable`）。メモリの版が表だけを指す（`VersionIntact`） |
| `formal/inventory/FM-STORAGE-002.md` | `formal/tla/storage/SingleFileOpen.tla` | 書き手は 1 つ（`OneWriter`）で、ロックを持つ（`WriterHoldsLock`）。書き手は今の `X.alopex` に書く（`WriterOnLiveFile`）。書き手のいる DB を読み手が開かない（`NoReaderBesideWriter`）。旧版が動いている間は新しい版が読み書きしない（`OldAlone`）。旧版が書くのは旧形式の間だけ（`OldOnlyOnLegacy`）で、旧版が応答した更新は読める（`OldAckedReadable`）。旧形式を採る途中も電源断の後も、データが読める（`DataReachable`）。応答した書き込みが巻き戻らない（`AckedSurvive`）。旧形式から採らなかった行が戻らない（`NoResurrection`）。新しい形式の `X.alopex` の横に、説明のない稼働中のサイドカーが残らない（`NoStrandedSidecar`）。新しい版の書き手が閉じた後は `X.alopex` だけ（`SingleFileAtRest`）。止まった後に残る名前は、途中で止まった移行か旧版が作ったものだけ（`LeftoversExplained`） |

**障害。** どちらのモデルも、プロセスの強制終了（ページキャッシュは残る）と電源断（同期していないものは失われうる）を別の遷移にし、どの順にも起こせる（§5.9）。`SingleFileStore` の電源断は、同期していないブロックとチェックポイントの枠のそれぞれについて、古い内容・新しい内容・途中まで（チェックサムが合わない）のすべての組み合わせを残す。障害 2 回の構成で、強制終了の後に開き、その回復の途中で電源が落ちる順序を含む。`SingleFileOpen` は、新しい版の 2 つのプロセスと v0.8.17 の 1 つのプロセスを持つ。旧版の open は v0.8.17 のコードの順（ロックファイルを開く、`flock`、復元、書き込み、close、終了）に分け、新しい版の close と任意の順で交わる。電源断は、同期していない名前の操作、ジャーナル、ヘッダー、後ろに足した領域を、それぞれ古い状態か新しい状態にする。旧版の close が置き換えた `X.alopex` が前の inode 番号を再び使うことと、ジャーナルを読むときの I/O エラーも遷移にある。

**レビューの反例の再現。** r11 のモデルに、レビューの 2 つの Blocker の手順をそのまま入れ、TLC が同じ反例を出すことを先に確かめた。新しい形式に切り替えた後に旧版が書ける反例は 16 状態（レビューと同じ）、強制終了の後の回復中の電源断で応答済みの行が消える反例は、r12 で open の同期だけを外した構成（`no_open_sync_acked`）で 11 状態である。

**結果。** 固定版の TLC（alopex の CI と同じ v1.7.4、`tla2tools.jar` の SHA-1 `bee4a54f3ee3d4afc347c3240ec2d9e93b075104`）で調べた。

| モデル | 構成 | 範囲 | 状態（異なる状態） | 深さ | 結果 |
|---|---|---|---|---|---|
| `SingleFileStore` | `SingleFileStore.cfg` | 書き込み 2、障害 2 | 17,099,278（6,172,730） | 25 | 反例なし |
| | `SingleFileStoreCompact.cfg` | Compaction、書き込み 2、障害 1 | 10,844,007（3,535,334） | 24 | 反例なし |
| | `SingleFileStoreReader.cfg` | Compaction と読み手、書き込み 3、障害なし | 92,972,768（19,946,704） | 28 | 反例なし |
| | `SingleFileStoreIngest.cfg` | 取り込み、書き込みと取り込みで 2、障害 2 | 88,272,753（29,143,535） | 27 | 反例なし |
| | `SingleFileStoreIngestCompact.cfg` | 取り込みと Compaction、書き込みと取り込みで 3、チェックポイントの世代 3、障害 1 | 205,035,047（50,125,125） | 31 | 反例なし |
| `SingleFileOpen` | `SingleFileOpen.cfg` | 旧形式のディレクトリと `X.alopex.lock` から | 214,495,531（56,670,586） | 89 | 反例なし |
| | `SingleFileOpenLegacyFile.cfg` | 旧形式のコンテナと `X.alopex.lock` から | 76,336,912（19,080,442） | 81 | 反例なし |
| | `SingleFileOpenLegacyBoth.cfg` | コンテナ、稼働中のサイドカー、`X.alopex.lock` から | 87,377,869（20,894,617） | 78 | 反例なし |
| | `SingleFileOpenLegacyMarker.cfg` | v0.8.7 の印とディレクトリから（ロックファイルなし） | 479,415,789（131,414,404） | 90 | 反例なし |
| | `SingleFileOpenNew.cfg` | 新しい形式の `X.alopex` から | 1,820,231（381,740） | 45 | 反例なし |

`SingleFileOpen` の各構成は、新しい版のプロセス 2 つ、open 5 回まで、旧版の open 1 回（書き込み 1 回）、電源断 1 回までである。`SingleFileStoreIngestCompact.cfg` は、チェックポイントの世代 4 では、今回の実行の時間と領域に収まらなかった（幅優先で深さ 20 まで、異なる状態 53,683,696 に反例なし）。世代 3 でも、取り込み表を守らない構成（`ingest_unheld`）は 12 状態で反例を出すので、世代 3 で全状態を調べた。

規則を 1 つずつ外した構成は、`SingleFileStore` の 13 構成と `SingleFileOpen` の 20 構成のすべてで、外した規則が防ぐはずの不変条件で反例が出た（どの規則を外すとどの性質が破れるかは §5.9 の表）。状態数と反例の長さは alopex の `formal/evidence/FM-STORAGE-001_20261217_summary.md` と `FM-STORAGE-002_20261217_summary.md` にある。

**r12 を書く途中でモデルが見つけた穴。** 5 つあり、§0.4 に挙げた。規則で直した 3 つ（O10、取り込み表を表の一覧に入れる時期、O5）は、その規則を外した構成（`no_open_sync`、`ingest_early_tabs`、`keep_leftover`）で反例が出る。残りの 2 つは、close が約束する範囲の書き直し（O8）と、モデルの回復の誤りの修正である。

**モデルにないもの。** 次はモデルの外で、§13.1 の試験か、実装の段階のモデルの拡張で扱う。

- 時刻。`last_commit_ts`（§5.1）と、取り込み表の時刻のうち commit の順を超える部分。モデルの時刻は commit の lsn だけで、`ingest_ts` は lsn として持つ。
- チェックポイントの根と本体の分け方（§5.1）。モデルのチェックポイントは枠 1 つに収まる。本体のブロックを根より先に同期し、F5 で守ることは、表のブロックと同じ規則なので、表の場合で確かめた。
- 1 つのジャーナルのブロックに複数の記録を置くこと、セクタの単位の詰め物（F1）。モデルは 1 ブロックに 1 記録である。前提（あるブロックへの書き込みが他のブロックを変えない。§5.9）は §13.1 の試験で確かめる。
- `pending_outputs`。モデルでは Flush と Compaction の出力を書くことと版に入れることが 1 つの遷移なので、その間がない。
- 取り込みの L2 の競合検査、索引とカタログの書き込み、同時に 2 つ以上の取り込み（§5.3）。モデルの取り込みは 1 つずつで、表は 1 ブロックである。
- 旧形式を採るときにどの表と行を選ぶか（§5.7）と、後ろに足した領域の中身。モデルは名前、ロック、ヘッダー、ジャーナル、ファイルの長さと世代だけを持つ。表と行の選び方は §13.1 の fixture で、v0.8.17 のバイナリを期待値にして確かめる。
- ブロックの境界に揃わない旧形式の表（§5.1）。`SingleFileStore` のブロックは境界に揃っている。
- 旧版が close の途中で止まって残す `X.alopex.tmp`。O4 手順 7 が消すが、その名前はモデルにない。
- `ConvergePolicy::Never` で動く v0.8.17 と、v0.8.7 以前の版（ロックを取らない）。どちらも対応外（§17）。
- キャッシュ（C1）。名前を持たないので、ファイルの状態に現れない。
- ファイルの伸長と縮小、ジャーナルの途中の媒体の破損。チェックサムが合わない記録をジャーナルの終わりとして扱う（LSM1 と同じ。S4）。同期済みのブロックが後から壊れるのは媒体の故障で、電源断のモデルの外にある。
- 範囲の小ささ。`SingleFileStore` はブロック 4 つ、書き込みと取り込みを合わせて 3 つまで、チェックポイントの世代 4 つまで（取り込みと Compaction の構成は 3 つまで）、障害 2 回まで。`SingleFileOpen` は新しい版のプロセス 2 つ、open 5 回まで、旧版の open 1 回とその書き込み 1 回まで、電源断 1 回まで（構成ごとの値は台帳にある）。

**実行。** alopex の作業ツリーで、`java -cp tla2tools.jar tlc2.TLC -config <cfg> <tla>` を各構成について実行する（台帳の Verification の行）。正常系で最も大きい構成（`SingleFileOpenLegacyMarker.cfg`）は 3 コアで約 56 分かかり、状態の待ち行列に数 GB の領域を使う（`-gzip` で小さくなる）。

### 13.7 論理層と版の書き手の最悪の割り込み手順

r9 までの §13.6 のうち、r10 でも同じ規則で成り立つものを、番号を変えずに残す（番号はレビューのスレッドが参照している）。ファイルの中の手順と開く手順の割り込み（W1、W2、W11〜W34）は、§13.6 のモデルが網羅するので削除した。

**W3 削除マーカー（High）**

(a) 保持:

1. MemTable M1 に `k@30`、M2 に削除マーカー `k@50` がある（M1 が古い）。
2. 作られた順の導入の規則で、M1 の Flush（表 U）が導入されるまで、M2 の Flush（表 T）は導入されない（§5.4 手順 2）。
3. Compaction の計画（基準の版 20）は入力 {T}。入力以外の U が `k` を含むので、削除マーカーは残す（§5.5 条件 2）。
4. 並行して U を含む Compaction が V を出力し、版 21 として導入する。
5. 手順 3 の Compaction はマーカーを残し、何も除去していないので、§5.4 手順 2 の 3 条件の検査を行わずに確定する。V が `k@30` を持っていても、マーカー `k@50` が出力に残るので `k` は復活しない。試験の判定条件は「削除済みの値が、保持すべきどの read_ts でも見えないこと」とする。

(b) 実際の除去:

1. 最下層の Compaction の入力が {T, U}。`gc_safe_point = 60 > 50`。
2. 古い版の源を列挙する。版の他の表に `k` を含み `smallest_ts <= 50` のものはない。MemTable は作られた順に M1 が先に導入済み。取り込んだ表は削除マーカーを含まず、`ingest_ts` はそれを確定した commit の時刻なので、`k@50` より前に確定した取り込みは版に入っていて入力の重なり検査の対象になる。ジャーナルの再生は `commit_lsn(k@30) < commit_lsn(k@50) <= flushed_lsn` なので `k@30` を戻さない。
3. したがってマーカーと `k@30` を除去してよい。反映の前の再検査（§5.4 手順 2）は、この列挙が漏れた場合の安全装置で、正常なら拒否しない。

(c) 取り込みの削除マーカー: 削除マーカーを含む表の取り込みは §5.3 手順 3 の `IngestReady` で拒否されるので、取り込みが「古い版より先にマーカーを置く」源になることはない。

**W4 Changefeed の再開と回収後の保持（High）**

1. カーソルが 100 で、保持者として 100 を宣言している（永続）。
2. B（110）と C（120）の差分が commit と同じ確定点で `__changelog__/` に書かれる。
3. Flush・ジャーナルのブロックの再利用・close の後、`X.alopex` を別の場所に写して開く。保持者を復元してから回収が始まるので、100 より新しい差分は残る。カーソル 100 から B と C が得られる。
4. 保持者が 150 まで進み、`authorize_changelog_gc` が 150 未満の差分を削除し、同じ commit で `changelog_gc_floor = 150` にする。
5. 別の Changefeed が `hold(Changefeed, 100)` を呼ぶ。比較と登録は手順 4 と同じロックで直列化されているので、`ChangelogTruncated { available_from: 150 }` を返す。所有者は 100〜150 を gap として購読者に明示する。手順 4 の前に登録できていれば、回収は 100 で止まる。

**W5 保持の解除と回復の順序（High / Medium）**

1. 分散 txn D が prepare 済みで、時刻 200 を保持している。保持の上限を超えても、D は期限では外れない。
2. 調停者が abort を永続化した後にだけ `release(D, TxnResolved)` が通る。
3. 強制終了して再オープンする。F8 の回復でチェックポイントを書いた後に、D の保持者と `gc_safe_point` を KV から復元してから、回収を始める。ブロックの再利用（F5）は物理の版だけで決まり、論理の保持とは関係しない。順序はこの 1 か所にしか書かれていない。
4. `hold(150)` と `begin_at(150)` は、`gc_safe_point = 180` なら同じロックの下で拒否される。

**W6 follower の読み取り（High）**

1. Range 7（epoch 3）の現 epoch の開始と `gc_safe_point` は 5。読み手が見なければならない更新は index 30 で、`commit_ts = 20`。follower は index 32（`closed_ts = 25`）まで適用し、`visible_ts = 30`。
2. 読み手が `begin_at(10, [{range 7, epoch 3, min_applied_index 30, required_write_ts 20}])` を呼ぶ。`required_write_ts = 20 > read_ts = 10` なので `ReadTsBelowRequiredWrite`。待っても直らないので、上位は新しい read_ts で始め直す。
3. `begin_at(20, …)` は `20 <= 20 <= 25` で、index も 32 >= 30 なので通り、必要な更新が見える。`begin_at(28, …)` は `closed_ts = 25 < 28` なので `NotYetApplied`（上位は待つ）。
4. `read_ts = 200`、`closed_ts = 150` も 3 と同じく `NotYetApplied` になる。epoch 3 の開始より前の `read_ts` なら `ReadTsTooOld`、epoch が 4 になっていれば `EpochMismatch`。index まで適用されたことだけを知りたい呼び出しは `wait_applied` を使い、可視性は約束しない。

**W7 移行の所有者（High）**

1. 所有者 A が lease を取得し、`OwnerGrant { token 5 }` を受け取る。
2. lease が B に移り、所有者キーに token 6 が書かれる。表の世代は G1 のまま。
3. A が新しいトランザクションを始め、所有者キーを読む（6）。
4. A の commit 条件は「現在の所有者キー（6）が A の `OwnerGrant`（5）と一致する」で、一致しないので `FencedOut`。
5. A は再試行で `OwnerGrant` を更新できない。lease の取得からやり直す。

**W8 再送要求（High）**

1. 要求 R の初回が応答を失い、クライアントが再送する。初回の実行がまだ commit されていない。
2. 初回と再送がどちらも `__requests__/R` を「なし」と読み、どちらも書き込み集合に入れる。
3. 先に commit した方だけが確定する。後の方は競合になる。
4. 再試行した方は記録を読み、`payload_hash` が一致すれば記録した結果を返す。

**W9 一括投入の範囲への並行 INSERT（High）**

1. txn T が範囲 [a, z) を一括投入する。範囲の読み取りとして [a, z) を読み取り集合に入れ、既存の行を before として読む（`m` はない）。
2. txn U が `m` を INSERT して commit する。
3. T の commit の検証で、[a, z) の範囲の読み取りが U の書き込みと競合する（§6.1）。T は読み直して再試行し、今度は `m` を before に含める。
4. U が T の後に commit した場合は、U の `m` の before が T の取り込んだ版になる。どちらの順でも、各 commit の差分は前後の `ReadView` の差と一致する（§13.2）。

**W10 停止状態と Flush（High）**

1. commit 100 がジャーナルに同期され、MemTable への適用の途中で失敗する。`applied_lsn` は 99 のまま。L2 は停止状態になり、`visible_ts` も進まないので、読み手は commit 100 の一部を見ない（`commit_ts <= read_ts` が偽）。
2. 並行して古い immutable MemTable の Flush が反映（§5.4 手順 2）に達する。版の書き手は L2 が停止状態なので版を変えない。停止状態の前に反映を終えていた Flush は `flushed_lsn <= 99` である。
3. close は停止状態を見て、何も書かずに失敗する（§5.8）。
4. 再オープンでジャーナルの 99 より後を再生し、commit 100 を完全に適用する（F8）。

## 14. 決定事項

| # | 論点 | 決定 | 理由 |
|---|---|---|---|
| 1 | 確定点 | 論理変更は L2 の commit 記録、物理変更は L1 のチェックポイント（F6）。物理変更は論理内容を変えない | r1 は両方が可視性を決めており、取り込みや索引の途中状態が見えた。RocksDB の `IngestExternalFile` は MANIFEST の確定（LogAndApply）の後に seqno を公開するので、取り込みの確定点をジャーナルの commit 記録に置く本設計とは順序が違う（差分 D3。§5.3） |
| 2 | 版の永続化 | `X.alopex` の 2 つの枠に、版の全量のチェックポイントを交互に書く。表を同期してから古い方の枠に書き、同期する（F6、LSM1 の S1、S2） | LSM1 と同じ。r9 の版ファイルと `CURRENT` は名前の操作を要し、ディレクトリの同期の前提が増えた。2 つの枠ならファイルの中で閉じ、名前を変えない |
| 3 | 単一ファイルと運転中の形 | 表もジャーナルも `X.alopex` の中のブロックに置き、運転中もプロセスの終了後も DB の名前は `X.alopex` だけにする。キャッシュと一時ファイルはメモリか、`O_TMPFILE` で名前を持たずに作ったファイルに置く。名前を付けて作ってから消す方式は、その間の異常終了で名前が残るので使わない（§3.3 C1） | 依頼者の要件は「プロセスの終了後は単一ファイル。生きている間は一時ファイルやキャッシュを認める」。r9 の作業領域と close での書き出しは、異常終了の後に作業領域が残り、この要件を満たさなかった（§0.2）。LSM1 は同じ形で実運用されている |
| 4 | 行配置の移行方式 | 新しい物理 ID + 段階をスキーマ世代として commit + バックフィル + `gc_safe_point` 後の回収 | TiDB の物理 ID と DDL reorg、F1 の中間状態と同じ。同じ物理キー空間での付け替えは旧世代の読み手と衝突する |
| 5 | スキーマ世代の検証 | 表ごとの世代キーを、依存した表について読み取り集合に入れる | 検証と commit が同じ直列化区間になり、0 件更新も検証できる。別の検証フックを持たずに済む |
| 6 | 保持 | `RetentionRegistry` に保持者を登録し、L2 が保持の対象ごとの下限（`mvcc_floor`、`changelog_floor`）と `gc_safe_point` を一か所で計算する | v0.9 の Changefeed、分散トランザクション、Range 複製が同じ仕組みに載る。読み手がいないときに下限が現在時刻まで進んで履歴を失うことがない |
| 7 | ブロックファイルの境界 | L1 内部の `BlockFile` trait を `X.alopex` への読み書きの唯一の入口にし、表の書き手もこれを通して書く（§5.8） | 本番と故障注入で同じコードを通せる。表の形式は既存の SSTable のままで、書き手が `<id>.sst` を作る代わりに `extent` に書くことだけを変える（S8） |
| 8 | 互換の対象 | 公開版（v0.8.17 以前）の形式だけ。#920 の未公開ブランチが書いた `int_pk` / `int_pk_migrating` は対象外 | 互換の約束は公開版で保存したデータに対するもの。未公開ブランチの形式を残すと、旧配置と同じ物理キー空間での付け替えが再び必要になる |
| 9 | カタログ解決のコスト | 世代をキーにした共有キャッシュ + `SchemaSnapshot` は表ごとに初回だけ解決 | キャッシュに当たれば追加コストは世代の比較 1 回、という見込みは仮説で、§13.4 の三者比較で確認する |
| 10 | 同期 API と移行 | 移行と保守は背景ワーカー。同期 API は時間枠でバッチを実行しない | 1 回の同期 I/O で枠を超えうるため、枠では最大時間を保証できない |
| 11 | 削除と再利用 | ブロックを再利用してよいのは、メモリの版、同期済みのチェックポイント、書き中のチェックポイント、読み手の版、`pending_outputs` のどれにもないときだけ。空きは版から導き、空きの一覧を持たない（F5） | LSM1 の再利用の条件（S3）と同じ。r2 の Blocker はすべて、持ち主の同意なしに消したことから出た。どの条件を外しても §13.6 で反例が出る |
| 12 | 開く手順 | DB の名前は `X.alopex`、旧形式の間だけ `X.alopex.d/` と `X.alopex.lock` もある。`X.alopex` 自体を `flock` でロックし、ロックの後に名前の先を確かめ直す。旧形式の名前がある間は `X.alopex.lock` もロックする（O1〜O3、O9）。書き込み用の open は、何かを判断する前にファイルとディレクトリを同期する（O10） | LSM1 はロックを DB のファイル自体に取る（S6）。v0.8.17 は `X.alopex.lock` だけをロックするので、それも取らないと旧版と同時に動く。確かめ直し、`X.alopex.new` のロック、旧版のロックのどれを外しても反例が出ることを §13.6 で確かめた |
| 13 | 差分の履歴 | 論理差分ログを commit と同じ確定点で KV に書き、Changefeed の保持者で回収を止める | ジャーナルに依存すると、ブロックの再利用で再開に必要な履歴が失われる。KV にあれば `X.alopex` の表に入る |
| 14 | 保持の解除 | 保持者の種別ごとに解除できる者と証拠を決め、`gc_safe_point` は永続化して単調にする | Changefeed の gap と、分散 txn の解決は意味が違う。下限が過去に戻ると回収済みの版を読もうとする |
| 15 | 可視性の公開 | `commit_ts <= read_ts`、`visible_ts` は適用の後に進め、結果不明なら停止して再生で揃える | 同期後の適用失敗で部分状態を見せないため |
| 16 | 規則の数 | ファイルの中は F1〜F8、開く手順は O1〜O10 だけで決める。手本の手順を採り、手本と違う 4 か所（D1〜D4）だけを自分で決める | r1〜r9 の指摘は、自分で組み立てた手順から出ていた。自分で決めるものを要件が強いる 4 か所に絞った。D4 は、旧版のバイナリとの関係を r10 が見落としていたので足した（§11.7） |
| 17 | 単体で渡せる境界 | 単体で渡せるのは、どのプロセスも開いていない間の `X.alopex` を写したものだけ。書き込み用に開いている間に写したものは対応しない | 写す途中でもブロックが書き換わるので、写したものはどの時点の状態にもならない。閉じた後なら `X.alopex` 1 つが DB の全部で、写すだけで渡せる（r9 の export は要らなくなった） |
| 18 | 運転中の回収 | 版の参照カウントと `pending_outputs` だけで再利用を決める。回復でブロックやファイルを列挙して分類しない | 空きは版から導くので、分類が要らない（F5）。RocksDB の obsolete file、Pebble の zombie から obsolete への遷移と同じ考え方 |
| 19 | 版の書き手（§5.4） | 版を変える操作は 1 つの書き手が 1 つずつ、直前の版に対して前提を検証してから反映する。ロック順は「commit の直列化区間 → 版の書き手」だけ | Pebble の `logLock`、RocksDB の `LogAndApply` の書き手の列と同じ。r6 までの入場券と収束の順序は、手順ごと削除した |
| 20 | 依存の前の耐久化 | 記録を根拠に別の永続状態を変える前に、その記録を耐久化する。耐久化は「このプロセスが書き、その同期が成功した」ことでだけ作る。同期の失敗は致命で再試行しない（S9）。回復は新しい epoch で書き、Flush とチェックポイントを書いて同期してから書き込みを受ける（F8、S7） | r4〜r6 の Blocker は、読めた記録を耐久化を確かめずに根拠にしたことから出た。F8 の Flush を外すと応答済みの書き込みが失われ、epoch を外すと捨てた書き込みが戻ることを §13.6 で確かめた |
| 21 | 規則の検証 | F1〜F8 と O1〜O10 を TLA+ で書き、電源断で同期していないブロックが残る・消える・途中で切れるのすべての組み合わせを TLC で探索する。規則を 1 つずつ外した構成が反例を出すことも確かめる。モデルは AlopexDB の他のモデルと同じく alopex の `formal/` に置く（§13.6） | AlopexDB は並行性と障害回復の要件を TLA+ で検査する。r9 までの Python のモデルはこの慣行に従っておらず、削除した。前例（#282 など）でモデルは alopex の `formal/` にあり、docs には置いていない |
| 22 | v0.9 の範囲 | Changefeed は保持の契約と論理差分ログの境界だけ、follower read は `begin_at` の照合の契約だけを本書の範囲にする（§17） | 検証すべき範囲を、v0.9 で実装するものに絞る |
| 23 | 由来の識別 | チェックポイントの `db_uuid` と、記録とチェックポイントの `epoch` だけにする | r9 の `run_id`、`closed_run_id`、移す元の識別は、複数の名前を比べるために要った。名前が 1 つになったので要らない。`db_uuid` をヘッダーでなくチェックポイントに置くのは、ヘッダーを旧形式と同じ配置にするためである（§5.1）。epoch は、再利用したジャーナルのブロックに残る古い記録を見分けるために要る（D1） |
| 24 | 版の自己完結 | チェックポイントは、それだけで物理状態を復元できる全量を持つ。論理状態に依存する物理変更は、依存する位置を反映の前の検査（`requires_lsn`）にし、版の書き手は `flushed_lsn` がそれに届くまで反映しない（§5.4） | r5 は Reclaim の Edit が WAL にだけある論理状態に依存した。`requires_lsn` はチェックポイントに書かず、版の書き手の検査にだけ使う |
| 25 | 失敗の扱い | 同期や書き込みが失敗した操作は、結果を不明として部品を停止状態にし、再オープンの F8 に決めさせる。運転中に元に戻す手順は持たない（§5.8） | 前のチェックポイントは F6 で古い方の枠にあるので、どこで止まっても再オープンで続けられる。r5〜r7 の、結果が不明な操作の後に元に戻す手順や結果を確かめる API は要らなくなった |
| 27 | ロック | `X.alopex`（なければ旧形式の `X.alopex.d/`）自体に `flock` を取る。書き込みは排他、読み取り専用は共有、取れなければ待たずに `Locked`（O2）。旧形式の名前がある間だけ `X.alopex.lock` も使い、新しい形式になり稼働中のサイドカーがなくなったら、close がロックを待たずに取れたときだけ名前を消す（O4、O8、O9） | LSM1 と同じくロックを DB のファイル自体に取る（S6）。ロックはプロセスの終了で OS が外す。`X.alopex.lock` は旧版を締め出すために要り、消してよい理由は §5.7 にある |
| 26 | 順序の領域（§6.4） | 1 つの L2 は 1 つの順序の領域で、時刻が戻る適用は `OutOfOrderApply` で拒否する。複数の Range の同居は v0.9 では実現せず、満たすべき 3 つの契約だけを定める | 同居の実現には、領域ごとの単調性、FIFO、安全な上限を一度に設計する必要があり、v0.9 の基盤の範囲を超える（alopex-db/alopex#440） |
| 28 | 旧形式の移し方 | 旧形式の単一ファイルは、表を動かさずにその場で採り（O4）、表は Compaction が少しずつ新しい形式に書き直す（S13）。コンテナを持たない旧形式だけを写す（O6）。旧版へ戻す道は作らない | 対象の大きさは約 1 TB（§0.3）で、open で全量を書き直すと時間が DB の大きさに比例する。DuckDB は版の更新でヘッダーだけを書き直し（S12）、RocksDB は新しい表の形式を新しく書く表にだけ使う（S13）。旧形式の表はそのバイト列のまま読める（S8） |
| 29 | 移行の確定点 | 稼働中のサイドカーがあれば、`lsm.wal` を消して `X.alopex.d/` を同期した時点を確定点にする。なければ巻き戻し用のジャーナルの削除（O4、O6） | v0.8.17 は `lsm.wal` があればサイドカーを使い、単一ファイルのヘッダーを見ない（[`lsm/mod.rs` L822](https://github.com/alopex-db/alopex/blob/62e890258a775a33f1e7d1fb823a6ac621938a88/crates/alopex-core/src/lsm/mod.rs#L822)）。v0.8.17 自身も単一ファイルを置いた後に `lsm.wal` を消してサイドカーを退役させる（S18）。ジャーナルの削除を確定点にすると、確定の後も旧版がサイドカーから書き込みを再開できる（r11 の穴、`journal_commit` の反例） |
| 30 | 起動時の同期 | 書き込み用の open は、判断の前に `X.alopex`、`X.alopex.d/`、親ディレクトリを同期し、失敗を致命とする（F8、O10） | 強制終了の後は、前のプロセスが書いて同期していない内容がページキャッシュにあり、開いたプロセスはそれを読んで判断する。その後の電源断で根拠が消える（r11 の穴、`no_open_sync` の反例）。PostgreSQL も異常終了の後の起動でデータディレクトリを同期する（S14） |
| 31 | 取り込んだ表の扱い | 表を同期してから commit 記録を書き、表の一覧に入れるのは次の Flush。commit 記録がどれかの版のジャーナルにある間は表を守り、回復は表を写さずに戻す。表の時刻はチェックポイントに持つ（§5.3） | 取り込みも commit の順の中にある。先に表の一覧に入れると、電源断の後に前の commit がなく取り込みだけがある状態になる（`ingest_early_tabs`）。どの規則を外しても §13.6 で反例が出る |

**判断をお願いしたいこと（1 件）。** 旧形式を採る途中で異常終了すると、次に新しい版で書き込み用に開くまで、`X.alopex` の横に `X.alopex-journal`（と、手順によっては `X.alopex.new`、`X.alopex.d/`、`X.alopex.lock`）が残る。その間に `X.alopex` だけを写すと、確定点の前の状態では、写したものは単体で開けないことがある（レビュー指摘 [4959290376](https://github.com/alopex-db/docs/pull/60#discussion_r4959290376)）。

| 案 | 内容 | 手本 | 代わりに負うもの |
|---|---|---|---|
| A（推奨） | このまま受け入れる。§3.3 の「close が約束すること」は、正常に閉じた後だけ `X.alopex` 1 つであることを約束し、異常終了の後は次の書き込み用の open が片付ける | SQLite の hot journal と同じ。SQLite でも、書き換えの途中で異常終了した DB ファイルは、残った hot journal と組でしか元に戻らず、次に開いたプロセスが巻き戻す（S11） | 移行の途中で異常終了した DB は、次に新しい版で開くまで、単体で写して渡せない。移行は v0.8.17 からの 1 回だけで、ふだんの運転では起きない |
| B | 巻き戻しの記録を `X.alopex` の中に置き、ジャーナルのファイルを持たない | 該当する手本がない。旧形式の領域の中に記録を置けば旧版の読み手と衝突し、領域の外に置けば元の長さに切り詰める巻き戻しと両立しない | 本書が自分で組み立てる手順が 1 つ増え、モデルと試験もそれに合わせて作る |


## 15. 参考実装

| 本書の要素 | 参考実装 |
|---|---|
| 1 つのファイルの中のブロック、2 つの枠のチェックポイント、ブロックの再利用、ジャーナルの再生、close、ロック | SQLite の LSM1 拡張（[`ext/lsm1/` at `3f523613`](https://github.com/sqlite/sqlite/tree/3f523613528194d3487853ed6e5367c6f215ec4f/ext/lsm1)。§3.6.1 の S1〜S6） |
| 途中で止まった書き換えの巻き戻し、形式の版の更新、表の形式の移行 | SQLite の pager のジャーナル（§3.6.1 の S11）、DuckDB の `single_file_block_manager.cpp`（S12）、RocksDB の `format_version`（S13） |
| 回復の Flush、同期の失敗 | RocksDB（`avoid_flush_during_recovery`）、fjall（同期の失敗の後の書き込みの拒否）。§3.6.1 の S7、S9 |
| 取り込みファイルの可視性 | RocksDB（IngestExternalFile と global seqno） |
| 読み手の組の固定、リーダー資源 | RocksDB（SuperVersion、TableCache と `max_open_files`）、fjall（DescriptorTable） |
| watermark と pin | mini-lsm（`mvcc/watermark.rs`）、現行の `SnapshotRegistry` |
| 削除マーカーの除去と密度による Compaction、保守ワーカー | RocksDB（CompactOnDeletionCollector）、Pebble（tombstone 密度）、fjall（compaction worker） |
| 故障注入 | RocksDB（FaultInjectionTestFS）、Pebble（errorfs） |
| 規則の検査 | alopex の `formal/tla/`（TLA+、固定版の TLC） |
| スキーマ世代と commit 時検証 | TiDB（InfoSchema の版、SchemaChecker）、CockroachDB（descriptor lease、`WaitForOneVersion`） |
| 行コーデックと物理 ID | TiDB（tablecodec、`EncodeRowKeyWithHandle`、`EncodeIntToCmpUint`、パーティションと TRUNCATE の物理 ID） |
| 移行ジョブ | TiDB（DDL reorg、`StateWriteReorganization`）、F1（オンライン非同期スキーマ変更の中間状態） |
| ラベル対応 | hnswlib（外部ラベル ↔ 内部ノード）。MVCC の公開条件は本書 §9.2 |

## 16. 既存文書への反映

本書が固まってから、別の PR で反映する。

| 文書 | 節 | 反映内容 |
|---|---|---|
| [alopex-db-design-spec.md](../concepts/alopex-db-design-spec.md) | §3.1 LSM-Tree Storage Engine | `X.alopex` の配置、チェックポイント、ジャーナル、回復、TableCache、開く手順を本書 §3.3、§5 に合わせる。§3.1.2 の「最下層では削除マーカーを即時除去」を §5.5 の条件に改める |
| 同上 | §3.2 Transaction Manager | commit パイプライン、`ReadView`、保持の契約を本書 §6 に合わせる |
| [file-format-comparison.md](../tech/file-format-comparison.md) | Alopex 単一最終ファイル方針 | 「確定した状態は単一ファイル」は変えない。運転中も `X.alopex` 1 つで、キャッシュと一時ファイルは名前を持たないことを、本書 §3.3 への参照として加える |
| alopex リポジトリ `docs/single-file-convergence.md` | 起動時の判定、ロックファイル | 「`lsm.wal` の有無」による判定を、§3.3 の開く手順と §5.7 の旧形式を採る手順に改める。ロックファイルを残す D8 を、新しい形式になった後は close がロックを待たずに取れたときだけ消す扱い（§5.7）に改める（実装時） |

## 17. 非目標

- **旧版へ戻すこと。** 旧形式を採った後の `X.alopex` は、旧版（v0.8.8〜v0.8.17）では開けない。旧版は版のエラーを返し、ファイルを変えない（§3.3）。新しい形式から旧形式へ書き出す道は作らない。
- **v0.8.7 以前の版との同時の起動。** v0.8.7 以前の版はロックファイルを使わず、新しい版の `X.alopex` を見ないので、締め出せない（§5.7）。
- **書き込み用に開いている間の `X.alopex` を写して使うこと。** 写す途中でブロックが書き換わるので、写したものはどの時点の状態にもならない。単体で渡すのは、どのプロセスも開いていない間の `X.alopex` である（決定 17）。
- **複数のプロセスからの同時の読み書き。** 書き込み用の open は `X.alopex` を排他でロックし、他のプロセスの open は `Locked` で失敗する（O2）。読み取り専用の open どうしは共有できる。書き手のいる DB を別のプロセスから読む仕組みは作らない。`flock` が使えない環境では、書き込み用の open を `Unsupported` で失敗させる。
- クラスタ層の Range 分割・移動、Changefeed の配送、分散トランザクションの協調そのもの。本書は、それらが載る確定点・保持・時刻・適用位置の境界だけを定める（§6.4）。
- 物理キー形式のバイト列の変更。`CanonicalRowKey` の形式は維持し、`table_id` の位置の意味を物理 ID にする。
- **Changefeed の配送と再開の実装。** 本書が定めるのは、論理差分ログを commit と同じ確定点で書くこと（§6.5）、保持の契約（`changelog_floor`、`changelog_gc_floor`、`ChangelogTruncated`。§3.2、§6.3）、論理差分ログの読み出しの境界だけである。カーソルの管理、配送、再開の手順は、単一サーバーでは [#508](https://github.com/alopex-db/alopex/issues/508)、クラスタでは [#441](https://github.com/alopex-db/alopex/issues/441) の範囲とする。
- **follower read の実装。** 本書が定めるのは、`begin_at` が `RangeReadRequirement` を照合する契約（§6.2）と、適用位置と `closed_ts` を commit 記録で書くこと（§6.4）だけである。v0.9 の単一ノードでは Range の要求は空で、照合は関数単体の試験で確かめる（§13.2）。適用位置を待って読む経路（read-your-own-commit の障壁と複製への振り分け）は [#274](https://github.com/alopex-db/alopex/issues/274)、Range の配置は [alopex-db/alopex#440](https://github.com/alopex-db/alopex/issues/440) の範囲とする。
- **同期の失敗からの運転中の復旧。** 同期や部分書き込みに失敗した後は、停止して再オープンする（S9）。運転中に末尾を確立し直したり、元に戻したりする仕組みは作らない。
- **複数の Range を 1 つの L2 に同居させること。** 本書は、1 つの L2 を 1 つの順序の領域とし、時刻が戻る適用を拒否する（§6.4）。同居の実現は [alopex-db/alopex#440](https://github.com/alopex-db/alopex/issues/440) の範囲とし、本書は満たすべき 3 つの契約と契約試験だけを定める。
- **前提を確かめられない環境。** あるブロックへの書き込みが他のブロックを変えないこと、rename が古い名前か新しい名前のどちらか一方になること、親ディレクトリの同期で rename と削除が耐久化されること、`O_TMPFILE` かメモリでキャッシュを持てること、媒体のセクタの単位が分かることを、§13.1 の前提の試験で確かめられない環境は対応しない。
- **ジャーナルの途中の媒体の破損からの回復。** チェックサムの合わない記録をジャーナルの終わりとして扱う（LSM1 と同じ。§13.6）。同期済みのブロックが後から壊れる故障で、その後ろの応答済みの記録が失われることは防がない。
- **`ConvergePolicy::Never` の v0.8.17 と同じ名前を使うこと。** この設定の v0.8.17 は `X.alopex` を見ずに `X.alopex.d/` を DB とする（[`container.rs` L187–L199](https://github.com/alopex-db/alopex/blob/62e890258a775a33f1e7d1fb823a6ac621938a88/crates/alopex-core/src/lsm/container.rs#L187-L199)）。新しい形式の `X.alopex` の横でこの設定の v0.8.17 が `X.alopex.d/` に書くと、新しい版の書き込み用の open は競合として失敗し、何も消さない（§3.3「新しい形式の横の稼働中の WAL」）。両方を同じ名前で使うことは対応しない。
- **ディレクトリの DB。** v0.8.17 の、単一ファイルを使わずディレクトリを DB とする使い方は、本書の対象にしない。本書の旧形式は、`X.alopex` の名前を持つ DB の名前（`X.alopex`、`X.alopex.d/`、`X.alopex.lock`）だけである。

## 18. 実装順

1. L1: `BlockFile`（故障注入を含む。§5.8）、`X.alopex` の配置とチェックポイント（§5.1、F6）、ジャーナル（F1〜F3、D1）、ブロックの再利用（F5）、回復（F8）、版の書き手（§5.4）、表の書き手の書き込み先の差し替え（S8）、開く手順とロック（O1〜O10）、旧形式を採ることと巻き戻し用のジャーナル（D2、D4、§5.7）、TableCache。alopex の `formal/scenarios/FM-STORAGE-001.md` と `FM-STORAGE-002.md` の各行に、対応する実装の試験を書き入れ、§13.1 の障害注入で確かめる。B1・B3 と §13.1。
2. L2: commit パイプラインと `applied_lsn`・`visible_ts`・停止状態、範囲の読み取り、`ReadView` と SuperVersion、`RetentionRegistry` と `gc_safe_point`、取り込みの確定（差分 D3）、順序の領域と `OutOfOrderApply`、論理差分ログ、要求記録。§13.1 の取り込み・保持者と §13.2 の pin。
3. L3: 表ごとの世代キー、物理 ID、`SchemaSnapshot` と依存の登録。B2。
4. L4: `RowCodec`、`KeyAccessPlan`、論理差分の正規形、直接呼び出しの削除。B5。
5. L5: 共有キャッシュの公開条件と物理インデックス ID。B4。
6. L6: 移行ジョブ（世代による段階と commit 条件）と保守ワーカー、同期 API からの切り離し。High。
7. §13.3 の破損検出試験で M1 の原因を確定し、§13.4 の三者比較で #920 の性能を確認する。M2・Low。

### 参照ファイル一覧

確認基点 `77cb4b6b` の主な実装箇所（r11 の検査モデルは alopex の `formal/tla/storage/`）:

- `crates/alopex-core/src/lsm/{mod.rs, compact.rs, container.rs, snapshot.rs}`
- `crates/alopex-core/src/storage/publication.rs`、`crates/alopex-core/src/row_key_range.rs`
- `crates/alopex-sql/src/catalog/{persistent.rs, table.rs}`、`crates/alopex-sql/src/storage/key.rs`、`crates/alopex-sql/src/executor/{mod.rs, dml/row_key_migration.rs}`
- `crates/alopex-embedded/src/{lib.rs, hnsw_cache.rs}`、`crates/alopex-server/src/http/hnsw.rs`

旧形式（公開版 v0.8.17、`62e89025`）の確認箇所:

- `crates/alopex-core/src/storage/format/{header.rs, mod.rs, reader.rs, footer.rs}`
- `crates/alopex-core/src/lsm/{container.rs, lock.rs, mod.rs, sstable.rs}`
