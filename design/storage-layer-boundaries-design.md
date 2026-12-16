# ストレージ層の境界設計 (Storage Layer Boundaries)

> Status: **Draft r9 (設計提案)** / 2026-12-16
> 対象: alopex-core / alopex-sql / alopex-embedded / alopex-server / alopex-py（Alopex DB v0.9.0）
> 起点: [alopex#920](https://github.com/alopex-db/alopex/issues/920)（読み書き経路と用途別ストレージ配置の最適化）と[そのレビュー](https://github.com/alopex-db/alopex/issues/920#issuecomment-7719794003)
> 改訂: r1〜r6 の経緯は §0 と §11 にまとめた。r7 は r6 の再レビュー 20 件を受け、回復と版管理を自前の手順から fjall / lsm-tree と RocksDB の手順に置き換えた。独自に決めるのは、要件が手本と違う手順を求める 3 か所（単一ファイルの出し入れ、旧形式の取り込み、取り込みの確定点）だけで、状態モデルもその 3 か所と正本の切り替えだけを扱う（§3.3、§3.6、§11.3、§13.7）。r8 は r7 の再レビュー 18 件を受け、手本を写し損ねていた 4 か所（`CURRENT` の置き換え、版番号の再利用、新しい WAL と回復の版の順序、DB のロック）を手本どおりに直し、差分 D1〜D3 の穴を塞いだ。停止の模型は、同期していないディレクトリ操作の任意の一部が残るものに広げた（§0.3、§11.4）。r9 は r8 の再レビュー 20 件を受け、削除の権限（退役名の削除と `LOCK`）を根のロックと残す集合に入れ、WAL の末尾と番号の規則を回復が何度止まっても同じ判定になる形にし、旧形式の選択と応答前に確定した変更を状態モデルで検査するようにした（§0.4、§11.5）
> 関連: [alopex-db-design-spec.md §3.1 / §3.2](../concepts/alopex-db-design-spec.md),
> [file-format-comparison.md「Alopex 単一最終ファイル方針」](../tech/file-format-comparison.md),
> [単一 `.alopex` ファイルへの収束（v0.8.8）](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/docs/single-file-convergence.md),
> [v0.9.0 ロードマップ](../roadmap/alopex-milestones.md)

## 0. この文書の位置づけ

#920 は、読み書きのすべての経路と、用途別のストレージ配置（点検索、範囲走査、列検索、全文検索、ベクトル検索、大きなトランザクション、一括投入）を高速化する変更である。その実装に対するレビューでは、マージ不可の不具合が 5 件再現された。いずれも個別の実装ミスではなく、**どのレイヤーが何を保証するかが決まっていない**ために、複数の場所が同じ事実を別々に決めていたことが原因である。

本文書は永続化層から公開面までを 7 つのレイヤーに分け、各レイヤーが所有するもの、そのレイヤーだけが保証する不変条件、レイヤー間で受け渡すものを定める。目標は次の 3 点である。

1. すべての経路と用途で速く、かつ正しさを構造で保証する。レビューの不具合は「見つけて直す」のではなく、本書の規則によって起こり得ない状態にする（§11）。
2. 旧版（v0.8.17 以前の公開版）で保存されたデータを変換なしで読み書きでき、新しい配置へ使用中に安全に置き換えられる。確定した永続状態は単一の `.alopex` ファイルとし、運転中の WAL、一時ファイル、経路別キャッシュ、再配置した写しは許容する（[単一最終ファイル方針](../tech/file-format-comparison.md)）。
3. v0.9 のクラスタ基盤（Multi-Raft の Range 配置 [#440](https://github.com/alopex-db/alopex/issues/440)、分散 Changefeed [#441](https://github.com/alopex-db/alopex/issues/441)、ノード間の協調 [#187](https://github.com/alopex-db/alopex/issues/187)、分散の可視性と再試行 [#274](https://github.com/alopex-db/alopex/issues/274) / [#275](https://github.com/alopex-db/alopex/issues/275)）が、作り直しなしに載る土台とする。クラスタの実装そのものは本書の範囲外で、受け渡す境界だけを予約する（§6.4）。


### 0.1 r1〜r8 の経緯

| 版 | 受けたレビュー | 件数 | 主な変更 |
|---|---|---|---|
| r2 | r1 の設計レビュー | 17 | 論理変更と物理変更の確定点を分け、保持の契約と単一ファイルの正本を決めた |
| r3 | r2 の再レビュー | 12 | ファイルの状態分類、物理状態と論理履歴の分離、保持者ごとの解除の権限 |
| r4 | r3 の再レビュー | 11 | 変更ごとに確定する記録（原子単位）と、I/O 操作ごとの停止点の表 |
| r5 | r4 の再レビュー | 13 | 版の直列路、依存の前の耐久化、小さな状態モデル |
| r6 | r5 の再レビュー | 15 | 耐久化は書いて作る、由来の証拠、版の自己完結、結果の三分類 |
| r7 | r6 の再レビュー | 20 | 手本の手順を採り、差分だけを独自に決める |
| r8 | r7 の再レビュー | 18 | 手本の写し損ねを直し、差分の穴を塞ぐ（§0.3、§11.4） |
| r9 | r8 の再レビュー | 20 | 削除の権限を根のロックと残す集合に入れ、WAL の末尾と番号を停止の繰り返しで変わらない形にし、旧形式の選択と応答前の確定を検査する（本版。§0.4、§11.5） |

各版で閉じた指摘の対応表は、この PR のコミット履歴（`180b182`〜`84ba6be`）の §11 にある。r7 の本文は、r6 までの仕組みのうち残すものだけを書き直したものである（§11.3）。

### 0.2 r7 で方法を変えた理由

r1〜r6 では、回復と版管理の手順を自分で組み立て、レビューで見つかった穴を規則を足して塞いだ。指摘の件数は 13 → 15 → 20 と増えた。規則を足すたびに新しい記録（WAL の写しと封印、利用状態のスロット、`attach_id`、取り込みの入場券）が増え、その記録ごとに途中の状態ができたためである。r6 の 20 件は、レビュー担当の分類で設計 13 件・モデルと試験 7 件である。設計の 13 件はすべて、こうした自前の記録と手順（WAL の写し、利用状態のスロット、attach、運転中の収束と置き換え、export の追いかけ）の途中状態か、運転中に単一ファイルとサイドカーの 2 つを正本の候補として比べる規則から出ていた（§11.3）。

r7 では、自前の手順をやめ、実運用で使われている手順をそのまま採る。

1. **回復と版管理は手本の手順に従う。** 版の永続化は fjall / lsm-tree（版ごとの版ファイルと、`CURRENT` の原子的な書き換え）、WAL の回復と古いファイルの削除は RocksDB（回復の Flush、WAL の下限、開くときの全走査による削除）に従う。採る手順と不変条件は、固定したコミットの該当行とともに §3.6.1 の表に書く。
2. **正本は常に 1 つ。** 運転中の正本はディレクトリ形式の作業領域だけで、close の後は単一ファイルだけである。単一ファイルは close と export で丸ごと書く完成品で、運転中の回復の根にはしない。2 つの正本を比べたり引き継いだりする規則は持たない（§3.3）。
3. **独自に決めるのは差分だけ。** 手本と違う手順は、要件（旧形式の互換、確定した状態は単一ファイル、v0.9 の契約）が求める 3 か所だけで、それぞれに、なぜ必要か、手本のどの不変条件を保つかを書く（§3.6.2）。状態モデルはこの差分と正本の切り替えだけを扱う（§13.7）。

この結果、r6 にあった運転中の収束、利用状態のスロット、`attach_id`、取り込みの入場券、WAL の写しと封印と `wal_epoch`、作業領域の外での置き換えの rename は、すべてなくなった。`requires_lsn` は版に書かず、版の書き手が比べる値だけになった（§5.2）。

### 0.3 r8 で直したこと

r7 の再レビュー（18 件）は、方法そのものではなく、手本の写し方と差分の詰めを指摘した。

1. **手本を写し損ねていた 4 か所を、手本どおりに直した。** `CURRENT` は既存の名前を置き換える rename で書き換える（r7 は置き換えを禁じたので、2 回目の版を公開できなかった）。版番号は `CURRENT` の番号 + 1 とし、途中で止まって残った同じ番号の版ファイルは作り直して上書きする（r7 は残骸で回復が止まった）。回復では、新しい WAL セグメントを作って同期してから回復の版を書く（r7 は逆の順に書いていた）。DB のロックファイルは close で消さない（r7 は消したので、ロックが 2 つに割れた）。いずれも §3.6.1 の手本の行に合わせた。
2. **差分 D1〜D3 の穴を塞いだ。** 続きを行う open は元を移す前に準備中の作業領域を同期する。close の原子点で親ディレクトリの同期が失敗したら close は失敗する。export は宛先に別の DB の名前がないことを確かめ、close と export の順を決め、結果を 3 つに分けて検証の手段を持つ。導入済みの取り込みは元のファイルを要しない。旧形式の取り込みは、WAL だけにある更新も写す。
3. **停止の模型を広げた。** r7 は、同じディレクトリの同期していない操作は前から順に残るとしていた。r8 は、ディレクトリ操作の任意の一部が残るとする（§5.9.0）。この模型で、r7 の規則のうち 3 つ（続きの open、`CURRENT` の置き換え、版番号）が反例を持つことをモデルが再現する（§13.7）。

どの変更も、新しい記録や状態を足していない。足したのは、手本の手順と同じ順序の約束だけである。

### 0.4 r9 で直したこと

r8 の再レビュー（20 件）は、削除の権限、WAL の末尾の判定、応答前に確定した変更の検査に抜けがあることを指摘した。r9 は、規則を足すより、決める場所を 1 つに減らして直した。

1. **削除の権限を、それを必要とする持ち主の下に置いた。** 退役名の作成と削除は、すべて根のロックの中で行う（r8 は根のロックを外した後に退役名を消したので、前の close が次の世代の退役名を消せた）。`LOCK` は回復の削除で残す集合に入れる（手本 A12）。DB のロックの対象は、`X.alopex` があればそれ、なければ旧形式の `X.alopex.d/` とする。close は、すべての版の参照（読み手、イテレーター、export）が外れるまで待つ（§5.7）。
2. **WAL の末尾と番号の判定を 1 つにした。** 末尾は「記録のある最後のセグメント」とし、その後ろの記録のないセグメントは許す。新しい WAL はその次の番号に作り、前の回復が残した同じ番号の空のセグメントは作り直して上書きする（版ファイルの A1 と同じ扱い）。`wal_floor` のセグメントの欠落と番号の欠番は破損とする。回復が何度止まっても末尾の判定は変わらない（§5.5.1）。回復の Flush、新しい WAL、回復の版の順を手本に揃えた（A6）。
3. **旧形式は、選んだ集合だけを読む。** どの元がどこにあるかと、どの集合を読むかを分けた。選ばなかった方は中へ移すが読まない（§5.5.2）。
4. **export は名前の公開を 1 回の rename にした。** 置き換えない rename（Linux の `renameat2(RENAME_NOREPLACE)`、macOS の `renamex_np(RENAME_EXCL)`）がない環境では `Unsupported` を返す。宛先が DB の作業領域や旧形式のディレクトリの中なら拒否する。`verify_export` は `Done` か `Unknown` だけを返す（§5.7）。
5. **応答前に確定した変更をモデルで検査する。** 同期が成功した記録が回復後に見えること、1 つの記録の行がすべて見えるか 1 つも見えないこと、選ばなかった旧形式の行が見えないこと、export の宛先が固定した版と等しいことを、状態モデルの不変条件にした。同期の失敗は、すべての同期の呼び出しに注入する（§13.7）。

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
- 単一ファイル形式（`AlopexFileWriter` / `AlopexFileReader`、セクション、footer）。§5.7 で Metadata セクションに版の全量と識別子を持たせる。

## 2. 設計原則

| 原則 | 内容 |
|---|---|
| **確定点は 1 つ** | 論理的な内容（行、カタログ、索引、ジョブ状態、取り込んだファイル）の可視性は L2 の commit 記録だけが決める。L1 の版は論理内容を変えない物理変更（Flush、Compaction、回収）だけを確定する |
| **物理変更は内容を変えない** | 物理変更は、保持すべきどの時刻で読んでも結果を変えてはならない。変えうる操作は物理変更ではなく、論理的な変更として L2 を通す |
| **事実の持ち主は 1 つ** | ある事実を決める場所はレイヤーごとに 1 か所だけ。他のレイヤーは参照するだけで、推定や補正をしない |
| **保持は契約** | 古い版を回収してよい下限は、保持者の登録から L2 が一か所で計算する。回収する側は数値を受け取るだけで、理由を推定しない |
| **読み手は組で固定する** | 読み手は読み取り時刻・MemTable・版・スキーマを一つの操作でまとめて取得し、最後の利用者まで保持する |
| **失敗はデータ欠落にしない** | 読めないファイル、書けない記録、状態が不明な同期は、成功扱いで続行せずエラーにする。再試行できる失敗は競合として返す |
| **下位は上位に依存しない** | 依存は上位から下位への一方向。上位から下位へは要求と数値（下限、ヒント）だけを渡す |
| **消すのは持ち主の同意の後** | ファイル、WAL、旧版、差分は、「まだ要る」と表明する持ち主がすべて外れたときだけ消す。リカバリは再生の後にだけ消す（§3.4） |
| **許可は受け取った証拠で** | 次の処理を許可する層は、前提となる事実（耐久化、適用済みの位置、所有権、回収した境界）を、その事実を持つ層から証拠として受け取って照合する。現在の状態から推定しない（§3.4） |
| **確定は 1 つの記録で** | 1 つの変更が確定する記録は 1 つだけで、部分的に書かれた記録は捨てるか完了させる。前提は記録より前に耐久化し、残りの作業は記録の後に冪等に行う（§3.5、§5.9） |
| **手本に従う** | 回復と版管理は、実運用で使われている手本（fjall / lsm-tree、RocksDB）の手順をそのまま採る。手本と違う手順は要件が求める差分だけにし、差分ごとに理由と保つ不変条件を書く（§3.6） |
| **正本は常に 1 つ** | DB の正本は、運転中は作業領域、close の後は単一ファイルのどちらか 1 つだけで、名前で決まる。2 つの正本を比べて選ぶ規則は持たない（§3.3） |
| **最適化はレイヤーの内側** | 用途別の配置やキャッシュは、そのデータを所有するレイヤーの内側で行い、外向きの契約は変えない |

## 3. 中心となる決定

### 3.1 確定点を 1 つにする

ストレージに起きる変更を 2 種類に分け、それぞれの確定点を 1 つに決める。

| 種類 | 例 | 確定点 | 確定するもの |
|---|---|---|---|
| 論理変更 | DML、DDL、移行のバックフィル、索引の更新、ジョブ状態の更新、一括投入したファイル・列セグメント・overflow の公開 | L2 の commit 記録（WAL に同期した 1 レコード） | `commit_ts` と、その時刻で見えるようになる内容の全部 |
| 物理変更 | MemTable の Flush、Compaction、旧ファイル・旧物理 ID の回収 | L1 の版（版ファイルを指す `CURRENT` の書き換え。§5.1） | どのファイルがどのレベルに有効か。論理内容は変えない |

この分け方から次が導かれる。

- **論理変更に属するファイルは、commit 記録が確定するまで版に入らない。** 一括投入の整列済み SSTable、列セグメント、overflow は、一時名で書いて同期し、最終名へ公開して親ディレクトリを同期しておく（版にないので見えない）。L1 はその証拠 `IngestReady` を L2 に渡し、L2 は証拠なしに commit 記録を書かない。commit 記録は `FileIngest`（ファイル番号、種類、キー範囲）を含み、L1 への版の導入は commit 記録の同期後に commit パイプラインの中で行う（§5.3、§6.1）。commit 記録に参照されたファイルは、版に導入されるまで「確定済み・導入待ち」として保護され、commit 記録に参照されないものだけが孤立物になる（§5.5.1 のファイル状態分類）。
- **論理変更の差分は、commit 記録と同じ確定点で論理差分ログに残る。** Changefeed（#507 / #508）が再生する差分は WAL から後で作るのではなく、上位レイヤーが commit 要求に添え、L2 が commit 記録と同じ確定点で KV の論理差分ログに書く。WAL を退役しても差分の履歴は失われない（§6.5）。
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

DB のパスを `X.alopex` とする。どの時点でも、正本は次の 1 つだけである。

| DB の状態 | 正本 | 同じ場所にあってよいもの |
|---|---|---|
| close されている | 単一ファイル `X.alopex` | なし |
| 書き込み用に開いている（運転中） | 作業領域 `X.alopex.run/` | なし（DB のロックファイルは作業領域の中にある。§5.7）。`X.alopex` は作業領域の中へ移してあり、元の場所にはない |
| 開く途中 | 準備中の作業領域 `X.alopex.run.tmp/` が完成していればそれ、まだなら `X.alopex` | 正本でない方は、根の規則（下）でごみか、続きを行う対象と決まる |
| close の途中 | 作業領域を退役名へ移していればそれまでに耐久化した新しい `X.alopex`、まだなら作業領域 | 同上。退役名 `X.alopex.run.retire/` は常にごみ |

作業領域の中は、RocksDB と同じディレクトリ形式の DB である（版ファイルと `CURRENT`、WAL、SST。§5.1、§5.5）。開いたときの単一ファイルは、作業領域の中へ `base.alopex` として移し、その中のセクションを読み取り専用で参照する（書き換えない）。close は、作業領域の内容を新しい単一ファイルとして丸ごと書き、それを `X.alopex` へ公開してから作業領域を消す（§5.7）。

- **単一ファイルは運転中の回復の根にしない。** r6 は、運転中にもコンテナへ収束し、コンテナとサイドカーのどちらを基底にするかを通番と利用状態で選んだ。2 つの根を比べる規則は、その途中状態ごとに穴を生んだ（§11.3）。r7 の単一ファイルは close と export で書く完成品だけで、運転中には書き換えない。
- **作業領域の外では、置き換えはない。** close は、名前が空いている `X.alopex` へ rename するだけで、既存のファイルを置き換えない。r6 の、開いているファイルを置き換えられない環境の手順（ReplaceFile とその結果が不明な場合）は要らなくなった。作業領域の中で既存の名前を置き換えるのは、手本どおりの `CURRENT` の書き換えだけである（A1、§5.8）。

**根の規則。** open は、名前でだけ正本を決める。作業領域があれば、それが正本である。中身を見るのは、作業領域の隣に `X.alopex` もある場合（close の途中で止まった）だけで、それも識別子の一致を見て、ごみか無関係なファイルかを分けるだけである。

| `X.alopex.run/` | `X.alopex.run.tmp/` | `X.alopex` | 正本と扱い |
|---|---|---|---|
| ある | — | ない | 作業領域。§5.5.1 のリカバリで開く |
| ある | — | ある | 作業領域。`X.alopex` の `closed_run_id` が作業領域の `run_id` と等しければ、close が新しい単一ファイルを書いた後、作業領域を退役させる前に止まった。作業領域は close の前と同じ内容を持つので、それを正本とし、`X.alopex` はごみとして消す（書き込み用の open の回復の後。§5.7）。次の close が書き直す。等しくない、または読めなければ `AmbiguousRun` で open を失敗させ、どちらも消さない |
| ない | 完成している | ある・ない | 開く途中で、元を移し始めた後に止まった。準備中の作業領域を完成させる（まだ外にある元を中へ移し、正式な名前へ rename する。§5.7 Op4〜Op6） |
| ない | 完成していない | ある | 開く途中で、元を移す前に止まった。準備中の作業領域はごみで、`X.alopex` が正本 |
| ない | ない | ある | `X.alopex` |
| ない | ない | ない | DB はない |

- 「完成している」とは、準備中の作業領域に、読める版ファイルを指す `CURRENT` があることをいう。元を移すのは、`CURRENT` を耐久化した後だけである（§5.7 Op3）。したがって、完成していない作業領域の中に元があることはない。
- **続きを行うときは、元を移す前に準備中の作業領域を同期する（§5.7 Op4）。** 強制終了の後に見えている `CURRENT` は、まだ耐久化されていないことがある。`CURRENT` の rename と、元を中へ移す rename は別のディレクトリ操作で、電源断ではどちらか一方だけが残り得る（§5.9.0）。後の Op5 の同期では、この 2 つの順序は保証できない（r7 はこの同期で足りるとしていた。§11.4 の B4）。そこで、見つけた準備中の作業領域を、元を移す前に同期し、その同期が成功したときだけ続きを行う。
- 退役名 `X.alopex.run.retire/` は、どの行でもごみである。退役名を作るのは、新しい `X.alopex` の名前を耐久化した後だけで（§5.7 Cl5、Cl6）、その rename が close の原子点だからである。退役名を作るのも消すのも、根のロックを持つ間だけである（§5.7 Cl4〜Cl7）。ロックを外した後に前の close が退役名を消すと、その間に次の世代が作った同じ名前の退役名を消してしまう（r8 はこれを許した。§11.5 の B1）。ごみの退役名を消すときは、**先に親ディレクトリを同期して退役名への rename を耐久化してから**中身を消す。そうしないと、中身の削除だけが残り、親の rename が電源断で戻って、中身のない正式な名前の作業領域が正本として現れる（§11.3 の H2）。
- 準備中の作業領域が完成していて、移すはずの元が外にも中にもない場合は、`MissingBase` で open を失敗させ、何も消さない。外にある元の大きさとチェックサムが `v1` の記録と合わない場合は `AmbiguousRun` で失敗させ、何も移さない（§5.7）。
- 旧形式（v0.8）の `X.alopex.d/` がある場合は、§5.5.2 で扱う。v0.9 の形式の `X.alopex` と旧形式の `X.alopex.d/` が並んでいる場合は、どちらの DB かを決められないので `AmbiguousLegacy` で open を失敗させ、何も消さない。

**見える振る舞い。** 書き込み用に開いている間、`X.alopex` は元の場所になく、`X.alopex.run/` の中にある。close の後は `X.alopex` だけが残る。読み取り専用の open は、close された `X.alopex` を共有のロックの下でその場で読み、何も移さない。作業領域か準備中の作業領域があるときは何も読まず、作業領域の `LOCK` を共有で試し、書き手が持っていれば `Locked`、取れれば（書き手がいない）`RecoveryRequired` を返す（同期していない内容を読んで返さないため。§5.7）。書き込み用に開いている DB を別のプロセスが開こうとすると、DB のロックで `Locked` になる。複数のプロセスからの同時の読み書きは v0.9 の範囲外である（§17）。

### 3.4 削除と退役の契約

r2 の Blocker は、どれも「何かを消す・退役させる判断を、それを必要とする持ち主の同意なしに行った」ことから出ていた。r3 では、消せるものの種類ごとに「まだ要る」と表明できる持ち主を列挙し、**すべての表明が外れたときだけ削除できる**という 1 つの形に揃える。RocksDB の obsolete file の判定（どの `Version` からも参照されず、`pending_outputs` にない）と `min_log_number_to_keep`、Pebble の obsolete テーブルと WAL の回収を手本にする。

| 消すもの | 「まだ要る」と表明する持ち主（表明の形） | 表明を集める層 | 削除・退役を実行する層 |
|---|---|---|---|
| 版に載ったファイル | すべての生存中の `Version` の参照（読み手、Compaction の入力、close と export が固定した版）。TableCache の追い出しでは外れない | L1 の版の書き手（運転中は参照カウントだけで判定し、ディレクトリを列挙しない。§5.5.1） | L1 |
| 書き込み中・導入待ちのファイル | 書き込み中のトランザクションと Flush / Compaction（`pending_outputs`）、WAL 上の未導入の commit 記録（`FileIngest`） | 運転中は `pending_outputs`、リカバリでは L1 のファイル状態分類（§5.5.1）。WAL 上の参照は L2 が渡す | L1 |
| WAL セグメント | 耐久化された版の `wal_floor`（再生の下限。未導入の取り込みの commit 記録は `wal_floor` 以上にある）、export が固定した版の `wal_floor` | L1。番号がそれらの最小より小さいセグメントだけを消す（A8、§5.7） | L1 |
| MVCC の旧版・削除マーカー | 読み取りの pin、MVCC 版を保持する保持者（§3.2）、未 Flush の MemTable と導入待ちの取り込み（§5.4 条件 4） | L2 の `gc_safe_point`、L1 の版 | L1（Compaction） |
| 旧物理 ID のデータ | 旧世代を読む読み手と保持者（G2 の commit_ts と `gc_safe_point`） | L6 | L1（Reclaim） |
| 論理差分ログ | Changefeed の checkpoint（§3.2） | L2 の `changelog_floor`。回収した境界は `changelog_gc_floor` として同じ commit で永続化する | L2 |
| 作業領域 | 正本であること。close は新しい `X.alopex` を耐久化してから作業領域を退役名へ移し、その後に消す | L1（§3.3 の根の規則、§5.7 Cl5〜Cl7） | L1 |

規則:

- **表明は削除の前に永続化されているか、表明する持ち主が生きている間だけ揮発で持つ。** 再起動で失われる揮発の表明（読み取りの pin、`pending_outputs`）は、再起動後には持ち主もいないので、削除してよいことと一致する。永続の表明（保持者、WAL 上の commit 記録、版）は、再起動後に復元してから削除を始める。
- **削除は表明を集め終わってからだけ行う。** 回復では「版の読み込み → ファイルの確認 → WAL の検証と再生 → 回復の Flush と版の耐久化 → 削除 → 保持者の復元」の順を固定し、回復の版が耐久化される前には何も消さない（§5.5.1、A5）。
- **持ち主ごとに、表明を外せる条件と証拠が違う。** Changefeed は期限超過を gap として記録して外せるが、未解決の分散トランザクションは期限では外せない（§3.2 の表）。
- 削除・退役を実行する層は、表明の中身を解釈しない。受け取るのは「この番号・位置・時刻までは誰も必要としない」という境界の値だけである。

ある層の判断が別の層の事実に依存する箇所では、事実を持つ層が証拠を渡し、許可する層を 1 つに決める。

| 判断 | 証拠を渡す層（証拠） | 許可する層 | 実行する層 |
|---|---|---|---|
| 取り込みを含む commit を確定する | L1（`IngestReady`: 全ファイルの内容と名前の耐久化、大きさと CRC、削除マーカーを含まないこと） | L2 | L2 |
| 版にない取り込みファイルを導入する | L2（確定済みの commit 記録と commit_lsn） | L2 | L1 |
| Flush で `flushed_lsn` を進める | L2（`applied_lsn`: 全部の適用が終わった連続した最後の位置。停止状態でないこと） | L1（版の書き手） | L1 |
| 作業領域を消す | L1（Cl5 で新しい `X.alopex` の名前と内容が耐久化されたこと。§5.7） | L1（Cl6 で作業領域を退役名へ移す。§3.3） | L1 |
| 移行の段階・バッチを確定する | L3（世代キー）、クラスタでは `OwnerGrant`（lease の取得時に受け取った token と capability epoch） | L2（commit 条件で現在値と照合） | L6 |
| 外部時刻で読み取りを始める | クラスタ層（`RangeReadRequirement` の `min_applied_index` と `required_write_ts`） | L2 | L2 |
| Changefeed の保持を始める・再開する | L2（`changelog_gc_floor`） | L2 | L2 |
| 再送された要求を処理する | L2（要求記録） | L2（commit 条件） | L7 |
| 保持者を外す | 保持者の種別ごとの証拠（§3.2） | 種別ごとの所有者 | L2 |

### 3.5 原子単位

1 つの変更が「確定した」と言えるのは、次の表の **1 つの記録が耐久化されたとき**だけである。部分的に書かれた状態は、リカバリで必ず捨てられるか、根の規則（§3.3）で続きが行われる。各手順のすべての停止点でこれが成り立つことは、§5.9 の表で示す。

| 変更 | 確定する記録（原子単位） | 部分的に書かれた状態の扱い | 手本・差分 |
|---|---|---|---|
| 論理 commit（行、スキーマ世代、索引、カタログ、ジョブ状態と再開点、論理差分、要求記録、保持者、`FileIngest` の参照） | 作業領域の WAL の commit 記録 1 件（追記して同期） | 記録のある最後のセグメントの最後にある不完全な記録だけを捨てる。それ以外の破損と、セグメントの欠落・欠番は open を失敗させる。導入済みの取り込みより手前で WAL が終わっていれば `TailBelowIngest` で失敗させる（§5.5.1） | RocksDB の WAL、fjall の `TolerateCorruptTail`（本書の方が厳しい。A7） |
| 取り込みファイルの版への導入 | 上の commit 記録（導入はその完了作業） | commit 記録があり、その LSN が版の `max_ingest_lsn` より大きければ、リカバリが導入する。以下なら導入済みで、元のファイルは要らない（Compaction が置き換えていてよい）。commit 記録がなければファイルはごみ | 差分 D3 |
| 物理変更（Flush / Compaction / Reclaim）とリカバリの結果 | 新しい版ファイルを指す `CURRENT` の書き換え（一時名で書いて同期し、既存の `CURRENT` を rename で置き換えて、ディレクトリを同期） | `CURRENT` が指さない版ファイルと、どの版にもないファイルはごみ。`CURRENT` より大きい番号の版ファイルは、次の版の書き込みが作り直して上書きする | lsm-tree の `persist_version`、RocksDB の `SetCurrentFile` |
| 書き込み用の open（単一ファイルを作業領域へ移す） | 準備中の作業領域の正式な名前への rename と、親ディレクトリの同期 | 根の規則 | 差分 D1 |
| close（作業領域を単一ファイルにする） | 作業領域の退役名への rename と、親ディレクトリの同期（新しい `X.alopex` はその前に耐久化しておく） | 根の規則。この同期が失敗したら close は失敗（結果は不明）で、何も消さない | 差分 D1 |
| 旧形式の取り込み | 書き込み用の open と同じ（旧形式の元を作業領域へ移す） | 根の規則 | 差分 D2 |
| export | 宛先の最終名への rename と、宛先の親ディレクトリの同期 | 呼び出しの結果は `NotPublished`、`Unknown { export_id }`、`Done` の 3 つ。`Unknown` を確かめる `verify_export` は `Done` か `Unknown` だけを返す。宛先の一時名は、呼び出し元が消す。元の DB は変えない（§5.7） | RocksDB の Checkpoint |

**1 つの commit が複数の場所に跨がる場合。** 取り込みを含む commit は、ファイル（L1）、commit 記録（L2）、版（L1）に跨がる。原子単位は commit 記録 1 件だけで、残りの 2 つは次のように位置づける（差分 D3、§3.6.2）。

- ファイルは commit 記録より**前**に、内容と名前の両方を耐久化しておく（前提）。L1 はその証拠 `IngestReady` を L2 に渡し、L2 は証拠がない限り commit 記録を書かない（§5.3）。したがって「commit 記録はあるがファイルの名前がない」状態は起こらず、起きたら破損として open を失敗させる。
- 版への導入は commit 記録より**後**の完了作業で、`max_ingest_lsn` との比較で冪等にする。

スキーマ世代、索引、カタログ、論理差分、要求記録は同じ commit 記録の書き込み集合に入るので、行と別々に確定することはない。

### 3.6 手本と差分

回復と版管理は、自分で手順を組み立てず、実運用で使われている手順をそのまま採る。手本は、Rust の LSM である fjall / lsm-tree と、RocksDB である。手本と違う手順は、要件が求める 3 か所だけで、それを差分 D1〜D3 として書く。§5 の各手順は、どの行が手本のどの手順か、どの差分かを示す。レビューの指摘は、手本の不変条件で閉じるもの、差分の規則で閉じるもの、非目標のどれかに分類する（§11.3）。

#### 3.6.1 手本から採る手順と不変条件

| # | 採る手順と不変条件 | 手本（固定したコミットの該当行） | 本書の場所 |
|---|---|---|---|
| A1 | **版の永続化。** 版を変えるたびに、版の全量を版ファイル `v<id>` に書いて同期し、ディレクトリを同期する。`v<id>` は作り直して書く（同じ名前の残骸があれば上書きする）。次に `CURRENT`（版の番号とチェックサム）を一時名で書いて同期し、既存の `CURRENT` へ rename で置き換えて、ディレクトリを同期する。`CURRENT` が指す版だけが有効である | lsm-tree 3.1.10 [`src/version/persist.rs` L12–L54](https://github.com/fjall-rs/lsm-tree/blob/9812163ae144213b6bb576a147fda066e7ab4ab1/src/version/persist.rs#L12-L54)（`File::create` で作り直す。`CURRENT` の書き換えは L51）、[`src/file.rs` L111–L140](https://github.com/fjall-rs/lsm-tree/blob/9812163ae144213b6bb576a147fda066e7ab4ab1/src/file.rs#L111-L140)（`rewrite_atomic`: 一時ファイルを同期し、`persist` で既存の名前へ rename して、ディレクトリを同期）、残骸の上書きの試験 [`src/version/persist.rs` L62–L79](https://github.com/fjall-rs/lsm-tree/blob/9812163ae144213b6bb576a147fda066e7ab4ab1/src/version/persist.rs#L62-L79) | §5.1、§5.9.3 |
| A2 | **`CURRENT` の前に名前を耐久化する。** `CURRENT` が新しい版を指す前に、その版ファイルの名前を耐久化する（ディレクトリの同期） | RocksDB [`file/filename.cc` L460–L496](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/file/filename.cc#L460-L496)（`CURRENT` を書く前に DB のディレクトリを同期する。L475–L487）。lsm-tree も A1 の順で同じ | §5.9.3 Vp2 |
| A3 | **版の書き手は 1 つ。** 版を変える操作は 1 つずつ、直前の版に対して前提を検証してから反映する | Pebble [`version_set.go` L301–L308](https://github.com/cockroachdb/pebble/blob/e09f2be8290cca17cbc2edcf3ee6efc04935df06/version_set.go#L301-L308)、[L379–L392](https://github.com/cockroachdb/pebble/blob/e09f2be8290cca17cbc2edcf3ee6efc04935df06/version_set.go#L379-L392) | §5.2 |
| A4 | **版が参照するファイルがなければ失敗する。** 回復は `CURRENT` の版が参照するファイルがすべてあることを確かめ、1 つでも欠ければ open を失敗させる | lsm-tree [`src/tree/mod.rs` L1137](https://github.com/fjall-rs/lsm-tree/blob/9812163ae144213b6bb576a147fda066e7ab4ab1/src/tree/mod.rs#L1137) | §5.5.1 Rc2 |
| A5 | **最新の版を回復してから消す。** 参照されない版ファイルとファイルは、最新の版を回復した後にだけ消す。開くときはディレクトリを全走査して消す | lsm-tree [`src/tree/mod.rs` L1156–L1168](https://github.com/fjall-rs/lsm-tree/blob/9812163ae144213b6bb576a147fda066e7ab4ab1/src/tree/mod.rs#L1156-L1168)、RocksDB [`db/db_impl/db_impl_open.cc` L3030–L3032](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl_open.cc#L3030-L3032) | §5.5.1 Rc7 |
| A6 | **WAL の回復。** 版の `wal_floor` 以上の番号の WAL を番号順に再生し、MemTable を Flush する。次に新しい WAL を作って同期し、**その後で**回復の版（`wal_floor` はその新しい WAL の番号）を耐久化する。順序はこのとおり手本に揃える。新しい WAL の番号の付け方は手本と違う（RocksDB はすべてのファイルで番号を共有し、再生した最大 + 1 より後の番号を使う。本書は WAL だけの番号で、記録のある最後のセグメント + 1 とし、欠番を破損として検出する。§5.5.1） | RocksDB [`db/db_impl/db_impl_open.cc` L1942–L1943](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl_open.cc#L1942-L1943)（回復の Flush）、[L1950–L1961](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl_open.cc#L1950-L1961)（`wal_number` を再生した最大 + 1 にし、それ以下を次回は無視する）、[L1995–L2005](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl_open.cc#L1995-L2005)、[L1968–L1972](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl_open.cc#L1968-L1972)（最大 + 1 の番号を使用済みにする）、[L2776–L2796](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl_open.cc#L2776-L2796)（新しい WAL を作る）、[L2854–L2856](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl_open.cc#L2854-L2856)（その後で回復の版を反映する） | §5.5.1 Rc3〜Rc6 |
| A7 | **WAL の末尾の破損。** 末尾の不完全な記録を捨て、それ以外の破損・欠落は失敗にする。RocksDB の `kTolerateCorruptedTailRecords` は、どのセグメントの末尾でも不完全な記録を許す。本書はそれより厳しく、記録のある最後のセグメントの最後の記録だけを許す（その後ろの、記録のないセグメントは許す） | fjall [`src/journal/error.rs` L5–L25](https://github.com/fjall-rs/fjall/blob/cfcdce3ef8425c1877e45e9b3ab88ed667132d92/src/journal/error.rs#L5-L25)（`TolerateCorruptTail`）、RocksDB [`include/rocksdb/options.h` L425–L456](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/include/rocksdb/options.h#L425-L456) | §5.5.1 Rc3 |
| A8 | **WAL の退役。** WAL は、その内容をすべて含む版が耐久化された後にだけ消す | fjall [`src/journal/manager.rs` L115–L160](https://github.com/fjall-rs/fjall/blob/cfcdce3ef8425c1877e45e9b3ab88ed667132d92/src/journal/manager.rs#L115-L160) | §5.9.4 Fl5 |
| A9 | **同期の失敗は致命。** WAL の同期が失敗したら、それ以降の書き込みを拒否し、再オープンでだけ再開する | fjall [`src/db.rs` L349–L361](https://github.com/fjall-rs/fjall/blob/cfcdce3ef8425c1877e45e9b3ab88ed667132d92/src/db.rs#L349-L361) | §6.1、§5.8 |
| A10 | **取り込みのファイル。** ファイルの内容と名前を耐久化してから、それを参照する記録を確定する | RocksDB [`db/external_sst_file_ingestion_job.cc` L487–L496](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/external_sst_file_ingestion_job.cc#L487-L496)（ディレクトリの同期）、[`db/db_impl/db_impl.cc` L9328–L9336](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl.cc#L9328-L9336)（その後に版へ反映） | §5.3 |
| A11 | **export。** ファイルの削除を止めて版を固定し、その版のファイルと、版より後の WAL を写す | RocksDB [`utilities/checkpoint/checkpoint_impl.cc` L478–L510](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/utilities/checkpoint/checkpoint_impl.cc#L478-L510)、[L690–L700](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/utilities/checkpoint/checkpoint_impl.cc#L690-L700) | §5.7 export |
| A12 | **DB のロック。** open でロックファイルを作ってロックし、close ではロックを外すだけで、ロックファイルは消さない（古いファイルの削除でも残す）。ロックファイルを消すのは DB を消すときだけ | RocksDB [`db/db_impl/db_impl_open.cc` L464](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl_open.cc#L464)（`LockFile`）、[`db/db_impl/db_impl.cc` L1477–L1480](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl.cc#L1477-L1480)（close は `UnlockFile` だけ）、[`db/db_impl/db_impl_files.cc` L826–L830](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl_files.cc#L826-L830)（削除の対象にしない）、[`db/db_impl/db_impl.cc` L8105–L8106](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl.cc#L8105-L8106)（`DestroyDB` だけが消す） | §5.7、§5.5.1 Rc7 |
| A13 | **取り込みの間は書き込みを止める。** 取り込みを版へ反映する間、通常の書き込みの列に入って書き込みを止め、反映が終わってから再開する | RocksDB [`db/db_impl/db_impl.cc` L9138–L9144](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl.cc#L9138-L9144)（`EnterUnbatched`）、[L9328–L9336](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl.cc#L9328-L9336)（その中で `LogAndApply`） | §5.3 |

手本より厳しくした点が 4 つある。どれも手本の手順の順序は変えない。

- `CURRENT` のチェックサムが版ファイルと合わなければ open を失敗させる。
- WAL の不完全な記録は、記録のある最後のセグメントの最後の記録だけで許す（A7）。`wal_floor` のセグメントがない、番号に欠番がある、導入済みの取り込みの LSN より手前で WAL が終わっている（`TailBelowIngest`）のどれかなら失敗させる（§5.5.1）。
- 同期の失敗は、WAL だけでなく版ファイル・`CURRENT`・単一ファイルの書き出しでも致命にする（A9 を全部に広げる）。運転中に自動で再開する仕組みは持たない（§17）。
- lsm-tree は Windows でディレクトリを同期しない（[`src/file.rs` L142–L153](https://github.com/fjall-rs/lsm-tree/blob/9812163ae144213b6bb576a147fda066e7ab4ab1/src/file.rs#L142-L153)）。本書は、ディレクトリの同期で名前が耐久化されることを前提とし、その前提を §13.1 の試験で環境ごとに確かめる。前提が成り立たない環境は対応しない。

**前提。** 次の 3 つを置く。1 と 2 は手本も置いている前提である。環境ごとに §13.1 で試験する。

1. ディレクトリの同期が成功したら、その時点のディレクトリの項目は耐久化される。
2. 同じファイルシステムの中の rename は、停止の後に古い名前か新しい名前のどちらか一方になる（ディレクトリをまたぐ場合も、ファイルとディレクトリのどちらでも。既存の名前を置き換える rename では、古い中身か新しい中身のどちらか一方）。
3. ディレクトリの同期が失敗した後も、そのディレクトリの操作は未確定のまま残り、後で同じディレクトリの同期が成功すれば、その時点の項目として耐久化される（1 を失敗の後にも置く）。本書は、ディレクトリの同期が失敗したら手順を止め（A9）、続きは再オープン後の回復で同じディレクトリを同期し直す（§3.3 の Op4、§5.5.1 の Rc6、Rc7）ので、この前提に依る。ファイルの同期については、失敗の後の再試行に依らない（A9。失敗したページが後の同期で書かれる保証はない）。

逆に、同期していないディレクトリ操作どうしの順序は前提にしない。同じディレクトリの中の操作でも、電源断の後には任意の一部だけが残り得るとする（§5.9.0）。

#### 3.6.2 差分

| # | 差分 | なぜ必要か（要件） | 保つ手本の不変条件 | 本書の場所 |
|---|---|---|---|---|
| D1 | **単一ファイルの出し入れ。** 書き込み用の open は、単一ファイルを作業領域の中へ移す。close は作業領域の内容を新しい単一ファイルに書き、名前の空いた元の場所へ rename してから作業領域を消す。根の名前を調べて動かす間は、親ディレクトリのロック（根のロック）を持つ | 確定した状態は単一の `.alopex` ファイルとする（[単一最終ファイル方針](../tech/file-format-comparison.md)）。手本は DB をディレクトリとしてしか持たない。根の状態（単一ファイル、作業領域、準備中、退役名）をまたいで変わらない名前は親ディレクトリだけなので、根を動かす間のロックはそこに置く | 正本は 1 つ（`CURRENT` が 1 つの版を指すのと同じ形）。作業領域の中は A1〜A13 のまま（DB のロックファイルも A12 のとおり作業領域の中に置き、消さない）。消すのは、それを要らなくする記録（新しい `X.alopex`）が耐久化された後だけ（A5、A8 と同じ順） | §3.3、§5.7、§5.9.6、§5.9.8 |
| D2 | **旧形式の取り込み。** v0.8 の単一ファイルとサイドカーを、変えずに作業領域の中へ移し、その上の版を最初の版として作る | 旧版（v0.8.17 以前）で保存したデータを変換なしで開く | D1 と同じ。旧形式のファイルは、新しい `X.alopex` が耐久化されるまで変えも消しもしない | §5.5.2、§5.9.7 |
| D3 | **取り込みの確定点を WAL の commit 記録に置く。** RocksDB は版の反映（`LogAndApply`）を取り込みの確定点にするが、本書は WAL の commit 記録を確定点にし、版への導入をその後の完了作業にする。commit の応答は導入の後に返す | 取り込みを、行・索引・カタログ・論理差分と同じ 1 つのトランザクションで確定する（確定点は 1 つ。§3.1） | A10（ファイルの内容と名前を、参照する記録より前に耐久化する）。A13（導入が終わるまで、ほかの commit を止める）。導入は commit の順に、`max_ingest_lsn` で冪等に行う。導入済みかどうかは `max_ingest_lsn` だけで決め、導入済みなら元のファイルを要しない | §5.3、§5.9.2 |

D1 と D2 は、作業領域の外の名前（`X.alopex`、`X.alopex.run/`、`X.alopex.run.tmp/`、`X.alopex.run.retire/`、旧形式の `X.alopex.d/`）と根のロックだけを扱い、作業領域の中の手順には触れない。D3 は作業領域の中の手順だが、A10 の順序を保ち、回復は A6 の再生の中で行う。状態モデルは、D1〜D3 と根の規則だけを扱う（§13.7）。

## 4. レイヤーと責務

```text
L7 公開面            SQL / Rust API / alopex-py / HTTP / CLI
L6 ジョブ            行配置の移行ジョブ / 保守ワーカー（どちらも背景で実行し、状態を永続化）
L5 派生インデックス   二次インデックス / FTS / HNSW とその共有キャッシュ
L4 行コーデック       (表, スキーマ世代, 主キー) ↔ 行ハンドル ↔ 物理キー / アクセス計画
L3 スキーマ世代       表ごとの世代 / 物理 ID の割り当て / SchemaSnapshot / 依存の登録
L2 MVCC              commit パイプライン（唯一の論理確定点）/ ReadView / 保持の契約 / 外部時刻
L1 ファイル集合と版    版記録（物理変更の確定点）/ 取り込みの導入 / 回収 / リカバリ / ファイル操作と耐久化
```

| レイヤー | 所有する責務 | そのレイヤーだけが保証する不変条件 | 上位へ渡すもの | 主なモジュール（現行） |
|---|---|---|---|---|
| L1 | ファイルの作成・公開・耐久化・削除、版記録、リカバリ、開いているファイル | 有効集合は版記録だけが決める。物理変更は論理内容を変えない。版にあるファイルが読めなければ open は失敗する | 不変の `Version`、`SuperVersion` | `alopex-core/src/lsm/`、`compaction/`、`storage/` |
| L2 | `commit_ts` と `commit_lsn` の採番、可視性の公開、競合検出、保持の下限、論理差分ログ、要求記録 | 論理変更は commit 記録の同期で確定し、適用の後に `visible_ts` を進めて一度に見える。保持者の表明が外れていない版と差分は回収されない | `ReadView`、`gc_safe_point`、論理差分ログ | `alopex-core/src/lsm/snapshot.rs`、`txn/`、`kv/` |
| L3 | 表・インデックス・行配置の定義と、表ごとの世代、物理 ID | 定義は読み取り点で解決する。古い世代で書いた変更は commit できない | `SchemaSnapshot` | `alopex-sql/src/catalog/`、`alopex-embedded/src/catalog*.rs` |
| L4 | 行ハンドルと物理キー・外部 ID の対応、主キー条件のアクセス計画 | 同じ行は、同じ世代ならどの公開面から書いても同じ物理キーになる | `RowCodec`、`KeyAccessPlan` | `CanonicalRowKey`、`alopex-sql/src/storage/key.rs` |
| L5 | 派生インデックスと共有キャッシュ | 共有キャッシュには確定済みの内容だけを置き、利用者の読み取り点に合わないものは返さない | 行ハンドルでの検索結果 | `alopex-sql` の索引、`alopex-embedded/src/hnsw_cache.rs`、FTS |
| L6 | 長い変換と保守の状態、再開点、実行時期 | 移行は世代の commit で段階ごとに確定する。保守の要求は失敗・再起動後も再発見できる | ジョブ状態 | `migrate_row_keys` と同期 `compact_all` を置き換え |
| L7 | 利用者に見せる結果の形 | ID 変換は L4 だけを通す。計測は公開 API だけを使う | API の結果 | `alopex-embedded`、`alopex-server`、alopex-py、alopex-cli |

## 5. L1 ファイル集合と版

### 5.1 版ファイルと `CURRENT`

有効なファイルは**版だけ**で決める。版の持ち方は lsm-tree の `persist_version` をそのまま採る（A1、A2）。版を変えるたびに版の全量を新しい版ファイルに書き、`CURRENT` をその版へ向け直す。追記型の manifest は持たない。読み手は不変の `Version` を参照カウント付きで保持する。

```rust
/// 版に載るファイルの種類。列セグメントと overflow も SSTable と同じ規則で管理する
pub enum FileKind { SSTable, ColumnSegment, Overflow, VectorSegment }

/// ファイルの置き場所。作業領域の中のファイルか、作業領域へ移した元のセクション・ファイルか
pub enum Location {
    File { number: u64 },                    // 作業領域の中の最終名のファイル
    Base { offset: u64, len: u64 },          // base.alopex（開いたときに移した単一ファイル）のセクション
    Legacy { path: LegacyPath },             // legacy.d/（移した旧形式のサイドカー）のファイル（§5.5.2）
}

pub struct FileMeta {
    pub location: Location,
    pub kind: FileKind,
    pub level: u32,           // SSTable 以外は 0
    pub key_range: KeyRange,
    pub size: u64,
    pub crc: u32,             // フッター・メタデータ・索引ブロックの CRC。データブロックは読むときにブロックごとの CRC で検査する（§13.3）
    pub smallest_ts: u64,     // 含まれる版の最小・最大の commit_ts
    pub largest_ts: u64,
    pub global_ts: Option<u64>, // 取り込みファイル: 全版をこの commit_ts とみなす（§5.3）
}

/// 版の変更の内容。版の書き手（A3）が直前の版に適用して新しい版を作る。
/// 永続化するのは適用後の版の全量で、この型は永続化しない
pub struct VersionEdit {
    pub kind: EditKind,                 // Flush / Compaction / Ingest / Reclaim / Recovery
    pub base_version: u64,              // 計画を立てたときの版の番号（§5.2）
    pub added: Vec<FileMeta>,
    pub removed: Vec<Location>,
    pub flushed_lsn: Option<u64>,       // Flush と Recovery が進める
    pub wal_floor: Option<u64>,         // Flush と Recovery が進める（WAL のセグメント番号）
    pub max_ingest_lsn: Option<u64>,    // Ingest が進める（§5.3）
    pub dropped_physical_ids: Vec<u32>, // 回収した旧物理 ID（§10.1）
    pub requires_lsn: u64,              // 根拠にした commit の位置。版の flushed_lsn 以下でなければ確定しない（§5.2）
}

/// 版ファイル v<id> に書く全量。版を単独で復元するのに必要なものはすべてここにある
pub struct Version {
    pub id: u64,                        // CURRENT が指す版の番号 + 1。CURRENT が指す
    pub db_uuid: Uuid,                  // DB の識別子。export は新しい値を付ける
    pub run_id: Uuid,                   // この作業領域を作った open の識別子（128 ビットの乱数。§5.7）
    pub originals: Originals,           // 作業領域へ移した元の識別（大きさとチェックサム。§3.3 の続きの照合に使う）
    pub flushed_lsn: u64,               // この版のファイルに入っている最後の commit_lsn
    pub wal_floor: u64,                 // 回復で再生する最初の WAL セグメントの番号（A6）
    pub max_ingest_lsn: u64,            // 導入済みの最後の取り込みの commit_lsn（§5.3）
    pub levels: Vec<Vec<Arc<FileMeta>>>,
    pub segments: Vec<Arc<FileMeta>>,   // 列セグメント・overflow・ベクトル領域
    pub dropped_physical_ids: Vec<u32>, // 回収済みの旧物理 ID（再利用しない。§10.1）
    pub next_file_number: u64,
}
```

| 項目 | 規則（手本） |
|---|---|
| 版ファイル | 版を変えるたびに、`Version` の全量を `v<id>` に書いて同期し、親ディレクトリを同期する（Vp1）。`<id>` は `CURRENT` が指す版の番号 + 1 で、同じ名前のファイルがあれば作り直して上書きする（途中で止まった版の残骸で、どの `CURRENT` からも指されていない。A1）。一度 `CURRENT` から指された版ファイルは書き換えない |
| `CURRENT` | 版の番号と、版ファイルのチェックサムだけを持つ。版ファイルの名前が耐久化された後に、一時名で書いて同期し（Vp2）、既存の `CURRENT` へ rename で置き換え（Vp3）、親ディレクトリを同期する（Vp4。A1、A2）。**これが物理変更の確定点である**。作業領域の中で既存の名前を置き換えるのはこの rename だけである |
| 読むとき | `CURRENT` を読み、指す版ファイルのチェックサムを確かめる。合わなければ open を失敗させる（§3.6.1 の手本より厳しくした点） |
| 同期の失敗 | 版ファイル・`CURRENT` の書き込みや同期が失敗したら、版の書き手を停止状態にし、それ以降の物理変更を受け付けない。読み取りは続けられる。再試行で成功扱いにせず、再開は再オープンだけ（A9 を広げたもの） |
| 古い版ファイル | `CURRENT` が新しい版を指した後、古い版ファイルを消してよい。消すのが止まっても、`CURRENT` が指さない版ファイルは回復で消す（A5） |
| ファイル番号 | 版の番号とは別の番号である。版に `next_file_number` を持たせ、回復では版の値と、ディレクトリにある最大の番号 + 1 の大きい方から再開する（RocksDB の `MarkFileNumberUsed`）。電源断で予約しただけの番号が再び使われることはあるが、その番号はどの確定した記録にも載っていないので害はない。確定した記録に載った番号は再利用しない |

版を変えるたびに全量を書くので、1 回の物理変更の書き込みは版の大きさに比例する。版はファイルの一覧で、データを含まないので小さい（lsm-tree と同じ判断）。物理変更 1 回の同期は、版ファイル、その親ディレクトリ、`CURRENT` の一時名、rename 後の親ディレクトリの 4 回である。Flush、Compaction、Reclaim の版の書き換えは背景の作業で、通常の commit の経路には入らない。取り込みを含む commit だけは、版の書き換えが終わるまで commit パイプラインを占める（§5.3 の費用）。

現行の `compaction.obsolete`、embedded fence、ディレクトリ列挙による推定は、この版に吸収して廃止する（旧形式からの取り込みは §5.5.2）。

### 5.2 物理変更の確定手順

Flush、Compaction、Reclaim はすべて次の手順で確定する。

1. 計画を、その時点の版（`base_version`）に対して立てる。出力に使うファイル番号を `pending_outputs` に登録する（§3.4。登録の間は回収されない）。
2. 出力を一時名で書いて同期し、`LsmFs::publish` で最終名へ公開する（§5.8。親ディレクトリの同期を含む）。版にないので読み手からは見えない。
3. 版の書き手（A3）が、自分より前に反映されたすべての変更の結果に対して次を検証してから、新しい版を §5.1 の手順で永続化する（版ファイル、`CURRENT`）。**`CURRENT` の rename と親ディレクトリの同期が、物理変更の唯一の確定点である。**
   - 入力のファイルがすべて現在の版に残っている（並行した Compaction に取られていない）。
   - 削除マーカーや旧版を**実際に除去した** Compaction では、次の 3 つを**すべて**満たすファイル f が版にあれば、確定を拒否する（§5.4）。(1) f は計画の後に版へ加わった（f を加えた版の番号が `base_version` より大きい）。(2) f のキー範囲が、**入力ファイルのキー範囲の和**と重なる。(3) f の `smallest_ts` が、除去した版の最大の時刻以下である。出力の範囲ではなく入力の範囲で調べるので、出力が空でも、除去したキーが出力の範囲の外でも検査から漏れない。
   - 変更の `requires_lsn` が現在の版の `flushed_lsn` 以下である。満たさなければ版を書かず、Flush を求めてから並び直す。Reclaim の `requires_lsn` は、旧物理 ID を使わなくなった世代の切り替えと `gc_safe_point` の前進を記録した commit の位置、削除マーカーや旧版を除去する Compaction の `requires_lsn` は、使った `gc_safe_point` を記録した commit の位置である。これで、根拠の commit より前の書き込みが WAL から再生されて、回収した範囲に戻ることはない。
   - 何も除去しなかった Compaction（削除マーカーも旧版も残した）は、この検査を行わない。除去していないので、復活させる値がない（§13.6 W3）。
   - Flush では、それより古い immutable MemTable がすべて導入済みである（§5.4 条件 4）。新しい版の `flushed_lsn` は L2 から受け取った `applied_lsn` 以下で、`wal_floor` は MemTable を切り替えたときに作った WAL セグメントの番号である（§5.7 の WAL の所有）。L2 が停止状態なら確定しない。
   - 検証に失敗したら版を書かず、出力を `pending_outputs` から外して回収対象にし、計画を立て直す。
4. `CURRENT` の確定後に `pending_outputs` から外す。入力を参照する `Version` がなくなったら、入力ファイルを削除する。Flush では、新しい版の `wal_floor` より小さい番号の WAL セグメントを削除する（A8）。

Flush は MemTable の内容をそのまま SSTable にする物理変更である。MemTable にある版はすべて commit 記録で確定済みなので、Flush は可視性を変えない。Flush の版は `flushed_lsn` をその MemTable の最後の commit_lsn に、`wal_floor` を次の WAL セグメントの番号に進め、WAL の再生の下限が上がる（§3.4）。

`requires_lsn` は比べるためだけの値で、版には書かない。比べた結果は、確定した版の `flushed_lsn` が表している。

### 5.3 取り込み（論理変更に属するファイル）

一括投入（CSV / Parquet の整列済み SSTable）、列セグメント、大きなトランザクションの overflow は、論理変更の一部として L2 が確定する。原子単位は commit 記録で（§3.5）、ファイルの耐久化はその前提、版への導入はその完了作業である。

1. **番号の予約。** L1 が取り込むファイルの番号を採番し、書き込み中のトランザクションの `pending_outputs` に登録する（§3.4）。
2. **内容と名前の耐久化。** 各ファイルを一時名で書いて同期し、`LsmFs::publish` で最終名へ公開する（rename と親ディレクトリの同期。§5.8）。版にないので読み手からは見えない。ファイル内の版の時刻は仮の値で、実際の時刻は確定時に `global_ts` として決まる（RocksDB の取り込みファイルの global seqno と同じ扱い）。
3. **入口の検証と証拠。** L1 は全ファイルについて、公開が成功したこと、大きさと CRC、**削除マーカーと範囲削除を含まないこと**を確かめ、`IngestReady { files: [(number, kind, key_range, size, crc)] }` を L2 に渡す。1 つでも欠ければ証拠を出さず、トランザクションは失敗する。削除は取り込みではなく通常の書き込みで行う（§5.4 条件 4 の前提）。
4. **確定。** L2 は commit パイプラインの中で `IngestReady` を確かめ、取り込むキー範囲の全体を**範囲の読み取り**として読み取り集合に入れて競合を検証する（§6.1。読んだ時点に存在しなかったキーへの並行 INSERT も競合になる）。`commit_ts` と `commit_lsn` を採番し、`FileIngest`（`IngestReady` の内容）を含む commit 記録を WAL に書いて同期する。**ここで確定する。**
5. **導入（完了作業）。** 同じパイプラインの中で、L1 の版の書き手（A3）が `commit_lsn` の順に、全ファイルを **1 つの**新しい版（`global_ts = commit_ts`、`max_ingest_lsn = commit_lsn`）に載せて §5.1 の手順で永続化し、`pending_outputs` から外す。公開時刻を進めるのは導入の後なので（§6.1）、導入前に始まった読み手からは見えない。

- 止まった後の扱いは、リカバリが読んだ WAL に、検証済みの連続した完全な commit 記録があるかどうかだけで決める。手順 4 の追記と同期のどこで止まったかでは決めない（強制終了の後は、同期していない記録が読める場合も読めない場合もある）。
  - **完全な記録があり、`commit_lsn > max_ingest_lsn`（未導入）。** 手順 2 によりファイルの内容と名前は耐久化されている。回復は WAL の再生の中で導入する（§5.5.1 Rc4）。ファイルがない、または大きさ・CRC が合わない場合は破損（`IngestMissing`）として open を失敗させる。
  - **完全な記録があり、`commit_lsn <= max_ingest_lsn`（導入済み）。** ファイルは版にあるか、Compaction が別のファイルに置き換えている。元のファイルを探さず、記録の通常の書き込みだけを再生する。close と export が WAL を読むときも同じ規則で扱う。
  - **完全な記録がない**（追記の前に止まった、または末尾の不完全な記録として切り詰めた）。どの記録もファイルを参照しないので、ファイルは公開済みでも未公開でも Garbage として回収される。複数のファイルの一部だけが公開済みの状態も同じである。この commit は応答していない（応答は導入の後。§6.1）。
  - **判定できない**（末尾以外の記録やセグメントのヘッダーが壊れている、連続性が切れている）。何も消さずに open を失敗させる（A7）。
- 導入済みのファイルを Compaction が別のファイルに置き換えた後に再生が起きても、導入するかどうかは `max_ingest_lsn` との比較で決まり、そのファイルが今あるかどうかには依存しない（r7 は導入済みでも元のファイルを求めていた。§11.4 の H7）。

**費用。** 通常の commit は変わらない。`FileIngest` を含む commit だけは、手順 4 の WAL の同期から手順 5 の版の永続化（版ファイル、`CURRENT`、ディレクトリの同期）が終わるまで commit パイプラインを占め、その間ほかの commit は待つ。RocksDB の取り込みも、版への反映の間は書き込みを止める（A13）。取り込みのファイル数と版の大きさに対する時間、同時に走る小さな書き込みの p99 は §13.4 で測り、測るまでは目標値を決めない。

RocksDB の `IngestExternalFile` は、ファイルを公開して取り込み先ディレクトリを同期した後に MANIFEST へ書き、その成功後に seqno を公開する。本設計は確定点を WAL の commit 記録に置く点が RocksDB と異なるが、「ファイルの内容と名前を耐久化してから、それを参照する記録を確定する」順序は同じである。回復できることは §5.9.2 の表と §13.6 W1 で示す（§14 決定 1）。

索引への登録（L5）、カタログの更新（L3）、論理差分（§6.5）も同じトランザクションに含める。表だけが見えて索引がない、という途中状態は存在しない。

### 5.4 削除マーカーと旧版の除去条件

Compaction は、キー `k` の版のうち、`gc_safe_point`（§3.2）以下で最新のものより古い版を捨ててよい。削除マーカー（時刻 `t`）自体を捨ててよいのは、`k` について `t` より古い版を持ち得る**すべての源**に版がないと示せるときだけとする。

| 源 | 条件 |
|---|---|
| 1. 読み手と保持者 | `t <= gc_safe_point`。`t` より前の時刻で読む読み手・保持者がいない |
| 2. 版にあるファイル | 計画の基準の物理状態で、**入力以外のすべてのファイル**（レベルを問わない）のキー範囲が `k` を含まない。現行の [`compact.rs:327-347`](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/crates/alopex-core/src/lsm/compact.rs#L327-L347) と同じ条件で、「出力レベルより下だけ」には緩めない |
| 3. 計画後に版へ加わるファイル | 確定時に §5.2 手順 3 の検査（入力のキー範囲の和で調べる）が通る |
| 4. 未 Flush の MemTable と導入待ちの取り込み | 次の不変条件で、`t` より古い版はすでに版にあるファイルにある |

条件 4 の論証:

- commit パイプラインは直列で、`commit_ts` と `commit_lsn` は同じ区間で採番されるので、どちらも同じ順に増える。MemTable への適用も commit 順で、MemTable の切り替えは commit の間でしか起きない。したがって、古い MemTable ほど小さい時刻の版だけを持つ。
- immutable MemTable の Flush は作られた順にだけ版へ導入する（FIFO。§5.2 手順 3 で検証）。削除マーカー `t` がファイルにあるなら、それを含んでいた MemTable と、それより古いすべての MemTable はすでに導入済みである。`t` より新しい MemTable には `t` より大きい時刻の版しかない。
- 取り込みファイルは commit 時に `global_ts` を受け取り、その commit は導入まで次の commit を通さない。取り込みファイルは削除マーカーと範囲削除を含まない（§5.3 手順 3 で拒否する）ので、古い版を残したまま削除マーカーだけが先にファイルへ入る経路は Flush だけで、それは FIFO で順序づけられる。WAL の再生は回復の中で、保守ワーカーの開始より前に終わる（§5.5.1）。旧形式の取り込みの版は最初の版である（§5.5.2）。
- 移行のバックフィルや再送された要求も通常の commit なので、新しい時刻を受け取る。過去の時刻で版を書く経路はない。

既存の方式設計 [alopex-db-design-spec.md §3.1.2](../concepts/alopex-db-design-spec.md) にある「最下層では削除マーカーを即時除去する」は、この 4 条件を満たすときだけに改める（§16）。

### 5.5 回復

#### 5.5.1 作業領域の回復

作業領域の回復は RocksDB の手順をそのまま採る（`avoid_flush_during_recovery = false` の場合。A4〜A7）。根の規則（§3.3）で作業領域が正本と決まった後に、書き込み用の open だけが行う。読み取り専用の open は作業領域を読まない（§5.7）。

| 段 | 内容 | 変えるもの | 手本 |
|---|---|---|---|
| Rc1 版を読む | `CURRENT` を読み、指す版ファイル `v<id>` のチェックサムを確かめて版を復元する。`CURRENT` がない、読めない、チェックサムが合わなければ open を失敗させる | なし | A1 |
| Rc2 ファイルを確かめる | 版が参照するすべてのファイル（作業領域の中のファイル、`base.alopex` のセクション、`legacy.d/` のファイル）があり、大きさとチェックサムが合うことを確かめる。1 つでも欠ければ open を失敗させる | なし | A4 |
| Rc3 WAL を読む | 番号が `wal_floor` 以上のセグメントを番号順に読み、セグメントの番号が `wal_floor` から欠けずに続くこと、各記録の CRC、位置が `flushed_lsn + 1` から連続していることを確かめる。下の WAL の規則に合わなければ、何も書かず何も消さずに open を失敗させる | なし | A6、A7 |
| Rc4 再生する | 記録を順に MemTable に適用する。`FileIngest` は、`commit_lsn > max_ingest_lsn`（未導入）なら、ファイルの存在・大きさ・CRC を確かめて導入する。ファイルが合わなければ破損（`IngestMissing`）として open を失敗させる。`commit_lsn <= max_ingest_lsn`（導入済み）なら、元のファイルを求めず、通常の書き込みだけを適用する（§5.3） | メモリのみ | A6、D3 |
| Rc5 回復の Flush | 再生した記録があれば、MemTable を SST に Flush して同期し、ディレクトリを同期する | 新しい SST | A6 |
| Rc6 新しい WAL | 番号 m = 記録のある最後のセグメント（Rc3 の末尾。なければ `wal_floor` のセグメント）の番号 + 1 で新しい WAL セグメントを作って同期し、ディレクトリを同期する。m の名前のファイルがあれば、作り直して上書きする（前の回復が作って版に載せる前に止まった、記録のないセグメント。A1 の版ファイルと同じ扱い）。以後の commit はここに書く | 新しい WAL セグメント | A6 |
| Vp1〜Vp4 回復の版 | Rc5 の出力と Rc4 の導入を載せ、`wal_floor` を m にした版を、§5.1 の手順で永続化する（版ファイル、`CURRENT`）。`flushed_lsn` は再生した最後の位置、`max_ingest_lsn` は導入した最後の位置で、再生した記録がなければどちらも前の版の値のままにする（値は減らない） | 新しい版ファイル、`CURRENT` | A1、A6 |
| Rc7 消す | ディレクトリを全走査し、下の分類で Garbage を消し、Unknown を隔離する。DB のロックファイル `LOCK` は残す集合に入れ、消さない（A12） | 削除と隔離だけ | A5、A12 |

**WAL の規則（Rc3）。** 手本の A7 に、次の規則を加えた（§3.6.1 の手本より厳しくした点）。末尾の扱いはこの 1 か所で決め、回復が何度途中で止まっても同じ判定になるようにする。

- **セグメントの番号。** `wal_floor` のセグメントがなければ `MissingWal` で失敗させる。`wal_floor` 以上のセグメントの番号に欠番があれば `CorruptWal` で失敗させる。WAL のセグメントは、ほかのファイルと番号を共有せず、+1 ずつ振る（Rc6、Fl1。RocksDB はすべてのファイルで番号を共有するので WAL の番号が飛ぶ。本書の番号付けはこの点が手本と違う）。版は、自分の `wal_floor` のセグメントが耐久化された後にしか書かず、新しいセグメントは記録のある最後のセグメントの次の番号に作るので（Rc6、Fl1）、正しい停止ではどちらも起きない。
- **末尾。** 記録のあるセグメントのうち番号が最大のものを末尾とする。末尾の最後の記録が不完全なら、それだけを捨てる。末尾より後のセグメントは、空か、ヘッダーが不完全でなければならない（どちらも、回復か WAL の切り替えが作って、記録を書く前に止まったセグメント）。末尾より前のセグメントのヘッダーが不完全、または末尾の最後以外の記録が不完全なら、`CorruptWal` で失敗させる。回復が止まって記録のない空のセグメントが後ろに増えても、末尾は変わらないので、許していた不完全な記録はそのまま許される（r8 は「最後のセグメント」の末尾だけを許したので、回復が 1 度止まると、許していた記録が破損になった。§11.5 の B2）。
- **記録の位置。** 位置は `flushed_lsn + 1` から連続していなければならない。途切れていれば `CorruptWal` で失敗させる。記録のあるセグメントがまるごと失われた場合は、ここで検出する。
- **導入済みの取り込み。** 版の `max_ingest_lsn` が `flushed_lsn` より大きいのに、読めた最後の記録の位置が `max_ingest_lsn` より小さければ、`TailBelowIngest` で失敗させる。導入済みの取り込みの commit 記録は、導入の前に同期されているので（§5.3）、それより手前で WAL が終わるのは同期済みの記録が失われたときだけである（§11.4 の H2）。

どれも何かを消す前（Rc7 より前）に判定する。

**回復の版より前には何も消さない。** Rc1〜Rc4 は読むだけで、Rc5〜Rc6 と Vp1〜Vp4 は新しいファイルを書いて `CURRENT` の rename で切り替える。回復の Flush（Rc5）、新しい WAL（Rc6）、回復の版の順は手本の順序で（A6）、回復の版の `wal_floor` が指すセグメントは、版が見えるときには必ずある。Vp3 の rename が残る前に止まれば、次の回復は同じ `CURRENT` から始める。Rc6 で作ったセグメントは記録のないまま残り、次の回復は末尾より後のセグメントとして読み、Rc6 で同じ番号に作り直す。K の後に読めた同期していない末尾の記録は、その後の P で失われ得るので、次の回復が読む記録は前の回復が読んだ記録の前の部分になることがある。どちらの結果も Tx2 で許容した範囲（応答していない commit が残るか残らないか）で、応答済みの commit はどちらにもある。Vp3 の rename が残った後に止まれば、回復の版が採用した記録を含んでいるので、次の回復は同じ結果に達し、`wal_floor` より小さいセグメントは Rc7 で Garbage になる。読んだ記録（強制終了の後は同期していない記録も読める）に依存するのは、Rc5、Rc6、Vp1〜Vp4 で自分の同期が成功した後だけである。

| 状態 | 判定（Rc7） | 扱い |
|---|---|---|
| Live | 版にある | 消さない（Rc2 で確かめ済み） |
| Garbage | L1 の命名規則に合う名前（一時名・最終名を問わない）で、版にない。`CURRENT` が指さない版ファイル、番号が `wal_floor` より小さい WAL セグメントを含む。`CURRENT`、`LOCK`、`base.alopex`、`legacy.d/` は版にない名前だが、常に残す | 削除する |
| Unknown | L1 の命名規則に合わない | 消さずに `quarantine/` へ移して警告する |

Garbage を消してよい根拠は、ファイルが有効になる経路が「版に載る」の 1 つしかなく（取り込みも Rc4 で版に載る）、Rc7 は回復の版が耐久化された後（Vp4 の後）に走るからである。`CURRENT` より大きい番号の版ファイルも Garbage だが、消さずに残っていても、次の版の書き込みが作り直して上書きするので害はない（A1）。

Rc7 の後、`RetentionRegistry` の永続的な保持者、`gc_safe_point`、`changelog_gc_floor` を KV から復元し（§3.2）、公開時刻を設定して、commit、保守ワーカー、回収を始める。

**運転中の回収。** 運転中は、版から外れたファイルを、それを参照する `Version` がすべて解放されたとき（参照カウントが 0 になったとき）にだけ削除する（RocksDB の obsolete file、Pebble の zombie から obsolete への遷移と同じ）。削除の候補は版の書き手のロックの下で「すべての生存中の `Version` が参照するファイル」と `pending_outputs` の和集合を取り、そのどちらにもないものに限る。TableCache からリーダーを追い出しても参照カウントは減らないので、古い版だけを持つ読み手が後でファイルを開き直せなくなることはない。`base.alopex` と `legacy.d/` は運転中に消さない（close で作業領域ごと消す。§5.7）。

読めないファイルを読み飛ばして open を成功させることはしない。

#### 5.5.2 旧形式の取り込み（差分 D2）

v0.8.17 以前の公開版が書いたデータは、初回の書き込み用の open で、旧形式のファイルを**変えずに**作業領域へ移し、その上に最初の版を作る。旧形式の読み手が読んでいた集合を、そのまま最初の版にする。

| 旧形式 | 集合を表すもの | 配置を表すもの | 退役を表すもの |
|---|---|---|---|
| 単一ファイル単体（v0.8.8 以降） | 単一ファイルの SSTable セクション | `LsmManifest` の `table_levels` | なし |
| 稼働中のサイドカー（v0.8.x） | `sst/*.sst` の列挙 | 単一ファイルの `table_levels`、なければ L0 | `compaction.obsolete`（ALXOBS01）に記録されたファイル |
| サイドカーと単一ファイルの両方 | 旧規則で選んだ方だけ。`X.alopex.d/lsm.wal` があればサイドカー、なければ単一ファイル。選ばなかった方の行は読まない | 同上 | 同上 |

取り込みは、書き込み用の open（§5.7 Op1〜Op6）と同じ手順で、移す元に旧形式のサイドカー `X.alopex.d/` が加わるだけである。

1. 旧規則で集合を決める。どの元がどこにあるか（移す元の識別）と、どの元の集合を読むか（選択）を分けて `v1` に書く。`v1` は、選んだ方の集合だけを、`Location::Base`（単一ファイルのセクション）か `Location::Legacy`（`legacy.d/sst/` のファイル。`compaction.obsolete` に記録されたものを除く）で参照し、新しい `db_uuid` と `run_id`、移す元すべての識別を持つ。選ばなかった方も、根の規則を 1 つにするために中へ移すが、行は読まない（サイドカーを選んだときに単一ファイルから読むのは配置の `table_levels` だけ）。旧版で上書き・削除された値が、選ばなかった方から復活することはない（r8 のモデルは両方の和を期待値にしていた。§11.5 の H9）。
2. 選んだのがサイドカーなら、旧形式の WAL の checkpoint より後の記録を、旧版と同じ読み方で読み（旧版は checkpoint を越える記録を再生する。SST にはなく WAL にだけある更新も含む。[alopex `lsm/mod.rs` L674–L706](https://github.com/alopex-db/alopex/blob/62e890258a775a33f1e7d1fb823a6ac621938a88/crates/alopex-core/src/lsm/mod.rs#L674-L706)）、新しい形式の記録として最初の WAL セグメントに書く。単一ファイルを選んだときは、このセグメントは空である。`v1` の `flushed_lsn` は checkpoint の位置、`wal_floor` はこのセグメントの番号である。以後は §5.5.1 の回復がこのセグメントを再生する。
3. `CURRENT` を書いて準備中の作業領域を完成させ、元（`X.alopex` があればそれと `X.alopex.d/`）を中へ移し、正式な名前へ rename する（§5.7 Op3〜Op6）。

- 旧形式のファイルは、手順 1〜3 でも運転中でも変えない。中へ移すのは rename だけで、内容は変わらない。消すのは、close で新しい `X.alopex` が耐久化された後に作業領域ごと消すときだけである（§5.7 Cl6〜Cl8）。したがって、新しい形式の正本ができるまで、旧形式のファイルは旧規則で読める状態のまま残る。r6 の、Reclaim の前に新しいコンテナを照合する手順（§11.3 の M2）は要らなくなった。
- 手順 3 の前に止まれば、準備中の作業領域は完成していないのでごみで、旧形式がそのまま正本である（§3.3）。手順 3 の途中で止まれば、根の規則が続きを行う。
- 旧規則で集合に入るファイルが読めない場合、旧形式で廃棄記録と出力の関係が判別できない場合（廃棄記録にない出力と、その入力が両方残っている等）は、ファイルを保全したまま open を失敗させ、どのファイルが判別できないかをエラーに含める。
- 単一ファイルがなく `X.alopex.d/` だけがある旧形式も、同じ手順で取り込む（移す元が `X.alopex.d/` だけになる）。
- 取り込みの正しさは、旧規則の読み手が返す行と、取り込み後の最初の版と WAL の再生が返す行が一致することで確かめる。期待値は旧規則の読み手から独立に作り、取り込みの手順から作らない。欠けた行と、選ばなかった方から余分に現れた行の両方を検出する（§13.1、§13.7。§11.4 の H9、§11.5 の H9）。
- 読み取り専用の open は、旧形式をその場で旧規則で読み、何も移さない。
- `#920` の未公開ブランチ（`perf/920-read-opt`）が書いた表プロパティ `int_pk` / `int_pk_migrating` は公開版の形式ではないため、互換の対象にしない（§14 決定 8）。

### 5.6 リーダー資源

```rust
/// 開いているファイルの上限付きキャッシュ。起動時も運転中も同じ上限に従う
pub struct TableCache {
    capacity: usize,
    readers: Mutex<LruCache<u64, Arc<FileReader>>>,
}

impl TableCache {
    /// 必要時に開き、上限を超えたら使われていないリーダーから閉じる
    pub fn get(&self, meta: &FileMeta) -> Result<Arc<FileReader>>;
}
```

open 時は各ファイルのメタデータと CRC を確認したら閉じ、全リーダーを保持しない。上限に達して開けない場合は、使われていないリーダーを閉じて再試行し、それでも開けなければエラーを返す。

### 5.7 単一ファイルと作業領域（差分 D1）

[単一最終ファイル方針](../tech/file-format-comparison.md)は「MANIFEST 相当を `.alopex` の footer に含め、別ファイルの MANIFEST は持たない」と定めている。本設計はこれを close された状態に適用する。close された `X.alopex` は、版の全量と識別子を Metadata セクションに持つ完結したファイルである。運転中の版と `CURRENT` は作業領域の中にあり（§5.1）、単一ファイルには書かない。

```rust
/// 単一ファイルの Metadata セクション
pub struct SingleFileMeta {
    pub db_uuid: [u8; 16],              // DB の作成時に決め、変えない。export は新しい値を付ける
    pub closed_run_id: Option<[u8; 16]>, // close が書いた場合、閉じた作業領域の run_id。export は None
    pub export_id: Option<[u8; 16]>,    // export が書いた場合、その export の識別子。close は None
    pub version: Version,               // 版の全量。すべてのファイルは Location::Base（このファイルのセクション）
    pub wal_tail: Option<SectionRef>,   // 版の flushed_lsn より後、書いた時点の applied_lsn までの commit 記録
}
```

**ロック（A12、差分 D1）。** ロックは 2 種類で、どちらも `flock` である。

| ロック | 対象 | 持つ間 | 取れないとき |
|---|---|---|---|
| 根のロック | 親ディレクトリ（`O_RDONLY` で開いたディレクトリ） | 根の名前を調べて動かす間だけ（Op1〜Op6 と続き、Op7、Cl4〜Cl7、export の宛先の確認から Ex5 まで）。退役名を作る・消す操作はすべてこの中で行う | 待つ |
| DB のロック | 開いている間は `X.alopex.run/LOCK`。close された DB では `X.alopex` そのもの、`X.alopex` がなく旧形式の `X.alopex.d/` だけがあればそのディレクトリ（`O_RDONLY` で開いたディレクトリに `flock`） | open から close まで（書き手は排他、読み手は共有） | 待たずに `Locked` |

- `LOCK` は Op1 で準備中の作業領域の中に作ってロックし、作業領域と一緒に名前が変わる。close でも回復の削除（Rc7）でも消さず（A12）、作業領域が退役名へ移った後に Cl7 で中身と一緒に消える。作業領域の外にロックファイルはない。r7 は親ディレクトリにロックファイルを置いて close で消したので、消した後に 2 つの open が別のファイルをロックし、書き手が 2 つになり得た（§11.4 の B3）。
- DB のロックは根のロックを持っている間にしか取らず、取れなければ待たずに失敗する。待つのは根のロックだけで、根のロックを持つ者は何も待たない。したがって待ち合いで止まることはない。
- 根のロックを親ディレクトリに置くのは、根の状態（単一ファイル、作業領域、準備中、退役名）をまたいで変わらない名前がそこしかないからである（D1 の理由）。
- 退役名の削除（Cl7）を根のロックの中で行うので、前の close が消すのは自分が作った退役名だけである。r8 は根のロックを外した後に消したので、その間に次の世代が open と close を終えて作った同じ名前の退役名を、前の close が消せた（§11.5 の B1）。
- この 2 つのロックで、書き手が 2 つにならないこと、書き手と読み手が同時にならないこと、待ち合いで止まらないこと、close が別の close の退役名を消さないことを、実際の `flock` を使い、3 つのプロセスのすべての実行順で確かめた。確かめたのはロックの手順だけで、ファイルの内容と電源断は状態モデルが扱う（§13.7）。
- 親ディレクトリを開けない、または `flock` が使えない環境では、書き込み用の open を `Unsupported` で失敗させる。複数のプロセスからの同時の読み書きは範囲外である（§17）。

**読み取り専用の open。** 根のロックの下で根の名前を調べる。何も移さず、何も書かず、何も消さない。

- `X.alopex` だけがある（close された DB）: `X.alopex` に共有の DB のロックを取り、根のロックを外して、`X.alopex` を読む。`wal_tail` の記録はメモリの上で再生する。
- 作業領域がある: 何も読まない。作業領域の `LOCK` に共有のロックを待たずに試し、取れなければ（書き手が持っている）`Locked`、取れれば（書き手がいない）外して `RecoveryRequired` を返す。準備中の作業領域だけがある: `RecoveryRequired` を返す。作業領域には同期していない内容が残っていることがあり、それを返すと、後の回復で消える内容を見せることになる（r7 はそうしていた。§11.4 の H3）。回復は書き込み用の open が行う。
- 旧形式だけがある: 旧形式の DB のロック（上の表）を共有で取り、旧形式をその場で旧規則で読む（§5.5.2）。

**書き込み用の open（Op1〜Op7）。** 根のロックを取り、根の規則（§3.3）で正本を決める。退役名があれば、まず消す（ごみ。親ディレクトリを同期してから中身を消す）。

- 作業領域が正本なら、`LOCK` に排他の DB のロックを取り（取れなければ `Locked`）、根のロックを外して §5.5.1 の回復を行い、根のロックを取り直して Op7 を行う。
- 準備中の作業領域が完成していれば、その `LOCK` をロックして、下の続きを行う。完成していなければ消して、単一ファイルの場合と同じに扱う。
- 単一ファイル（または旧形式。§5.5.2）が正本なら、DB のロックの対象（`X.alopex`、なければ `X.alopex.d/`）に排他のロックを取ってから（取れなければ `Locked`。close された DB を読み手が読んでいる）、Op1〜Op6 を行う。DB がまだない場合は、元のない `v1` で同じ手順を行う。

1. **Op1.** 準備中の作業領域 `X.alopex.run.tmp/` を作り、親ディレクトリを同期する。中に `LOCK` を作って排他のロックを取る。
2. **Op2.** 準備中の作業領域に、最初の版 `v1` と最初の WAL セグメントを書いて同期し、ディレクトリを同期する。`v1` は、移す元のファイルを `Location::Base` で参照し、新しい `run_id` と、移す元の識別（大きさとチェックサム）を持つ。WAL セグメントには、単一ファイルの `wal_tail` の記録（旧形式なら checkpoint より後の記録。§5.5.2）を写す。`v1` の `flushed_lsn` は元の版の値で、`wal_floor` はこのセグメントの番号である。
3. **Op3.** `CURRENT` を書いて（§5.1 の Vp2〜Vp4 と同じ手順）、準備中の作業領域を完成させる。**ここから後は、根の規則が続きを行う。**
4. **Op4.** 元を準備中の作業領域の中へ rename する（`X.alopex` → `X.alopex.run.tmp/base.alopex`。旧形式なら `X.alopex.d/` → `X.alopex.run.tmp/legacy.d/` も）。
5. **Op5.** 準備中の作業領域と親ディレクトリを同期する。
6. **Op6.** 準備中の作業領域を `X.alopex.run/` へ rename し、親ディレクトリを同期する。**ここが書き込み用の open の原子点である。** 根のロックを外し、§5.5.1 の回復で開く。
7. **Op7.** 作業領域が正本で、隣に `X.alopex` があれば（close の Cl4〜Cl6 の途中で止まった）、その `closed_run_id` が作業領域の `run_id` と一致することを確かめて unlink し、親ディレクトリを同期する。一致しなければ `AmbiguousRun` で失敗させ、何も消さない。

**続き。** 根の規則が続きを行うとき（Op3 の後に止まった場合）は、まず準備中の作業領域を同期する。同期が成功したときだけ、外に残っている元の大きさとチェックサムが `v1` の記録と合うことを確かめ（合わなければ `AmbiguousRun`）、Op4〜Op6 で中へ移す。見えている `CURRENT` は耐久化されていないことがあり、同期しないまま元を移すと、電源断で `CURRENT` の rename だけが失われて元を移した rename だけが残り、完成していない準備中の作業領域の中に元がある状態（`MissingBase`）になる（r7 は Op5 の同期で足りるとしていた。§11.4 の B4、§13.7）。中にも外にも元がなければ `MissingBase` である（§3.3）。

**WAL の所有（A6、A8）。** 現用のセグメントは常に 1 つで、退役させない。セグメントのヘッダーは `{ db_uuid, run_id, number }` で、回復はヘッダーが版と合わないセグメントを破損として扱う。MemTable を切り替えるとき（commit の直列化区間で、commit の境界で）、前のセグメントを同期して閉じ、新しいセグメント（番号は前の + 1）を作ってヘッダーを書き、同期して、WAL のディレクトリを同期してから、それを現用にする。どこかで失敗したら L2 を停止状態にする。セグメントを消してよいのは、その番号が耐久化された版の `wal_floor` より小さくなった後だけである（§5.2 手順 4）。

**close（Cl1〜Cl8）。**

1. **Cl1.** close 中の印を付け、新しい commit と、版を参照する新しいもの（ReadView、イテレーター、export の固定）を受け付けない（`Closed`）。背景の Flush・Compaction・Reclaim と、すでにある版の参照（同じプロセスの ReadView とイテレーター、進行中の export）がすべて外れるのを待ってから、commit の直列化区間で、現在の版 V と `L = applied_lsn` を固定する（r7 は export を待たなかったので、close が export の固定を追い越して作業領域を消し得た。§11.4 の H6）。（r8 は export だけを待ったので、ReadView やイテレーターが読んでいる作業領域を Cl7 が消せた。§11.5 の H4）。取り込みは応答の前に版へ導入されるので（§5.3）、L 以下の取り込みはすべて V にある。L2 か版の書き手が停止状態なら、何もせずに失敗を返す。作業領域はそのまま残り、次の open が回復する。
2. **Cl2.** 作業領域の中に一時名 `close.tmp` で新しい単一ファイルを書く。V のすべてのファイルの内容をセクションとして書き、V の `flushed_lsn` より後で L 以下の commit 記録を `wal_tail` セクションに書き、Metadata セクション（`closed_run_id` は作業領域の `run_id`）を最後に書く。WAL の記録の読み方は回復の Rc3〜Rc4 と同じで、導入済みの取り込みは元のファイルを求めない。
3. **Cl3.** `close.tmp` を同期する。
4. **Cl4.** 根のロックを取り、`close.tmp` を `X.alopex` へ rename する。`X.alopex` の名前は空いているので置き換えではない。
5. **Cl5.** 親ディレクトリと作業領域を同期する。新しい `X.alopex` の名前と内容が耐久化される。
6. **Cl6.** 退役名が残っていれば先に消す。作業領域を退役名 `X.alopex.run.retire/` へ rename し、親ディレクトリを同期する。**ここが close の原子点である。** 正式な名前の作業領域がなくなり、`X.alopex` が正本になる。根のロックは持ったまま Cl7 へ進む。rename か親ディレクトリの同期が失敗したら、根のロックを外し、close は失敗（結果は不明）として返し、何も消さず、ハンドルを停止状態にする（§5.8）。
7. **Cl7.** 根のロックを持ったまま、退役名の中身と、退役名のディレクトリを消し、親ディレクトリを同期してから、根のロックを外す（S6、S7）。根のロックの中なので、消す退役名は Cl6 で自分が作ったものである。消している途中で止まった退役名は、次の書き込み用の open が根のロックの中で消す。
8. **Cl8.** DB のロックを外す（`LOCK` を閉じる）。`LOCK` は Cl7 で退役名と一緒に消えている。

Cl6 で退役名へ移してから消すので、消している途中で止まっても、正式な名前の作業領域が中途半端に残ることはない。Cl4 の後で Cl6 の rename が残る前に止まった場合は、作業領域が正本のままで、Op7 が `closed_run_id` と `run_id` の一致を見て、`X.alopex` をごみとして消す。正本が作業領域から単一ファイルへ移るのは Cl6 の 1 点だけで、2 つを比べてどちらかを選ぶ規則はない。Cl6 の失敗を成功として返さないのは、親ディレクトリの同期が失敗した後の電源断で rename が失われ、作業領域が正本に戻り得るからである（r7 はこれを成功として返した。§11.4 の H4）。成功として返すのは、退役名が耐久化された後の Cl7 の失敗だけである（残った退役名はごみで、次の open が消す）。

close の書き込みは DB の大きさに比例する。これは v0.8.8 から公開版が行っている close の収束と同じ量である。ファイルシステムが reflink や `copy_file_range` を持つ場合は、`base.alopex` のセクションと SST の内容をそれで写す（§13.4 で計測する）。close で既存の単一ファイル（`base.alopex`）に追記して書く量を減らす方式は、正本の作業領域の版が参照するファイルを書き換えることになり、Cl6 まで作業領域だけが正本であるという規則（§3.3）が成り立たないので採らない（§17）。

**export（Ex1〜Ex6。A11）。** 呼び出し時点までに応答したすべての commit を含む単一ファイルを、新しい `db_uuid` で別の場所 `Y.alopex` に書く。元の DB は変えない。

1. **Ex1.** close 中の印があれば `Closed` で失敗させる。宛先の親ディレクトリを `O_RDONLY` で開き、以後の操作はすべてこのディレクトリの fd に対する相対名で行う（途中で宛先のパスが付け替えられても、確かめたディレクトリに書く）。その実パスが、DB が持つディレクトリ（`*.alopex.run/`、`*.alopex.run.tmp/`、`*.alopex.run.retire/`、`*.alopex.d/`）の中なら `InvalidDestination` で失敗させる。これらの中身は回復と close が消すか移すので、そこに書いた宛先は失われる（§11.5 の H6）。commit の直列化区間で、現在の版 V と `L = applied_lsn` を固定し、`export_id`（128 ビットの乱数。呼び出し元が渡してもよい）を決める。固定の間は、V のファイルと、番号が V の `wal_floor` 以上の WAL セグメントを消さない（RocksDB の Checkpoint がファイルの削除を止めるのと同じ）。commit は止めない。
2. **Ex2.** 宛先の親ディレクトリに一時名で単一ファイルを書く。内容は、固定した V のファイルと、WAL から読んだ L 以下の記録だけから作る（Cl2 と同じ読み方）。MemTable は使わない。MemTable には L より後の記録が入っていることがあるからである（r7 は固定したメモリの状態を写すと書いていた。§11.4 の H10）。`db_uuid` は新しい値、`closed_run_id` は `None`、`export_id` は Ex1 の値である。
3. **Ex3.** 一時名のファイルを同期する。
4. **Ex4.** 宛先の親ディレクトリの根のロックを取り、`Y.alopex`、`Y.alopex.run/`、`Y.alopex.run.tmp/`、`Y.alopex.run.retire/`、`Y.alopex.d/` がどれもないことを確かめてから、`Y.alopex` へ置き換えない rename（Linux の `renameat2` に `RENAME_NOREPLACE`、macOS の `renamex_np` に `RENAME_EXCL`）を 1 回行う。どれかがあれば `DestinationExists` で失敗させ、一時名を消す。r7 は `Y.alopex` だけを見たので、開いている DB（`Y.alopex.run/`）の隣に `Y.alopex` を書けた（§11.4 の H5）。
5. **Ex5.** 宛先の親ディレクトリを同期する。**ここが export の原子点である。** 根のロックを外す。
6. **Ex6.** 固定を外す。どこで失敗しても、固定は必ず外す。

export の結果は 3 つである（r7 は成功と失敗の 2 つで、宛先があるかどうか分からない失敗を区別できなかった。§11.4 の M4）。

| 結果 | 意味 | 呼び出し元がすること |
|---|---|---|
| `NotPublished` | Ex4 の rename の前に止まった。宛先は作られていない | やり直してよい |
| `Unknown { export_id }` | Ex4 の rename か Ex5 の同期で失敗した。宛先があるか、耐久化されたかが分からない | `verify_export(Y, export_id)` を呼ぶ。これは `Y.alopex` を読み、`export_id` が一致すれば `Y.alopex` と親ディレクトリを同期して、両方が成功したときだけ `Done` を返す。それ以外（`Y.alopex` がない、別の `export_id`、同期の失敗）は `Unknown` のまま返す。宛先がないことは、rename が起きなかったのか、起きた後に電源断で戻ったのか、別の操作が消したのかを区別できないので、出していないとは言わない（r8 はここで `NotPublished` を返し得た。§11.5 の H5）。`Unknown` のときは、新しい `export_id` で export をやり直してよい。Ex4 が宛先の名前がないことを確かめるので、上書きはしない |
| `Done` | Ex5 が成功した | — |

置き換えない rename がない環境では、export を `Unsupported` で失敗させる。r8 は `link` と一時名の `unlink` で代えたが、電源断の後に宛先と一時名の残り方が 4 通りになり、結果の分類を崩した（§11.5 の M5）。Ex4 の rename が 1 回なので、停止の後に残るのは、一時名だけか宛先だけかのどちらかである（前提 2）。

export が書くのは、固定した V と、L までの WAL の記録だけで、宛先を開いたときに見える行は、固定した時点で見えていた行と等しい（足りないものも余分なものもない。§13.7 の不変条件）。固定の後の commit は含まない。応答と同時の commit を含めるかどうかは、Ex1 の直列化区間の前後で決まる。

### 5.8 ファイル操作境界と耐久化

L1 の中に、ファイル操作の唯一の入口となる trait を置き、本番とテストで同じコードを通す。**名前の耐久化は `LsmFs` が保証する。** 呼び出し側は「公開したら耐久化済み」とだけ扱い、ディレクトリの同期を自分で行わない。公開する API は合成した操作（`publish`、`rename_dir_entry`、`create_dir`、`remove`）でも、故障注入は内部の各システムコールの前後に置き、どの操作の後で何が失敗したかを識別できるようにする。§5.9 の各表は、この単位で 1 行ずつ書く。

```rust
pub trait LsmFs: Send + Sync {
    fn open(&self, path: &Path) -> Result<Box<dyn LsmFile>, FsError>;
    fn create(&self, path: &Path) -> Result<Box<dyn LsmFile>, FsError>;
    /// ディレクトリを作り、親ディレクトリを同期する
    fn create_dir(&self, path: &Path) -> Result<(), FsError>;
    /// 同期済みの一時ファイルを、空いている最終名へ公開し、親ディレクトリを同期する。
    /// 最終名がすでにあれば NotApplied で失敗する（置き換えない）
    fn publish(&self, from: &Path, to: &Path) -> Result<(), FsError>;
    /// 同期済みの一時ファイルで既存の名前を置き換え、親ディレクトリを同期する。
    /// 作業領域の中の CURRENT だけに使う（A1、§5.1 の Vp3〜Vp4）
    fn replace_current(&self, from: &Path, to: &Path) -> Result<(), FsError>;
    /// ファイルかディレクトリを、同じファイルシステムの空いている名前へ移し、
    /// 移す前と後の両方の親ディレクトリを同期する（Op4〜Op6、Cl4〜Cl6）
    fn rename_dir_entry(&self, from: &Path, to: &Path) -> Result<(), FsError>;
    /// ファイルまたは空のディレクトリを消し、親ディレクトリを同期する
    fn remove(&self, path: &Path) -> Result<(), FsError>;
    fn list(&self, dir: &Path) -> Result<Vec<PathBuf>, FsError>;
}

pub enum FsError {
    /// 何も変えていないことが分かっている失敗
    NotApplied(io::Error),
    /// 一部だけ書いた、または全部届いたかが分からない書き込みの失敗
    Partial(io::Error),
    /// ファイルまたは親ディレクトリの同期の失敗。耐久化されたかが分からない
    Durability(io::Error),
}

/// テスト用: 内部の各システムコール（create、write、fsync、rename、mkdir、unlink、
/// ディレクトリの fsync）の前と後で、失敗・部分書き込み・強制終了・電源断を注入し、
/// 実行した操作列を記録する
pub struct FaultInjectingFs<F: LsmFs> { /* ... */ }
```

r6 の `can_replace_open_file`（開いているファイルを名前ごと置き換えられるか）は削除した。既存の名前を置き換える rename は、作業領域の中の `CURRENT` だけに使い（`replace_current`。§3.3）、開いているファイルは置き換えない。

| 失敗 | 扱い（手本） |
|---|---|
| 出力の公開（§5.2 手順 2）で `FsError::Durability` | 出力を使わず版も書かない。出力は次回の回復で Garbage として消される |
| 版ファイル・`CURRENT` の書き込みか同期の失敗 | 版の書き手を停止状態にする。再試行しない。再オープンの回復が、`CURRENT` が指す方の版から続ける（A9 を広げたもの、§5.1） |
| WAL の追記の `FsError::Partial`、WAL の同期の `FsError::Durability` | L2 を停止状態にし、以後 WAL に追記しない（A9、§6.1）。壊れた末尾の後ろに次の記録を書くことはない |
| open（Op1〜Op7）の失敗 | open を失敗させる。作ったものは消さない。次の open が根の規則で、ごみか続きかを決める |
| close の `close.tmp` の書き込み・同期（Cl2〜Cl3）の失敗 | close を失敗させ、`X.alopex` へ rename しない。作業領域はそのまま正本で、次の open が回復する。`close.tmp` は回復の Rc7 で Garbage になる |
| close の rename か同期（Cl4〜Cl5）の失敗 | 結果は不明。作業領域を消さずに close を失敗させる。次の open が根の規則で決める（`X.alopex` が耐久化されていれば `closed_run_id` が一致する） |
| close の退役（Cl6）の rename か親ディレクトリの同期の失敗 | 結果は不明。close を失敗させ、何も消さず、ハンドルを停止状態にする。次の open が根の規則で決める（作業領域が戻っていれば作業領域が正本で、Op7 が `X.alopex` を消す） |
| close の削除（Cl7）の失敗 | close は成功として返す（退役名は Cl6 で耐久化済み）。残った退役名は次の open がごみとして消す |
| export の Ex2〜Ex3 か、Ex4 の確認の失敗 | `NotPublished`（宛先がすでにあれば `DestinationExists`）。一時名を消し、固定を外す。元の DB は変わらない |
| export の Ex4 の rename か Ex5 の同期の失敗 | `Unknown { export_id }`。固定を外す。呼び出し元は `verify_export` で確かめる（§5.7） |
| ディレクトリの作成・削除の後の親ディレクトリの同期の失敗 | その操作の結果は不明。作成なら作ったディレクトリを使わず、削除なら次の回復で改めて Garbage として扱う |
| 回復での書き込みか同期の失敗（§5.5.1 Rc5、Rc6、Vp1〜Vp4） | open を失敗させ、何も消さない |

現行の `replace_file`（Windows 以外では `rename` のみ）は `LsmFs::publish` の実装の一部として使い、置き換えない rename と親ディレクトリの同期を `publish` に加える。置き換えない rename は、Linux では `renameat2` の `RENAME_NOREPLACE`、macOS では `renamex_np` の `RENAME_EXCL` で行う。それがない環境では、export は `Unsupported` で断り（§5.7）、DB の名前（`X.alopex` と作業領域）は、根のロックの下で宛先がないことを確かめてから rename する。根の名前を作る手順はどれも根のロックを持つので、確かめた後に宛先が現れることはない。どの方法を使うかは §13.1 で環境ごとに試験する。

### 5.9 停止点の網羅表

ファイルを変えるすべての手順を、1 操作ずつ停止点として列挙し、各停止点の回復結果を表にする（ALICE の crash-state の列挙、RocksDB の crash test・fault injection と同じ考え方）。r7 から、作業領域の中の行（Tx、In、Vp、Fl、Cp、Rc）は手本の手順をそのまま書き、どの手本の行かを示す。作業領域の外の名前を扱う行（Op、Lg、Cl、Ex）は差分 D1・D2 で、§13.7 のモデルが探索する。r8 は、手本の行のうち `CURRENT` の置き換え（Vp1〜Vp4）、回復の Flush と新しい WAL と回復の版の順序（Rc5〜Rc6）、導入済みの取り込み（In4〜In6）もモデルで実行する。r9 は、すべての同期の呼び出し（ファイルとディレクトリ）に W を入れる。

**障害モデル。**

| 記号 | モデル | 停止後に残るもの |
|---|---|---|
| K | プロセスの強制終了 | 完了したシステムコールの結果はすべて残る（同期していない書き込みも、ディレクトリ操作も残る） |
| P | 電源断・OS の停止 | 同期済みのデータと、親ディレクトリを同期した名前の操作だけが確実に残る。同期していない書き込みは、なくなる、残る、途中まで残る（任意の位置で切れ、後ろにごみが付く）のどれも起こり得る。同期していないディレクトリ操作は、**任意の一部**が残る（同じディレクトリの中の操作どうしでも、行った順に残るとは限らない）。rename は古い名前か新しい名前のどちらか一方になる（原子的。ディレクトリをまたぐ rename も 1 つの操作）。名前と内容は独立に決まる |
| W | 書き戻しの失敗 | 同期が失敗を返す。ファイルでは、失敗したページは clean としてキャッシュに残るので、プロセスは書いた内容を読めるが、ディスクにはない。後の同期は書き直さずに成功する（A9）。ディレクトリでは、操作は未確定のまま残り、後で同じディレクトリの同期が成功すれば耐久化される（前提 3） |

同期や書き込みが失敗した場合（W を含む）は、その操作の結果を「不明」として扱い、部品を停止状態にする（A9、§5.8）。表の「回復」は、根の規則（§3.3）と §5.5.1 の回復（Rc1〜Rc7）で行う。**表のどの行でも、回復の途中で再び止まった場合は、最初からやり直して応答済みの commit をすべて含む状態に達する。** 回復が採用を耐久化した（回復の版の Vp3 の rename が残った）後なら、同じ結果になる（§5.9.10）。

r7 の P は、同じディレクトリの同期していない操作が前から順に残るとしていた。これは手本も前提にしていない強い仮定で、r8 は外した（§0.3）。この模型で、r7 の続きの open（Op4 の前に同期しない）、`CURRENT` の扱い、版番号の扱いがそれぞれ反例を持つことを §13.7 のモデルが示す。

**表の読み方。** ファイルの作成・公開・削除は §5.9.0 の共通の手順 S1〜S7 として 1 回だけ書き、各表の行はそれを番号で参照する（`Fl3.S3` は Fl3 の S3）。各行の検証の種類は §13.7 の対応表に示す。

| 検証の種類 | 意味 |
|---|---|
| モデルで実行 | §13.7 の状態モデルが、その行の操作を 1 つの遷移として実行し、各遷移の後の K・P・W を探索した |
| 表で確認 | この節の表で、各途中状態の期待値を書いて確かめた。モデルは実行していない |
| 実装時に注入 | §13.1 の障害注入試験で、その行の各システムコールの前後に K・P・W を注入して確かめる。表で確認した行はすべてこの対象になる |

#### 5.9.0 共通の手順（ファイルの公開と削除）

`LsmFs::publish`（§5.8）と削除は、どの手順でも次の操作列で行う。各途中状態の期待値はここで決め、各表はそれを参照する。

| # | 操作 | K で止まった場合 | P で止まった場合 | 扱い |
|---|---|---|---|---|
| S1 | 一時名でファイルを作る | 長さ 0 の一時名が残る | 親ディレクトリを同期していないので、ないか、長さ 0 で残る | どの記録も参照しない。Garbage |
| S2 | 内容を書く | 一時名で、内容が完全に残る（同期していない） | 一時名がないか、長さ 0、途中まで（後ろにごみ）、完全のいずれか | 同上 |
| S3 | ファイルを同期する | 一時名で完全に残る | 内容は完全。ただし名前は親ディレクトリを同期していないので、ないことがある | 同上。W なら部品を停止状態にする |
| S4 | 最終名へ rename する | 最終名で完全に残る | 一時名か最終名のどちらか（どちらも内容は完全）、または名前ごとない | まだどの記録も参照しないので、最終名でも Garbage |
| S5 | 親ディレクトリを同期する | 最終名で完全に残る | 最終名で完全に残る | 公開済み。これを参照する記録を書いてよい（A2、A10） |
| S6 | unlink する | 名前がない | 親ディレクトリを同期していないので、名前と内容が戻ることがある | 戻ったものは、消すと決めたのと同じ規則で再び Garbage になる |
| S7 | 親ディレクトリを同期する | 名前がない | 名前がない | — |

S3 の後・S5 の前の P で名前が消えることがあるので、公開の成功は S5 の成功だけで判断する。S1〜S7 は、後の記録が参照するまで意味を持たないファイル（出力、WAL セグメント、取り込みファイル）だけに使う。版ファイルは手本どおり最終名に直接書く（Vp1。`CURRENT` が指すまで意味を持たない点は同じ）。名前そのものが正本を切り替える rename（`CURRENT` の Vp3、Op4、Op6、Cl4、Cl6、Ex4）には、S4 の「最終名でも Garbage」を当てはめず、それぞれの行で期待値を書く（§11.3 の M6）。

#### 5.9.1 論理 commit（行、スキーマ世代、ジョブ状態、保持者、論理差分の回収を含む）

手本は RocksDB と fjall の WAL の書き込みである（A7、A9）。

| # | 操作 | K で止まった場合 | P で止まった場合 | 正本と回復 |
|---|---|---|---|---|
| Tx1 | 書き込み集合を作り、検証する（読み取り集合、範囲の読み取り、世代キー、要求記録、`OwnerGrant`） | 何も書いていない | 同左 | 確定していない。呼び出し元には応答していない |
| Tx2 | commit 記録を現用の WAL セグメントに追記する | 記録は完全に残る | 記録はない、途中まで、完全のいずれか | 完全なら確定済みとして再生する（応答前に確定し得るのは許容する。結果は要求記録で確かめられる、§6.4）。途中までなら、最後のセグメントの末尾として捨てる（A7）。部分書き込みで追記が失敗したら L2 は停止状態になり、次の記録を追記しない（A9） |
| Tx3 | WAL を同期する（**原子点**） | 記録は残る | 記録は残る | 再生する（Rc4）。W なら L2 は停止状態になり、応答しない。再オープンの回復は、読めた記録を再生して、新しい WAL、回復の Flush、回復の版の同期が成功してから依存する（Rc5、Rc6、Vp1〜Vp4） |
| Tx4 | MemTable への適用と取り込みの導入（§5.9.2 の In5〜In6） | メモリのみ | 同左 | 再生で完了させる |
| Tx5 | `applied_lsn` と `visible_ts` を進めて応答する | メモリのみ | 同左 | 再生後に設定し直す |

保持者の登録・解除、`gc_safe_point` の前進、論理差分ログの回収と `changelog_gc_floor` の前進、移行のバッチと再開点、要求記録は、すべてこの表の Tx2〜Tx3 で 1 件の commit 記録に入る。したがって「論理差分ログは消えたが `changelog_gc_floor` は古い」「バッチは書かれたが再開点は古い」といった中間状態は、どの停止点でも起こらない。

#### 5.9.2 取り込み（§5.3、差分 D3）

| # | 操作 | K | P | 正本と回復 |
|---|---|---|---|---|
| In1 | 番号を予約して `pending_outputs` に登録する | メモリのみ | 同左 | 何も参照していない |
| In2 | 各ファイルを S1〜S5 で公開する | §5.9.0 | §5.9.0 | どの記録も参照しない。公開済みでも未公開でも Garbage |
| In3 | `IngestReady` を作る（全ファイルの公開の成功、大きさと CRC、削除マーカーと範囲削除がない） | メモリのみ | 同左 | 同上。欠ければトランザクションを失敗させる |
| In4 | commit 記録（`FileIngest`）を Tx2〜Tx3 で書いて同期する（**原子点**）。ここから In6 まで commit の直列化区間を占め、ほかの commit は待つ（A13） | §5.9.1 | §5.9.1 | 下の 3 分類で決める |
| In5 | 版の書き手が、`commit_lsn` の順に、全ファイルを載せ `max_ingest_lsn = commit_lsn` にした版を Vp1〜Vp4 で永続化する | §5.9.3 | §5.9.3 | `CURRENT` が古い版を指していれば、回復の Rc4 が `commit_lsn > max_ingest_lsn` を見て導入する。新しい版を指していれば導入済みで、Rc4 は元のファイルを求めずに通常の書き込みだけを再生する。どちらでも In4 の記録は同期済みなので、取り込んだ行は見える。新しい版を指しているのに WAL が `max_ingest_lsn` より手前で終わっていれば `TailBelowIngest`（§5.5.1） |
| In6 | `pending_outputs` から外し、`applied_lsn` と `visible_ts` を進め、応答し、commit の直列化区間を出る | メモリのみ | 同左 | 再生後に設定し直す |

**In4 の後の 3 分類（§5.3）。** 止まった後の扱いは、回復が読んだ WAL に検証済みの連続した完全な記録があるかどうかだけで決める。

| 回復が読んだもの | 扱い |
|---|---|
| 完全な記録があり、未導入（`commit_lsn > max_ingest_lsn`） | In2 によりファイルの内容と名前は耐久化されている。Rc4 が導入する。ファイルがない、または大きさ・CRC が合わなければ `IngestMissing` で open を失敗させる |
| 完全な記録があり、導入済み（`commit_lsn <= max_ingest_lsn`） | 元のファイルを求めない（Compaction が置き換えていてよい）。通常の書き込みだけを再生する |
| 完全な記録がない（追記の前、または途中まで） | どの記録もファイルを参照しないので、全ファイルが Garbage。応答していない（応答は In6） |
| 判定できない（末尾以外の破損、連続性が切れている） | 何も消さずに open を失敗させる（A7） |

- 電源断で In1 の予約番号が失われ、同じ番号が後で再び予約されることがある。その番号はどの確定した記録にも載っていないので害はない（§5.1）。

#### 5.9.3 版の永続化（§5.1。手本 A1、A2）

| # | 操作 | K | P | 正本と回復 |
|---|---|---|---|---|
| Vp1 | 版の全量を `v<id>`（`<id>` は `CURRENT` の番号 + 1）に作り直して書き、同期し、親ディレクトリを同期する。同じ名前の残骸があれば上書きする | 新しい `v<id>` | 内容と名前は同期の後だけ確実 | `CURRENT` は古い版を指す。`v<id>` は Garbage で、次の版の書き込みが再び作り直す（A1） |
| Vp2 | `CURRENT` の内容（版の番号とチェックサム）を一時名で S1〜S3 で書く | §5.9.0 | §5.9.0 | 同上。一時名は Garbage |
| Vp3 | 一時名で既存の `CURRENT` を置き換える rename をする | 新しい `CURRENT` | 古い `CURRENT` か新しい `CURRENT` のどちらか（前提 2。`CURRENT` がない状態にはならない） | どちらでも、指す版ファイルは名前と内容が耐久化済み（Vp1、A2）。古い方なら古い版、新しい方なら新しい版（§13.6 W25） |
| Vp4 | 親ディレクトリを同期する（**原子点**） | 新しい `CURRENT` | 新しい `CURRENT` | 新しい版。W なら版の書き手は停止状態になり、再オープンの回復が `CURRENT` の指す方から続ける |
| Vp5 | 古い版ファイルを S6〜S7 で消す | §5.9.0 | 削除が戻ることがある | 戻った版ファイルは `CURRENT` が指さないので Garbage（A5） |

#### 5.9.4 Flush（§5.2）

| # | 操作 | K | P | 正本と回復 |
|---|---|---|---|---|
| Fl1 | MemTable を immutable にし、番号を予約する（commit の直列化区間で、commit の境界で）。前の WAL セグメントを同期する | 前のセグメントの記録は残る | 同左（同期済み） | 旧物理状態。WAL を再生して MemTable を作り直す。W なら L2 は停止状態になる |
| Fl2 | 新しい WAL セグメントを作り、ヘッダーを書いて同期し、WAL のディレクトリを同期して現用にする（§5.7 の WAL の所有） | 新しいセグメントが残る | 同期の前なら、ない、長さ 0、ヘッダーの途中のいずれか。ディレクトリの同期の後なら残る | 版の `wal_floor` は古いセグメントを指したままなので、古いセグメントから再生する。最後のセグメントが長さ 0 か、ヘッダーの途中なら、記録のない末尾として捨てる（A7）。新しいセグメントに記録を書くのは、ディレクトリの同期の後だけ |
| Fl3 | 出力を S1〜S5 で公開する | §5.9.0 | §5.9.0 | 旧物理状態。出力は Garbage |
| Fl4 | 版の書き手での検証（古い immutable がすべて導入済み、`flushed_lsn <= applied_lsn`、L2 が停止状態でない）と、新しい版（`flushed_lsn`、`wal_floor` = Fl2 のセグメント）の永続化 Vp1〜Vp4（**原子点**） | §5.9.3 | §5.9.3 | `CURRENT` が古い版なら旧物理状態で、出力は Garbage。新しい版なら出力は Live |
| Fl5 | 番号が新しい版の `wal_floor` より小さい WAL セグメントを S6〜S7 で消す（A8） | §5.9.0 | 削除が戻ることがある（セグメントごとに独立） | 戻ったセグメントは番号が `wal_floor` より小さいので再生の対象にならず、Rc7 で Garbage になる。どの順で戻っても同じ |

WAL のセグメントを Fl4 より前に消す経路はない（A8）。immutable は作られた順にだけ Fl4 に入る（§5.4 条件 4）。

#### 5.9.5 Compaction と Reclaim（§5.2、§5.4、§10.1）

| # | 操作 | K | P | 正本と回復 |
|---|---|---|---|---|
| Cp1 | `base_version` に対して計画し、出力番号を予約する。`requires_lsn` を決める | メモリのみ | 同左 | 旧物理状態 |
| Cp2 | 出力を S1〜S5 で公開する | §5.9.0 | §5.9.0 | 旧物理状態。入力は Live、出力は Garbage |
| Cp3 | 版の書き手での検証（入力が版に残っている。実際に除去した場合は §5.2 手順 3 の 3 条件。`requires_lsn <= flushed_lsn`。Reclaim は `gc_safe_point` が旧物理 ID の G2 の commit_ts を超えている） | メモリのみ | 同左 | 同上。`requires_lsn` を満たさなければ Flush を求めて並び直す |
| Cp4 | 新しい版を Vp1〜Vp4 で永続化する（**原子点**） | §5.9.3 | §5.9.3 | `CURRENT` が古い版なら入力が Live、新しい版なら出力が Live |
| Cp5 | 入力を参照する `Version` がすべて解放されたら、入力ファイルを S6〜S7 で消す | §5.9.0 | 削除が戻ることがある | 戻った入力は版にないので Garbage |

Cp5 は Cp4 の同期の後にしか起きない。回復の削除も、回復の版を同期した後にしか起きない（Rc7）。したがって「版は失われたが入力は消えた」状態はない。

#### 5.9.6 書き込み用の open（§5.7、差分 D1）

| # | 操作 | K | P | 正本と回復（根の規則、§3.3） |
|---|---|---|---|---|
| Op1 | 根のロックの下で、準備中の作業領域 `X.alopex.run.tmp/` を作り、親ディレクトリを同期する。中に `LOCK` を作ってロックする | 空の準備中の作業領域 | 同期の前なら、あるかないか | 完成していないので、ごみ。`X.alopex` が正本 |
| Op2 | 準備中の作業領域に `v1` と最初の WAL セグメントを S1〜S5 で公開する | §5.9.0 | §5.9.0 | 同上 |
| Op3 | `CURRENT` を Vp2〜Vp4 で書く | §5.9.3 | §5.9.3 | `CURRENT` が見えなければ、完成していないのでごみ。見えていれば完成していて、根の規則が準備中の作業領域を同期してから Op4〜Op6 を続ける。同期が成功した `CURRENT` だけが続きの根拠になる（§13.6 W30） |
| Op4 | `X.alopex` を `X.alopex.run.tmp/base.alopex` へ rename する。続きのときは、この前に準備中の作業領域を同期する | 中にある | 外か中のどちらか（前提 2）。`CURRENT` は Op3 か続きの同期で耐久化済み | 完成している。外にあれば識別を確かめて中へ移し、中にあればそのまま続ける |
| Op5 | 準備中の作業領域と親ディレクトリを同期する | 中にある | 中にある | 同上 |
| Op6 | 準備中の作業領域を `X.alopex.run/` へ rename し、親ディレクトリを同期する（**原子点**） | 作業領域 | rename の後で同期の前なら、準備中の名前か正式な名前のどちらか | 準備中の名前なら完成していて Op6 を続ける。正式な名前なら作業領域で、§5.5.1 で回復する |
| Op7 | 作業領域が正本で、隣に `closed_run_id` の一致する `X.alopex` があれば（close の Cl4〜Cl6 の途中で止まった）、回復の後に根のロックを取り直して `X.alopex` を unlink し、親ディレクトリを同期する。一致しなければ `AmbiguousRun` で何も消さない | `X.alopex` がない | 同期の前なら戻ることがある | 作業領域が正本のまま。戻った `X.alopex` は、同じ規則で再びごみになる |

#### 5.9.7 旧形式の取り込み（§5.5.2、差分 D2）

| # | 操作 | K | P | 正本と回復（根の規則、§3.3） |
|---|---|---|---|---|
| Lg1 | 旧規則で読む集合を選び、Op1〜Op2 で `v1`（選んだ集合だけを `Location::Base` か `Location::Legacy` で参照し、移す元すべての識別を持つ）と、最初のセグメント（サイドカーを選んだときは旧形式の WAL の checkpoint より後の記録を写す。SST になく WAL にだけある更新を含む）を書く | Op1〜Op2 と同じ | 同左 | 完成していないので、ごみ。旧形式がそのまま正本で、旧規則で読める |
| Lg2 | Op3 で完成させる | Op3 と同じ | 同左 | 同上、または完成 |
| Lg3 | `X.alopex`（あれば）と `X.alopex.d/` を、Op4 で中へ移す（`base.alopex`、`legacy.d/`）。続きのときは、この前に準備中の作業領域を同期する | 中にある | それぞれ外か中のどちらか（任意の一部） | 完成している。外に残ったものを、識別を確かめて中へ移す |
| Lg4 | Op5〜Op6 | Op5〜Op6 と同じ | 同左 | Op5〜Op6 と同じ |

旧形式のファイルは、どの行でも内容が変わらない。選ばなかった方の行は、どの行でも読まない。Lg3 で一方だけが中にある状態でも、根の規則は完成した準備中の作業領域を正本として続きを行い、旧規則で外の一部だけを読むことはない。

#### 5.9.8 close（§5.7、差分 D1）

| # | 操作 | K | P | 正本と回復（根の規則、§3.3） |
|---|---|---|---|---|
| Cl1 | close 中の印を付け、commit と版の新しい参照（ReadView、イテレーター、export の固定）を止め、すでにある参照がすべて外れるのを待って、V と `L = applied_lsn` を固定する | メモリのみ | 同左 | 作業領域。§5.5.1 で回復する |
| Cl2 | 作業領域の中に `close.tmp` を書く（S1〜S2） | §5.9.0 | §5.9.0 | 作業領域。`close.tmp` は Rc7 で Garbage |
| Cl3 | `close.tmp` を同期する（S3） | 同上 | 同上 | 同上。W なら close を失敗させる |
| Cl4 | 根のロックを取り、`close.tmp` を `X.alopex` へ rename する | 作業領域と `X.alopex` | 作業領域の中の `close.tmp` か、外の `X.alopex` のどちらか（前提 2） | 作業領域。外に `X.alopex` があれば `closed_run_id` が一致するので、ごみとして消す |
| Cl5 | 親ディレクトリと作業領域を同期する | 同上 | 外の `X.alopex`（耐久化済み） | 同上。W なら close を失敗させ、Cl6 へ進まない |
| Cl6 | 退役名が残っていれば消し、作業領域を `X.alopex.run.retire/` へ rename し、親ディレクトリを同期する（**原子点**）。根のロックは持ったまま | 退役名と `X.alopex` | rename の後で同期の前なら、作業領域か退役名のどちらか | 作業領域の名前なら作業領域が正本で、`X.alopex` はごみ（Op7）。退役名なら `X.alopex` が正本で、退役名はごみ。W なら close は失敗で、ハンドルは停止状態（§13.6 W27） |
| Cl7 | 根のロックの中で、退役名の中身と退役名を S6〜S7 で消し、根のロックを外す。根の規則で見つけた退役名を消すときは、先に親ディレクトリを同期する | §5.9.0 | 削除が戻ることがある。親の rename は Cl6 か先の同期で耐久化済みなので戻らない | `X.alopex` が正本。退役名と、その中に戻ったものはごみ（§13.6 W28） |
| Cl8 | DB のロックを外す（`LOCK` を閉じる）。`LOCK` は Cl7 で退役名と一緒に消えている | メモリのみ | 同左 | 作業領域の外にロックファイルは残らない |

#### 5.9.9 export（§5.7、手本 A11）

| # | 操作 | K | P | 正本と回復 |
|---|---|---|---|---|
| Ex1 | close 中なら `Closed`。宛先の親ディレクトリを開き、DB が持つディレクトリの中なら `InvalidDestination`。直列化区間で V と `L = applied_lsn` を固定し、`export_id` を決める | メモリのみ | 同左 | 元の DB は変化なし |
| Ex2 | 宛先の親ディレクトリに一時名で単一ファイルを書く（S1〜S2）。内容は V のファイルと L 以下の WAL の記録だけから作る | §5.9.0 | §5.9.0 | 元の DB は変化なし。宛先の一時名は、export の失敗として呼び出し元が消す |
| Ex3 | 一時名を同期する（S3） | 同上 | 同上 | 同上 |
| Ex4 | 宛先の親ディレクトリの根のロックを取り、宛先の 5 つの名前がないことを確かめて、`Y.alopex` へ置き換えない rename を 1 回行う（S4。ない環境では export を `Unsupported` で断る） | 宛先にある | 一時名か宛先のどちらか一方（前提 2） | 宛先は完全（Ex3 で同期済み）で、`export_id` を持つ。結果は `Unknown`。宛先の名前のどれかがあれば `DestinationExists` で失敗し、既存のものは変わらない |
| Ex5 | 宛先の親ディレクトリを同期する（S5。**原子点**）。根のロックを外す | 宛先にある | 宛先にある | `Done` を返す |
| Ex6 | 固定を外す（失敗のときも） | メモリのみ | 同左 | — |

#### 5.9.10 回復自身（§5.5.1）

| 段 | 書き込み | 途中で止まった場合 |
|---|---|---|
| Rc1〜Rc4 | なし（読むだけ。メモリの上で再生） | 同じ入力から同じ結果 |
| Rc5 | 回復の Flush の出力（同期とディレクトリの同期） | 出力は Garbage。次の回復は同じ `CURRENT` から始める |
| Rc6 | 新しい WAL セグメント m（記録のある最後のセグメント + 1。作って同期し、ディレクトリを同期。同じ名前があれば作り直す） | 次の回復は同じ `CURRENT` から始め、m を末尾より後の記録のないセグメントとして読み（長さ 0 かヘッダーの途中でも）、Rc6 で同じ番号に作り直す。末尾は変わらないので、許していた不完全な記録はそのまま許される。同期していない末尾が P で失われていれば、読む記録は前の部分になる（応答していない commit だけが違い得る。§13.6 W26） |
| Vp1〜Vp4 | 回復の版（`wal_floor` = m） | `CURRENT` が古い版なら、次の回復も同じ WAL を再生する。`CURRENT` より大きい番号の版ファイルが残っていれば、次の版の書き込みが上書きする。新しい版なら、再生済みのセグメントは `wal_floor` より小さく、再生の対象にならない。`wal_floor` の m は Rc6 で耐久化済みなので、`MissingWal` にはならない |
| Rc7 | Garbage の削除、Unknown の移動（`LOCK` は残す） | 残った Garbage は次回も Garbage。隔離は rename なので古い名前か新しい名前のどちらか |

**強制終了や書き戻しの失敗の後に、同期していない内容を読んだ場合。** K の直後は、同期していない WAL の記録も読める。W の後は、ディスクにない内容がキャッシュから読める。回復はそれを再生するが、依存するのは Rc5、Rc6、Vp1〜Vp4 で自分の書いた WAL、SST、版の同期が成功した後だけである。その後に電源断が起きて元の記録が失われても、回復の版がその内容を含んでいるので、記録より先に依存だけが残ることはない（RocksDB の回復の Flush と同じ。A6）。応答していない commit が回復で確定することはあるが、これは Tx2 で許容したものと同じである。

#### 5.9.11 並行する手順の間の割り込み

| # | 割り込み | 起きないわけ |
|---|---|---|
| Q1 | 取り込みの導入と Flush が並行する | 版の書き手は 1 つで（A3）、取り込みの版は `commit_lsn` の順に入り、Flush の `flushed_lsn <= applied_lsn` と作られた順の導入は版の書き手の中で検証する |
| Q2 | Compaction の計画の後に、古い値を含むファイルが導入される | 3 条件を版の書き手の中で検査する。何も除去しなければ検査しない（§5.2 手順 3） |
| Q3 | Reclaim と export。Reclaim の依存する世代の切り替えが WAL にしかない | Reclaim の `requires_lsn` が `flushed_lsn` を超えていれば確定しない。export は V と、V の `flushed_lsn` から L までの記録を一緒に書くので、確定した版はその依存を含む |
| Q4 | export と Flush。固定した V の `wal_floor` より後のセグメントを Flush が消す | 固定の間は、V の `wal_floor` 以上のセグメントを消さない（Ex1） |
| Q5 | close と背景の物理変更 | close は Cl1 で commit を止め、背景の作業の終わりを待ってから V を固定する。固定の後に版を変える作業は走らない |
| Q6 | 書き込み用の open と、別のプロセスの open | 根のロックの下で DB のロックを取るので、後の書き込み用の open は `Locked` になる。DB のロックの対象は `X.alopex`、なければ `X.alopex.d/` である。close の Cl4〜Cl7 も根のロックの下で行うので、close の後に開く open が close 中の作業領域や退役名と重なることはない。読み取り専用の open は作業領域を見つけると `LOCK` の共有ロックを試し、書き手がいれば `Locked`、いなければ `RecoveryRequired` を返す（§5.7） |
| Q7 | close と export | close は Cl1 で新しい ReadView・イテレーター・export の固定を断り、すでにあるものがすべて外れるのを待つ。export は close 中なら `Closed` で失敗する。どちらの順でも、export の固定より先に作業領域が消えることはない（§13.6 W31） |
| Q8 | export の宛先と、宛先での open | export は宛先の根のロックの下で 5 つの名前がないことを確かめて公開する。宛先で開いている DB があれば `DestinationExists` になる（§13.6 W32） |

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
    3. commit 記録を WAL に追記して同期する   ← ここで確定
       { commit_lsn, commit_ts, TxnKind, 書き込み集合（論理差分ログ §6.5 と要求記録を含む）,
         FileIngest[], 適用位置[] }
    4. MemTable に適用し、FileIngest があれば L1 の版の書き手が取り込みの版を永続化する（§5.3）
    5. applied_lsn を commit_lsn に進め、公開時刻 visible_ts を commit_ts に進める
  直列化区間を出て、応答する   ← 取り込みも導入の後に応答する（§5.3）
```

- **可視条件は `commit_ts <= read_ts` である。** 新しい読み手の `read_ts` は `visible_ts` 以下から取る。`visible_ts` は手順 4 がすべて終わってから進むので、適用途中の状態はどの読み手にも見えない。
- 手順 3 より前に失敗した場合、何も見えず、何も確定していない。
- **手順 3 の追記が部分的に書かれて失敗した場合、全部届いたかが分からない失敗の場合、同期が失敗した場合、または手順 4 が失敗した場合**、その commit は確定している可能性がある（§5.8 の `FsError::Partial` と `FsError::Durability`）。L2 は停止状態になり、`visible_ts` を進めず、以降の commit を受け付けない（読み取りは `visible_ts` 以下で続けられる）。再試行で成功扱いにはしない（A9）。再オープンの回復が WAL を再生し、回復の Flush と版の耐久化で状態を揃える（§5.5.1）。呼び出し元には「結果不明」を返し、要求記録（§6.4）で後から結果を確かめられるようにする。**停止状態の間は WAL に追記しない。** 壊れた末尾の後ろに次の commit を追記して応答すると、再起動時に壊れた末尾から後を切り詰めるので、応答済みの commit が消える。末尾を確立し直すのは再オープンの回復だけで、回復は壊れた記録の前までを再生し、回復の版で `wal_floor` をその先へ進め、新しいセグメントを作ってから commit を受け付ける（A6、A7、§5.5.1）。
- 二次インデックス、FTS、HNSW の確定済みの内容、カタログ、ジョブ状態、再開点、論理差分、要求記録はすべて書き込み集合に含まれる。L5 の索引登録が失敗したら commit 自体を失敗させ、表だけが見える状態は作らない。
- **範囲の読み取り。** 読み取り集合のキー範囲は、読んだ時点にあったキーだけでなく、その範囲に後から確定したすべての書き込みと競合する（phantom を防ぐ）。取り込みは取り込むキー範囲の全体を範囲の読み取りとして入れるので、並行した INSERT との順序が必ず決まる。
- **`applied_lsn`。** L2 は、手順 4 まで終わった commit の連続した最後の位置を `applied_lsn` として L1 に渡す。Flush の版は `flushed_lsn <= applied_lsn` でなければ確定しない（§5.2）。手順 3 が終わって手順 4 が終わっていない commit を、Flush が「反映済み」として扱うことはない。
- **停止状態での物理変更。** 停止状態の間は、Flush、Compaction、取り込みの導入、close、export、WAL の退役をすべて行わない。適用が途中の commit を含む MemTable をファイルに書くことも、その commit の WAL を退役させることもない。close は何も書かずに失敗を返し、作業領域をそのまま残す（§5.7 Cl1）。状態を揃えるのは再オープンの回復だけである。
- 物理変更（§5.2）はこのパイプラインを通らない。物理変更は論理内容を変えないので、可視性の判断に関わらない。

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

**順序の領域の契約。** commit パイプラインは、`commit_ts` と `commit_lsn` の採番、`visible_ts` の前進、MemTable と FIFO の Flush（§5.4 条件 4 の論証）、`gc_safe_point`、論理差分ログの `commit_ts` 順（§6.5）を、1 つの**順序の領域**の中で共有する。v0.9 では次のように決める。

- **1 つの L2 は 1 つの順序の領域である。** 領域の中では `commit_ts` が単調に増える順にだけ適用する。L2 は、直前に適用した `commit_ts` 以下の `commit_ts` を持つ適用を、外部時刻（`commit_at`）でも拒否し（`OutOfOrderApply`）、適用しない。したがって §5.4 の旧版除去の論証と、§6.5 の「ある時刻まで読んだ後に、それより前の時刻の差分が加わらない」ことは、Range の数によらず成り立つ。
- **複数の Range を 1 つの L2 に同居させる方式は、本設計では実現しない。** 同居させると、Range A の時刻 30 の後に Range B の時刻 20 が届く場合がある（Range ごとの index と `closed_ts` の条件は満たしても、領域の単調性を破る）。同居の方式は [#440](https://github.com/alopex-db/alopex/issues/440)（Multi-Raft の配置）で決める。その設計が満たすべき契約を、ここで固定する。
  1. 単調性は順序の領域ごとに保つ。領域をまたいで時刻の順を仮定する読み手（論理差分の購読、GC）は、各領域の安全な上限の最小値までしか進まない。
  2. 1 つの領域の中の適用は FIFO で、§5.4 条件 4 の前提（古い MemTable ほど小さい時刻）を保つ。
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

Changefeed（[#507](https://github.com/alopex-db/alopex/issues/507) / #508 / #441）が再生する差分は、WAL から後で作るのではなく、**commit と同じ確定点で論理差分ログに書く**。WAL は物理状態の再生のためのもので、差分の履歴の保持には使わない。

| 責務 | 層 |
|---|---|
| 1 トランザクションの差分の内容を作る（論理表、行の論理 ID、before / after、DDL） | L4（実行器の書き込みバッファから、commit 要求の時に作る） |
| 差分を commit と原子的に永続化し、commit 順に並べ、保持と回収を行う | L2（中身は解釈しない） |
| どこまで読んだかを持ち、保持を宣言する | Changefeed の所有者（§3.2） |

- **差分の正規形。** L4 は、トランザクションの中で同じ行に起きた変更を 1 件にまとめる。before は、そのトランザクションが読み取り集合に入れて読んだ確定版で、§6.1 の競合検証により commit 直前の確定版と一致する。after は最終状態である。INSERT → UPDATE → DELETE のように before も after も「なし」になる行は出さない。DDL は文の順に、行の差分とは別の種類として出す。
- **書き込み先。** L2 は差分を `__changelog__/<commit_ts>` に、commit 記録の書き込み集合の一部として書く。1 トランザクションは 1 エントリで、エントリの境界がトランザクションの境界になる。位置は `commit_ts`（とエントリ内の順序）で、commit 順に並ぶ。
- **取り込み。** 一括投入のトランザクションは、取り込むキー範囲にある既存の行を読み取り集合に入れる。L4 はその before と、取り込むファイルの行を after として差分を作る。既存の行がない範囲なら INSERT だけになる。ファイル番号とキー範囲だけから差分を推定することはしない。
- **出さないもの。** `TxnKind::Reorganization`（移行のバックフィル、旧物理 ID の回収）は差分を出さない。移行中の二重書きでは、L4 が論理行として 1 件だけ出す。Flush、Compaction、close は commit 記録を作らないので差分に現れない。
- **保持。** 差分ログは KV のデータなので、Flush・Compaction を通って SST に入り、close で単一ファイルに入る。WAL を退役させても、close しても、`changelog_floor` より新しい差分は残る。L2 は `changelog_floor` より古いエントリだけを、`changelog_gc_floor` の更新と同じ commit で削除する（§6.3）。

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
- Compaction の失敗はワーカーが記録して再試行する。版ファイルと `CURRENT` の失敗（§5.1）だけは再試行せず、停止状態にする。

### 10.3 同期 API との関係

- 移行ジョブと保守ワーカーは背景のワーカーで実行し、`flush` / `close` などの同期 API の中でバッチを実行しない。同期 API に時間枠を与えて「残り時間で次のバッチを始めるか」を判断する方式は、1 回の同期で枠を超えうるため採らない。
- `flush` は自分の MemTable の耐久化（Flush の版の永続化）だけを待つ。
- `close` は実行中のバッチを中止（トランザクションの abort）して待ち、単一ファイルを書く（§5.7 Cl1〜Cl8）。中止したバッチは次の open で再開点から続く。`close` の所要時間は、単一ファイルの書き込みと abort の時間で決まり、移行の残量には依存しない。

## 11. レビュー指摘との対応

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

## 12. 用途別最適化の配置

| 用途 | 置くレイヤー | 守る契約 |
|---|---|---|
| 点検索・小口更新（主キー配置、Bloom フィルター、ブロックキャッシュ） | L4、L1 | 同じ世代の同じ行は同じ物理キー。キャッシュは `Version` に従属 |
| 範囲走査・全件走査・降順 LIMIT | L4（`KeyAccessPlan`）、L1（マージイテレータ） | 範囲の境界計算と押し込みの可否は L4 だけが決める |
| 列検索・集計 | L1（`FileKind::ColumnSegment`）、L5 | 列セグメントは取り込みとして commit 記録で確定し、版に載る |
| 全文検索 | L5 | 行ハンドルで記録、確定済みの内容だけを共有キャッシュに置く |
| ベクトル検索（グラフ領域と連続ベクトル領域の展開） | L5、L1（`FileKind::VectorSegment`） | 同上。表に属さない HNSW は `ExternalRowId::Raw` |
| 大きなトランザクション | L1（`FileKind::Overflow`）、L2 | overflow は取り込みとして commit 記録で確定する |
| CSV・Parquet の一括投入 | L1（整列済みファイルの取り込み）、L5 | 取り込みと索引の登録を同じ commit で確定する |

運転中の一時ファイル・経路別に再配置した写しは、各レイヤーの内側で自由に使ってよい。それらは版記録にも commit 記録にも載らない限り読み手から見えず、リカバリで回収される。

## 13. 共通適合試験（実装時の受け入れゲート）

### 13.1 障害注入

- **停止点の網羅。** §5.9 の各表のすべての行について、`FaultInjectingFs` でその操作の直後に止める。K は強制終了で、P は同期していない書き込みとディレクトリ操作を、なくす・残す・途中まで残す（切れた後ろにごみを付ける）の各組み合わせで再現する。同期していないディレクトリ操作は任意の一部を残し（同じディレクトリの中でも順序を仮定しない）、ディレクトリをまたぐ rename は 1 つの操作として、まとめて残るかまとめてなくなる（前提 2、§5.9 の障害モデル）。再オープン後の内容と論理差分ログが、表の「正本と回復」の列と一致すること。
- **I/O ごとの網羅。** `FaultInjectingFs` は、公開 API ではなく内部の各システムコール（create、write、fsync、rename、mkdir、unlink、ディレクトリの fsync）の前後で止め、失敗させ、部分書き込みにする。実行した操作列を記録し、§5.9 の表の行と 1 対 1 に照合する。§5.9.0 の S1〜S7 は、それを使う各行（In2、Vp1、Fl3、Cp2、Op2 など）で別々に止める。
- **回復中の再停止（§5.9.10）。** Rc5、Rc6、回復の版の Vp1〜Vp4、Rc7 の各書き込みの後に K と P を入れ、同じ回復を続けて複数回止める。回復の版の Vp3 の rename が残る前に止めた場合は、もう一度開いた結果が応答済みの commit をすべて含み、取り込みが全件かゼロ件かであること（K の後に読めた同期していない末尾が P で失われ、前回より短い記録列になることは許す）。残った後に止めた場合は、1 回目の正常な回復と同じ結果になること。どちらでも `MissingWal` にならないこと（§13.6 W26）。
- **書き戻しの失敗（W）。** ファイルとディレクトリのすべての同期の呼び出しに W を注入する（§13.7 の `SYNC_IDS` と同じ集合）。(1) 同じ処理が再試行せず停止状態になり、応答しないこと（A9）。(2) K、再オープン、P の順で、応答済みの集合と全件かゼロ件かの判定が成り立つこと。(3) 再オープンの後に commit を続けてから P を入れても、応答済みの commit が失われないこと（回復は Rc5、Rc6、Vp1〜Vp4 で自分が書いて同期した WAL、SST、版にだけ依存する）。
- **取り込み。** 複数ファイルの一部だけを公開した後の停止（In2）、`IngestReady` の後・commit 記録の前の停止、commit 記録を追記して同期する前の停止（P では記録が残る場合と残らない場合の両方）、同期の後・版の導入の前の停止（In4 と In5 の間）。名前のディレクトリ項目だけが失われる障害を注入し、それが commit 記録の前でしか起き得ないこと。削除マーカーや範囲削除を含むファイルの取り込みが `IngestReady` の段階で拒否されること。
- **WAL の末尾と連続性（A6、A7）。** 記録のある最後のセグメントの最後の記録が途中で切れている、その後ろにヘッダーだけ・長さ 0・ヘッダーの途中のセグメントが 1 つ以上ある、の各 fixture で、切れた記録だけが捨てられて open が成功し、回復の版の `wal_floor` が記録のある最後のセグメント + 1（Rc6 のセグメント）になること。Rc6 の後で止めて開き直すことを複数回繰り返しても、切れた記録が「末尾以外の破損」にならず、新しいセグメントの番号が変わらないこと（§11.5 B2、§13.6 W26）。末尾の後ろのセグメントに記録がある、末尾以外の記録が切れている、末尾より前のセグメントのヘッダーが不完全、`wal_floor` のセグメントがない（`MissingWal`）、`wal_floor` 以上の番号に欠番がある（たとえば `wal_floor` = 2 で 3 だけ、2 が空で 3 がなく 4 に記録。`CorruptWal`）、`flushed_lsn + 1` から連続しない記録、ヘッダーの `db_uuid`・`run_id` が版と合わないセグメント、導入済みの取り込みより手前で WAL が終わる（`TailBelowIngest`）の各 fixture で、何も消さずに open が失敗すること（§5.5.1 の WAL の規則）。再生した記録がない回復の後も、版の `flushed_lsn` と `max_ingest_lsn` が前の値のままであること。
- **導入済みの取り込み。** 取り込みを導入した後に Compaction で元のファイルを置き換え、WAL の記録が残っている状態で開き直し、close し、export して、どれも元のファイルを求めずに取り込んだ行を返すこと。未導入の記録で元のファイルがなければ `IngestMissing` になること（§5.3）。
- **旧形式の選択（§5.5.2）。** `X.alopex` と `X.alopex.d/` が並ぶ fixture を、サイドカーを選ぶもの（`lsm.wal` がある）と単一ファイルを選ぶもの（ない）の両方で作り、期待値を旧規則の読み手から独立に作る。選んだ集合の行がすべて見えること（欠落の検出）と、選ばなかった方にだけある行や、選んだ方で上書き・削除された古い値が見えないこと（復活の検出）。
- **close と版の参照。** ReadView とイテレーターを開いたまま close を呼び、それらが外れるまで Cl2 へ進まないこと、close 中に新しい ReadView・イテレーター・export が `Closed` になること（§5.7 Cl1）。
- **WAL の部分書き込み。** Tx2・In4 で短い書き込みの後に I/O エラーを返し、次の要求がエラーになること、再オープン後の要求記録と応答済みの集合が一致することを確かめる（§13.6 W21）。
- **根の規則（§3.3）。** 次の状態を別々に作って開き、§3.3 の表の通りになることを確かめる。完成していない準備中の作業領域と `X.alopex`（準備中はごみ）。完成した準備中の作業領域と外の `X.alopex`（識別が合えば Op4〜Op6 を続け、合わなければ `AmbiguousRun`、どちらにもなければ `MissingBase`）。作業領域と、`closed_run_id` の一致する `X.alopex`（`X.alopex` をごみとして消す）。作業領域と、一致しない・読めない `X.alopex`（`AmbiguousRun`、何も消さない）。退役名（親を同期してから中身を消す）。v0.9 の `X.alopex` と旧形式の `X.alopex.d/` が並ぶ状態（`AmbiguousLegacy`）。どの状態でも、読み取り専用の open は何も移さず、書かず、消さないこと。作業領域か準備中の作業領域がある状態では、読み取り専用の open が何も読まずに `Locked`（書き手が `LOCK` を持っている）か `RecoveryRequired`（いない）を返すこと（§5.7）。`X.alopex.d/` だけの旧形式を書き手が開いている間に、別の書き手と読み手が `Locked` になること。回復の Rc7 の後も `LOCK` が残り、書き手がそのロックを持ち続けていること。export の宛先が DB の作業領域や旧形式のディレクトリの中なら `InvalidDestination` になること。
- **書き込み用の open と close の各停止点。** Op1〜Op7 と Cl1〜Cl8 の各行で K・P・W を入れ、再オープンの結果が表の通りになること。Op3 の後で K の後に続きを行うとき、準備中の作業領域の同期より前に Op4 の rename が起きないこと（§13.6 W30）。Cl6 の rename か親ディレクトリの同期を失敗させ、close が失敗を返し、何も消さず、ハンドルが停止状態になること（§13.6 W27）。特に、Cl4・Cl5 の後で Cl6 の前に止めた場合は作業領域が正本のままで、Cl6 の rename が親の同期の前に失われても新しい `X.alopex` は Cl5 で耐久化済みであること、Cl7 の途中で止めた場合は退役名の中身が消えても正式な名前の作業領域が戻らないこと（§11.3 H2）。
- **単体で渡せる境界。** 運転中の作業領域 `X.alopex.run/` は、書き込み用の open の間、DB の正本であり、それを写して別の DB として使うことは対応しない（§17）。close の後の `X.alopex` と export の単一ファイルは単体で開け、全件と論理差分ログが元の DB と一致すること。export の単一ファイルを元の DB の作業領域の隣に `X.alopex` の名前で置くと、`closed_run_id` が `None` なので一致せず `AmbiguousRun` になり、何も消えないこと。
- **停止状態の close。** commit の適用の途中で停止状態にし、close が何も書かずに失敗すること（Cl1）、再オープンで WAL から完全に再生されること。
- **export。** Flush されていない commit だけが残る状態で export し、返した位置 L までの全件と論理差分ログが、同じ位置の `ReadView` と一致すること（§13.6 W17）。最後の commit が取り込みの場合も同じこと。Ex1 の後に Flush・Compaction・Reclaim を確定させても、export が固定した V のファイルと WAL セグメントが消えないこと（§13.6 W24）。宛先の 5 つの名前（`Y.alopex`、`Y.alopex.run/`、`Y.alopex.run.tmp/`、`Y.alopex.run.retire/`、`Y.alopex.d/`）のどれかがある場合に、置き換えずに `DestinationExists` で失敗すること（§13.6 W32）。Ex2〜Ex5 のどこで失敗しても固定が外れること。Ex4 か Ex5 で失敗させると `Unknown { export_id }` を返し、`verify_export` が宛先の有無と `export_id` で `Done`・`NotPublished`・`DestinationExists` を返すこと。`link` と `unlink` で公開する環境で `link` の後に止め、宛先が完全で `verify_export` が `Done` を返すこと。§5.9.9 の各行で止めても、元の DB が変わらないこと。export の内容が、固定した V と L 以下の WAL の記録から独立に作った期待値と一致すること（期待値を export の手順から作らない）。
- **旧形式の取り込み。** 期待値は、旧版の読み手（v0.8.17 の公開版のバイナリ）で fixture を読んだ結果として、取り込みの手順とは独立に作る。checkpoint より後の応答済みの記録が旧形式の WAL にだけある fixture（SST にない行の挿入と、SST にある行の更新の両方）と、`X.alopex.d/` だけの fixture で、§5.9.7 Lg1〜Lg4 の各行で止めて再オープンし、旧版の読み手と全件が一致すること。旧形式のファイルの内容が、close の Cl6 まで変わらないこと。v0.8.x の各形式（§5.5.2 の表）の fixture を開き、旧版の読み手と同じ内容が読めること。判別できない fixture では、ファイルを消さずに open が失敗すること。
- **古い版を読む読み手。** 古い `Version` を保持したまま Flush と Compaction を進め、TableCache の上限を 1 にしてリーダーを追い出した後も、その読み手が入力ファイルと `base.alopex` のセクションを読めること。運転中にディレクトリを列挙して削除する経路がないこと。
- Changefeed の有効なカーソルを保持したまま、変更 → Flush → WAL の退役 → close → 単体コピー → 再開を行い、カーソル以降の差分が順序とトランザクション境界を保って得られること。差分の回収後に、回収済みの位置からの保持が `ChangelogTruncated` になること。
- **削除マーカー。** 保持（W3 a）と実際の除去（W3 b）を別の試験にする。出力が 0 件になる場合と、除去したキーが出力の範囲の外にある場合に、計画後・確定前に古い版を含むファイルが加わる順序を注入し、確定が拒否されること。
- 永続的な保持者を持つ DB を強制終了し、再オープン時に保持者の復元より前に回収が始まらないこと。`gc_safe_point` より古い `hold` と `begin_at` が拒否されること。
- ファイル記述子の上限を下げた状態で open し、成功した場合は全キーが読めること、読めない場合はエラーになること。
- **判定の分離。** 次の 3 つを独立に判定する。(1) 応答済みの commit の集合がすべて残る。(2) 結果不明の commit は、全部見えるか全く見えないかのどちらか（取り込みのファイルと行が食い違わない）。(3) 版が参照するファイルがすべて実在する。
- **前提の試験（§3.6.1）。** 対応する各ファイルシステムで、rename・create・unlink の後に親ディレクトリを同期し、電源断の後に項目が残ること（前提 1）、ディレクトリをまたぐ rename が電源断の後に古い名前か新しい名前のどちらか一方になること（前提 2）、ディレクトリの同期を失敗させた後に同じディレクトリを同期し直すと、失敗の前の操作も電源断の後に残ること（前提 3）を、電源断と I/O エラーを再現できる環境（dm-flakey、dm-dust など）で確かめる。置き換えない rename（`RENAME_NOREPLACE`、`RENAME_EXCL`）が使えることも確かめ、使えない環境では export が `Unsupported` を返すこと。前提が確かめられない環境は対応環境に含めない。
- **置き換えない rename。** `LsmFs::publish` と `rename_dir_entry` が、宛先がある場合に置き換えずに失敗すること。Linux では `renameat2(RENAME_NOREPLACE)`、macOS では `renamex_np(RENAME_EXCL)` で、それがない環境では、export は `Unsupported` を返し、DB の名前は根のロックの下で宛先がないことを確かめて行うこと（§5.8）。`replace_current` が既存の `CURRENT` を置き換え、電源断の後に古い内容か新しい内容のどちらか一方になること（前提 2）。
- **版番号。** `CURRENT` より大きい番号の版ファイルを残した状態で開き、次の版の書き込みがそれを上書きして成功すること（A1。§13.7 の `reuse_orphan_version`）。
- **ロック（§5.7）。** 実際のプロセスで、書き込み用の open 2 つと close、書き込み用の open と close と読み取り専用の open を、根のロックと DB のロックの取得の前後で止めながら走らせ、書き手が 2 つにならないこと、書き手と読み手が同時にならないこと、待ち合いで止まらないことを確かめる（§13.7 の `lock_protocol.py` を実装の試験に移す）。close の後に作業領域の外にロックファイルが残らないこと。

### 13.2 並行性

- 移行の各段階（G0→G1、G1 のバックフィル中、G1→G2、G2→G3）と、INSERT、主キー更新、DELETE、0 件の UPDATE / DELETE、UPSERT、MERGE、COPY、HNSW の upsert を並行に走らせる。各トランザクションが開始時の世代で一貫した結果を得るか、再試行できる競合になること。旧世代の読み手が、新配置の行を読まないこと。
- 長い読み取り（pin）を保持したまま Flush・Compaction・移行の回収を進め、読み取りの結果が変わらないこと。
- HNSW を変更して rollback するトランザクションと、同じインデックスを読むトランザクションを並行に走らせ、後者が未確定のラベルを見ないこと。
- 整数の最小値・最大値、DECIMAL、NULL、降順 LIMIT の範囲境界と、`KeyAccessPlan` の 3 種類を RowCodec の単体試験で確認すること。
- HTTP、Python、CLI の各公開面で、同じ行が同じ ID で往復すること。
- **差分とスナップショットの照合。** 各 commit の `CommitDelta` を、commit 前後の `ReadView` の差と照合する。一括投入の範囲に並行して INSERT・UPDATE・DELETE を行い、取り込みが範囲の読み取りの競合で再試行になるか、差分とスナップショットの差が一致すること（W9）。
- **移行の所有者。** lease を移した後に、古い所有者が新しいトランザクションを始めて所有者キーを読み直しても、`FencedOut` になること（W7）。
- **follower 読み。** `NotYetApplied`、`NotYetVisible`、`ReadTsTooOld`、`ReadTsBelowRequiredWrite`、`EpochMismatch` が、それぞれの条件でだけ返ること（W6）。`wait_applied` が `ReadView` を返さないこと。
- **版の書き手とロック順。** Flush の Fl4 で版の書き手を止めた状態で、取り込みを含まない commit が完了すること。取り込みの In5 が版の書き手を待つ間も、通常の commit と Flush が進み、相互待ちにならないこと。ロック順は「commit の直列化区間 → 版の書き手」の 1 つだけで、逆順に取る経路がないこと（A3）。
- **close と export の並行。** close の Cl1 が、進行中の Flush・Compaction・Reclaim と export の終わりを待ってから V を固定し、その後の commit と export の固定を受け付けないこと（§13.6 W31）。export の Ex1〜Ex6 の間も commit、Flush、Compaction が進み、export が固定した V のファイルと WAL セグメントだけが消えずに残ること（§13.6 W17、W24）。
- **取り込みの終わり方。** 取り込みを、commit 記録の前に競合・中止・WAL の追記の失敗で終わらせ、それぞれで `pending_outputs` から外れて出力が Garbage になること。取り込みの応答が In6 の後にだけ返ること（§5.9.11）。
- **順序の領域（r6）。** 時刻が逆順に届く 2 つの Range を 1 つの L2 に適用し、後の適用が `OutOfOrderApply` で拒否され、MemTable にも論理差分ログにも入らないこと（§6.4）。
- **依存の位置。** `requires_lsn > flushed_lsn` の Reclaim と GC Compaction の VersionEdit を版の書き手に渡すと、確定せずに Flush を求めること（§5.1、Cp3）。

### 13.3 破損検出（M1）

M1 の失敗原因は仮説の段階なので、検査の時点が違う 2 つの試験と対照を分ける。`FileMeta.crc` はフッター・メタデータ・索引ブロックの CRC で、open（§5.6）とリカバリ（§5.5.1 R3）で検査する。データブロックはブロックごとの CRC を持ち、読むときに検査する。正常な対照で読んだブロックがキャッシュに残ると、破損させた後もディスクを読まずに正常な結果を返せるので、対照と各試験は**独立したコピーを別のプロセスで、ブロックキャッシュを共有せずに**行う。

1. **open 時の検査。** コピー A の、あるファイルの索引ブロックを破損させてから開く。open が失敗し、エラーにファイル番号が含まれること。
2. **走査時の検査。** コピー B で、L1 の診断 API から固定したキーのファイル番号・データブロック・オフセットを特定し、B を閉じてそのデータブロックのバイトを破損させる。B を別のプロセスで開き（open は成功する）、キーを読む。`FaultInjectingFs` の読み取り記録と CRC 検査の計数で、(a) 対象オフセットの実際の read が起きたこと、(b) CRC エラーが返ること、(c) 走査が早期に止まって対象に到達しなかった場合は、それが到達しなかったこととして区別して報告されること、をそれぞれ確認する。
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
| ファイルの取り込み（§5.3） | 取り込み 1 回の時間（ファイル数 1、10、100 と版の大きさを変える）、版 1 回の書き込みバイト数と同期の回数、同時に走る小さな commit の p99 の遅延 | 大きいほど悪い | 取り込みは 1（1 run 1 回）、小さな commit は 10,000 回 |

- 状態を分けて測る: 新規作成、移行中、移行後 / cold、warm / 単独、並行負荷あり、長い読み取りの保持あり。
- **反復と集計。** 10 回の run は互いに独立したプロセスで、準備 3 回の後に行う。分位点（p50 / p99）は各 run の中の観測から求め、10 run の値の中央値と、ブートストラップによる 95% 信頼区間を報告する。1 run の観測数が 1,000 未満の用途では p99 を判定に使わない（保留とする）。1 run 1 回の用途は 10 run の中央値と最小・最大だけを報告する。
- **許容幅。** 退行の向きに対して、再実装の中央値が #920 の中央値から 5% 以内、判定に使える p99 は 10% 以内であり、どちらも v0.8.17 より悪くないこと。信頼区間が許容幅の境界をまたぐ場合は合格にも不合格にもせず保留とし、run を増やして測り直す。許容幅を超える用途があれば、その用途の配置（§12）を直すまで #920 をマージしない。

### 13.5 品質ゲート

- 該当モジュールを含むすべての機能構成で、MSRV と最新の安定版 Rust の両方で `cargo clippy -- -D warnings` を通す。

### 13.6 規則に対する最悪の割り込み手順

これまでのレビューの Blocker と High について、r8 の手順で考えられる最悪の実行順を時刻順に並べ、望ましくない結果が起きないことを示す。停止を含む手順は、§5.9 の表の行番号で示す。番号はレビューのスレッドが参照しているので変えない。W1〜W11 は r7 の行番号に書き直した。W12〜W24 は r6 までの自前の手順の割り込みで、r7 で手順ごと削除したものは表で行き先を示し、残る論点は W25〜W30 で示す。W31〜W34 は r7 の再レビューの指摘（§11.4）の割り込みである。

**W1 取り込みファイルの名前（Blocker）**

1. txn T が取り込みファイル F1、F2 の番号を予約する（In1）。
2. F1 を書いて同期し、最終名へ公開して親ディレクトリを同期する（In2 の S1〜S5）。F2 も同じ。
3. L1 が `IngestReady {F1, F2}` を作る（In3）。ここで初めて L2 は commit 記録を書ける。
4. commit 記録（`commit_lsn = 100`、`FileIngest {F1, F2}`）を WAL に追記して同期する（In4）。
5. 版への導入（In5）の前に電源断。
6. 再オープン: F1、F2 の名前は手順 2 の親ディレクトリの同期で耐久化済みなので存在する。Rc4 が `commit_lsn > max_ingest_lsn` を見て両方を導入し、回復の版に載せる。

変形 A: 手順 2 で F1 だけ公開した後に電源断。commit 記録がないので F1 は Garbage、F2 の一時名も Garbage。T は応答していない。
変形 B: 手順 4 の追記の後、同期の前に電源断。記録が残れば手順 6 と同じ、残らなければ F1・F2 は Garbage。どちらでも F1・F2 の名前は残っているので「記録はあるがファイルがない」状態は起きない。
変形 C: 導入の後、Compaction が F1 を G に置き換えて F1 を削除し、停止する。版の `max_ingest_lsn = 100` なので再生は何も導入しない。F1 が今ないことは判断に使わない。

**W2 単体で渡せる境界（Blocker）**

1. 書き込み用に開いている間、`X.alopex` は作業領域の中の `base.alopex` で、元の場所にはない（§3.3）。commit 101〜110 は作業領域の WAL にある。
2. 単体で渡せるのは、close の後の `X.alopex` か、export の単一ファイルだけである。close は Cl1 で commit を止めて V と L = 110 を固定し、V のファイルと 110 までの記録を新しい `X.alopex` に書き（Cl2〜Cl5）、作業領域を退役させる（Cl6）。export は同じ内容を新しい `db_uuid` で別の場所に書く。
3. 利用者が運転中の作業領域を写して使うことは対応しない（§17）。`base.alopex` だけを写して開いても、それは開いた時点の状態で、101〜110 を含まない古い DB として開く。これは開く前の `X.alopex` を写したのと同じで、誤った状態ではない。

変形: Cl4 の rename の後、Cl6 の前に電源断。作業領域が残っていれば作業領域が正本で、`closed_run_id` の一致する `X.alopex` はごみとして消す。Cl6 の rename が耐久化されていれば `X.alopex` が正本で、それは Cl5 で耐久化済みである。どちらも 110 までを含む。

**W3 削除マーカー（High）**

(a) 保持:

1. MemTable M1 に `k@30`、M2 に削除マーカー `k@50` がある（M1 が古い）。
2. 作られた順の導入の規則で、M1 の Flush（SST U）が導入されるまで、M2 の Flush（SST T）は導入されない（Fl4）。
3. Compaction の計画（基準の版 20）は入力 {T}。入力以外の U が `k` を含むので、削除マーカーは残す（§5.4 条件 2）。
4. 並行して U を含む Compaction が V を出力し、版 21 として導入する。
5. 手順 3 の Compaction はマーカーを残し、何も除去していないので、§5.2 手順 3 の 3 条件の検査を行わずに確定する。V が `k@30` を持っていても、マーカー `k@50` が出力に残るので `k` は復活しない。試験の判定条件は「削除済みの値が、保持すべきどの read_ts でも見えないこと」とする。

(b) 実際の除去:

1. 最下層の Compaction の入力が {T, U}。`gc_safe_point = 60 > 50`。
2. 古い版の源を列挙する。版の他のファイルに `k` を含み `smallest_ts <= 50` のものはない。MemTable は作られた順に M1 が先に導入済み。取り込みファイルは削除マーカーを含まず、`global_ts` はそれを確定した commit の時刻なので、`k@50` より前に確定した取り込みは版に入っていて入力の重なり検査の対象になる。WAL の再生は `commit_lsn(k@30) < commit_lsn(k@50) <= flushed_lsn` なので `k@30` を戻さない。
3. したがってマーカーと `k@30` を除去してよい。確定時の再検査（Cp3）は、この列挙が漏れた場合の安全装置で、正常なら拒否しない。

(c) 取り込みの削除マーカー: 削除マーカーを含むファイルの取り込みは In3 の `IngestReady` で拒否されるので、取り込みが「古い版より先にマーカーを置く」源になることはない。

**W4 Changefeed の再開と回収後の保持（High）**

1. カーソルが 100 で、保持者として 100 を宣言している（永続）。
2. B（110）と C（120）の差分が commit と同じ確定点で `__changelog__/` に書かれる。
3. Flush・WAL の退役・close の後、`X.alopex` を別の場所で開く。保持者を復元してから回収が始まるので、100 より新しい差分は残る。カーソル 100 から B と C が得られる。
4. 保持者が 150 まで進み、`authorize_changelog_gc` が 150 未満の差分を削除し、同じ commit で `changelog_gc_floor = 150` にする。
5. 別の Changefeed が `hold(Changefeed, 100)` を呼ぶ。比較と登録は手順 4 と同じロックで直列化されているので、`ChangelogTruncated { available_from: 150 }` を返す。所有者は 100〜150 を gap として購読者に明示する。手順 4 の前に登録できていれば、回収は 100 で止まる。

**W5 保持の解除と回復の順序（High / Medium）**

1. 分散 txn D が prepare 済みで、時刻 200 を保持している。保持の上限を超えても、D は期限では外れない。
2. 調停者が abort を永続化した後にだけ `release(D, TxnResolved)` が通る。
3. 強制終了して再オープンする。§5.5.1 の順序で、Rc7 の後に D の保持者と `gc_safe_point` を KV から復元してから、回収を始める。Rc7 が消すのは版にないファイルだけで、論理の保持とは関係しない。順序はこの 1 か所にしか書かれていない。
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

1. commit 100 が WAL に同期され、MemTable への適用の途中で失敗する。`applied_lsn` は 99 のまま。L2 は停止状態になり、`visible_ts` も進まないので、読み手は commit 100 の一部を見ない（`commit_ts <= read_ts` が偽）。
2. 並行して古い immutable MemTable の Flush が Fl4 に達する。版の書き手は L2 が停止状態なので版を変えない。停止状態の前に Fl4 を終えていた Flush は `flushed_lsn <= 99` である。
3. close は Cl1 で停止状態を見て、何も書かずに失敗する。
4. 再オープンで WAL の 99 より後を再生し、commit 100 を完全に適用する。

**W11 古い版だけが参照するファイル（High）**

1. 読み手 R が `Version` v5（ファイル F と `base.alopex` のセクションを含む）を保持する。
2. Compaction が F を G に置き換えて v6 を導入する。
3. TableCache が F のリーダーを追い出す。
4. R が F を読む。F は v5 の参照カウントが 0 でないので削除されておらず、開き直せる。`base.alopex` は運転中に消さない。運転中はディレクトリを列挙して分類しないので、F が Unknown として隔離されることはない。
5. R が v5 を解放すると、F は削除される。

**W12〜W24 の行き先。**

| # | r6 までの論点 | r7 |
|---|---|---|
| W12 | 取り込みの採用と電源断・書き戻しの失敗 | W25 で示す。回復は読んだ記録を同期して使わず、Rc5、Rc6、Vp1〜Vp4 で自分が書いて同期した WAL、SST、版にだけ依存する |
| W13 | 回復の削除と電源断 | 削除は回復の版が耐久化された後の Rc7 だけ（A5）。Rc7 の削除が P で戻っても、戻ったものは版にないので再び Garbage |
| W14 | manifest の切り替えと Flush | manifest の切り替えを削除した。版は毎回全量の版ファイルと `CURRENT` で変える（A1）ので、切り替えの途中という状態がない |
| W15 | 古い単体のコピーと新しいサイドカー | サイドカーを削除した。作業領域の隣の `X.alopex` は `closed_run_id` で判定し、合わなければ `AmbiguousRun`（W28） |
| W16 | 最後の WAL セグメントと Flush | Fl2 で新しいセグメントを耐久化してから版の `wal_floor` をそれにし（Fl4）、その後で古いセグメントを消す（Fl5、A8） |
| W17 | export の位置と再試行 | W29 で示す |
| W18 | 旧形式の取り込みと旧 WAL の末尾 | 旧形式の WAL の checkpoint より後の記録を、作業領域の最初のセグメントに写してから元を移す（Lg1）。旧形式のファイルは close の Cl6 まで変えない |
| W19 | 収束と取り込みと通常の commit | 運転中の収束と入場券を削除した。取り込みと通常の commit は同じ commit の直列化区間を通り、版の書き手は 1 つ（Q1） |
| W20 | 置き換えられない環境での収束 | 置き換えの rename を削除した。close は空いた名前への rename だけ（W27） |
| W21 | WAL の部分書き込み | 変わらない。部分書き込みの後は追記せず停止状態にし（A9）、回復は記録のある最後のセグメントの最後の記録だけを捨てる（A7） |
| W22 | 書き戻しの失敗の後の再開 | W25 で示す |
| W23 | 同じ単体コピーからの 2 つの attach | attach を削除した。運転中の作業領域を写して使うことは非目標（§17）。close 済みの `X.alopex` の複製はそれぞれ別に開け、どちらも正しい |
| W24 | Reclaim と export | W29 で示す。Reclaim の `requires_lsn` の検査（Cp3）は残す |

**W25 取り込みの版の永続化と停止、書き戻しの失敗（Blocker、§11.3 の r5-1、§11.4 の B1、M2）**

停止の位置で `CURRENT` がどちらを指すかを分ける。前提は、取り込みの commit 記録 i1 が In4 で同期済みで、版 2 が `CURRENT`、取り込みを載せる版が 3 であること。

| 停止の位置 | 再オープンの `CURRENT` | i1 の扱い | i1 は見えるか |
|---|---|---|---|
| Vp3 の前（Vp1〜Vp2 の途中を含む） | 2 | Rc4 が `commit_lsn > max_ingest_lsn` を見て導入する。残っていた `v3` は、回復の版の Vp1 が作り直して上書きする | 見える |
| Vp3 の rename の後、Vp4 の前の P で rename が失われた | 2 | 同上 | 見える |
| Vp3 の rename の後、Vp4 の前の P で rename が残った | 3 | 導入済み。Rc4 は元のファイルを求めず、通常の書き込みだけを再生する | 見える |
| Vp4 の後 | 3 | 同上 | 見える |

どの行でも `CURRENT` がない状態にはならない（置き換えの rename は前提 2 で古い内容か新しい内容のどちらか一方）。r7 は `CURRENT` の置き換えを禁じていたので、2 回目の版をそもそも書けなかった（§11.4 の B1）。モデルは 4 行を固定の手順で再生し、同じ結果になることを試験で確かめる（§13.7）。

書き戻しの失敗が重なる場合:

1. 取り込みの commit 記録 100 を WAL に追記し、同期が W で失敗する（In4）。ページはキャッシュに残り、プロセスは記録を読めるが、ディスクにはない。L2 は停止状態になり、応答しない（A9）。
2. 強制終了し、同じ OS のまま再オープンする。Rc3 はキャッシュから記録 100 を読める。
3. Rc4 が 100 を再生し、Rc5 で MemTable を SST に書いて同期し、Rc6 で新しい WAL セグメントを作って同期し、Vp1〜Vp4 で版と `CURRENT` を書いて同期する。どれもこのプロセスが書き、同期が成功したものである。
4. 電源断。WAL の記録 100 はディスクにない。しかし回復の版と、それが参照する SST・取り込みファイルは耐久化済みなので、100 は全部見える。取り込みファイルは In2 で耐久化済みで、Rc2 が実在を確かめる。
5. 手順 3 の途中（回復の版の Vp3 の rename が残る前）で電源断なら、`CURRENT` は古い版を指し、WAL にも 100 がないので、100 は全く見えない。100 は応答していないので許される。

**W26 壊れた末尾と回復の再停止（Blocker、§11.3 の H1、M7、§11.4 の H1、§11.5 の B2、H8）**

1. 版の `wal_floor = 7`。セグメント 7 に記録 101〜105、セグメント 8 に 106 と途中で切れた 107 がある。
2. Rc3 は、記録のある最後のセグメント 8 を末尾とし、その最後の 107 を捨てる。Rc4 が 101〜106 を再生する。Rc5 で回復の Flush をする。
3. Rc6 が、末尾 8 の次の番号 9 のセグメントを作って同期し、ディレクトリを同期する。ここで止まった場合、次の回復も `wal_floor = 7` から読む。セグメント 9 は末尾より後の記録のないセグメントなので許され、末尾は 8 のままで、107 はこれまでどおり捨てられる。次の Rc6 は同じ番号 9 を作り直す。
4. 同じ回復が何度止まっても、3 は変わらない。P でセグメント 9 の名前が失われても、ヘッダーの途中で切れていても、セグメント 9 だけが変わり、末尾の判定は変わらない。P で 106 が失われていれば 105 まで読む。106 は応答していないので許される。
5. Vp1〜Vp4 で、`wal_floor = 9` の版を耐久化する。壊れた 107 を持つセグメント 8 は `wal_floor` より小さいので Garbage になり、次の回復は読まない。回復の版が見えるときには、セグメント 9 は Rc6 で耐久化済みなので `MissingWal` にならない。
6. r8 は不完全な記録を「最後のセグメント」の末尾だけで許し、新しいセグメントを読んだ最大の番号 + 1 で作った。1 回目の回復が 9 を作って止まると、2 回目の回復では 107 が最後でないセグメントの記録になり、`CorruptWal` で開けなくなった（§11.5 の B2）。番号を最大 + 1 にすると、2 回目の回復が 10 を作り、P で 9 の名前だけが失われると 8 と 10 の間に欠番ができる。欠番を破損として検出する規則（§11.5 の H8）と両立させるため、番号は末尾 + 1 にし、同じ名前のセグメントは作り直す（§13.7 の `reuse_orphan_wal`）。

**W27 close の途中の停止（Blocker、§11.3 の B1、H6、H7、§11.4 の H4）**

1. Cl4 で `close.tmp` を `X.alopex` へ rename した直後に電源断。親ディレクトリを同期していないので、`X.alopex` があるかないかは不定。作業領域は正式な名前のまま残る。
2. 再オープン: 作業領域があるので作業領域が正本（§3.3）。`X.alopex` があっても、`closed_run_id` が作業領域の `run_id` と一致するので Op7 がごみとして消す。作業領域の内容は close の前と同じなので、何も失わない。
3. Cl5 の後、Cl6 の rename の後で親ディレクトリの同期の前に電源断。P で rename が失われれば手順 2 と同じ（作業領域が正本に戻り、続けて書いた commit も含めて回復する）。残れば退役名と `X.alopex` があり、`X.alopex` が正本で、それは Cl5 で名前と内容が耐久化済みである。
4. Cl6 の親ディレクトリの同期が W で失敗した場合、close は失敗を返し、何も消さず、ハンドルを停止状態にする。r7 はこれを成功として返したので、呼び出し元は close 済みと信じたまま、その後の P で作業領域が正本に戻り得た（§11.4 の H4）。
5. どの場合も、作業領域の外で置き換えの rename はない。`X.alopex` の名前は Cl4 の時点で空いている（開いている間は作業領域の中の `base.alopex` だから。根のロックの下で確かめる）。

**W28 退役名の削除（Blocker、§11.3 の H2、§11.5 の B1）**

1. Cl6 で作業領域を退役名へ rename し、親ディレクトリを同期した。根のロックは持ったまま。
2. Cl7 が退役名の中身を消している途中で電源断。中身の削除が任意の一部だけ残る（たとえば `base.alopex` と WAL セグメントの削除が戻り、ほかの削除は残る）。
3. 再オープン: 退役名は常にごみで、正本は `X.alopex`。Cl6 の rename は同期済みなので、作業領域の名前に戻ることはない。
4. 根の規則で退役名を見つけたときは、Cl6 の同期が成功したかを知らないので、先に親ディレクトリを同期して退役名を耐久化してから中身を消す。退役名が見えている（rename は済んでいる）が同期していない状態で中身を消し、その後の P で rename が戻って中身のない作業領域が現れる、という順序は起きない。
5. Cl7 は根のロックの中で走るので、次の open が同時に退役名を消すことはない。r8 は Cl7 を根のロックの外で走らせたので、前の close が止まっている間に次の世代が open と close を終え、同じ名前の退役名を作った後に、前の close がそれを消せた（§11.5 の B1、§13.7 のロックの検証）。

**W29 export と Flush・Reclaim（High、§11.3 の M1、H7、r5-6）**

1. export が Ex1 で V（`flushed_lsn = 90`、`wal_floor = 5`）と L = 100 を固定する。
2. 並行して Flush が `flushed_lsn = 100` の版を確定し、Fl5 でセグメント 5 を消そうとする。固定の間は V の `wal_floor` 以上のセグメントを消さない（Q4）。
3. 並行して Reclaim が、91〜100 の commit にある世代の切り替えに依存する VersionEdit を出す。`requires_lsn = 100 <= flushed_lsn = 100` なので確定する。export は V（Reclaim の前の版）と、WAL から読んだ 91〜100 の記録を一緒に書くので、写した単一ファイルを開くと、V に 91〜100 を再生した状態になり、Reclaim の前提と矛盾しない（Q3）。
4. Ex4 で、宛先の根のロックの下で宛先の 5 つの名前がないことを確かめ、置き換えずに rename する。どれかがあれば `DestinationExists` で失敗し、一時名を消し、Ex6 で固定を外す。export は最新の版を追いかけない。

**W30 書き込み用の open の途中の停止（High、§11.4 の B4、M2）**

1. Op3 で `CURRENT` の一時名を rename した直後に強制終了（K）。`CURRENT` は見えているが、Vp4 の同期の前なので耐久化されていない。
2. 再オープン: 準備中の作業領域は見かけ上完成している。根の規則は、まず準備中の作業領域を同期する。成功すれば `CURRENT` は耐久化され、その後で Op4〜Op6 を続ける。
3. r7 はここで同期せずに Op4 の rename を行い、Op5 で同期するとしていた。その間の P では、`CURRENT` の rename と `X.alopex` の rename が別々に残り得る（§5.9 の障害モデル）。`CURRENT` だけが失われ、`X.alopex` だけが中へ移った状態は、完成していない準備中の作業領域の中に元があり、外には何もない（`MissingBase`）。モデルはこの手順を最短の反例として示す（§13.7 の `resume_sync`）。
4. 停止の位置ごとの結果。Op3 の `CURRENT` の rename の前、または P でそれが失われた場合は、準備中の作業領域は完成していないのでごみで、`X.alopex` が正本のまま。rename が残った場合と Op3 の Vp4 の後は、完成していて続きを行う。外の `X.alopex` は、大きさとチェックサムを `v1` の記録と照合してから中へ移す。照合が合わなければ `AmbiguousRun` で何も移さない。
5. Op6 の rename の後で親の同期の前に電源断なら、準備中の名前か正式な名前のどちらか。準備中の名前なら手順 2 と同じで、正式な名前なら作業領域が正本。

**W31 close と export（High、§11.4 の H6）**

1. export が Ex1 で V と L を固定し、Ex2 で書いている。
2. close の Cl1 が close 中の印を付ける。新しい export の固定は `Closed` で断る。close は進行中の export の終わりを待つ。
3. export が Ex6 で固定を外した後、close が V を固定して Cl2 へ進む。export が固定したファイルと WAL セグメントは、export が書き終えるまで作業領域にある。
4. 逆の順（close の Cl1 が先）なら、export は Ex1 で `Closed` を返し、何も書かない。r7 の close は export を待たずに Cl6〜Cl7 へ進めたので、export が読んでいる作業領域を消し得た。

**W32 export の宛先に開いている DB がある（High、§11.4 の H5）**

1. 別の DB `Y` が書き込み用に開かれていて、`Y.alopex.run/` がある（`Y.alopex` は中へ移してあるので外にない）。
2. `X` の export が宛先 `Y.alopex` を指定する。Ex4 は宛先の親ディレクトリの根のロックを取り、5 つの名前を調べ、`Y.alopex.run/` があるので `DestinationExists` で失敗する。
3. r7 は `Y.alopex` だけを見たので、`Y.alopex` を書けた。その後 `Y` を開くと、作業領域の隣に `closed_run_id` の合わない `Y.alopex` があり、`AmbiguousRun` で開けなくなった。

**W33 版の番号と、残った版ファイル（Blocker、§11.4 の B2）**

1. `CURRENT` は版 7。Flush が Vp1 で `v8` を書いた後、Vp3 の前に止まる。
2. 再オープン: `CURRENT` は 7。`v8` は残っているが、どの `CURRENT` からも指されていない。
3. 回復の版の番号は `CURRENT` の番号 + 1 = 8 で、Vp1 が `v8` を作り直して上書きする（lsm-tree の `persist_version` と同じ。A1）。
4. r7 は版ファイルを置き換えない公開（S1〜S5）で書いたので、`v8` があると回復の版を書けず、以後の open がすべて失敗した。

**W34 ロックファイルの削除（Blocker、§11.4 の B3）**

1. r7 の方式: 書き手 A が `X.alopex.lock` をロックして開いている。A の close がロックを外し、ロックファイルを unlink する直前に、書き手 B が同じファイルを開いてロックを待つ。
2. A が unlink し、B がロックを取る（unlink された古いファイルに対して）。書き手 C が新しい `X.alopex.lock` を作ってロックを取る。B と C が両方とも書き手になる。
3. r8 の方式: ロックファイルは作業領域の中の `LOCK` で、消すのは作業領域が退役名へ移った後（Cl7）だけである。根の名前を調べて動かす間は親ディレクトリの根のロックを持つ。close の後に開く書き手は、`X.alopex` のロックを根のロックの下で取る。
4. 実際の `flock` で 3 つのプロセスのすべての実行順を試し、r8 の方式では書き手が 2 つにならず、r7 の方式では手順 2 の順で 2 つになることを確かめた（§13.7）。

### 13.7 小さな状態モデルによる検証（付録）

r7 から回復と版の扱いを手本（§3.6.1 の A1〜A13）からそのまま採るので、モデルが確かめるのは、本書が手本に足した部分と、手本との継ぎ目だけである。すなわち、差分 D1〜D3（§3.6.2）と根の規則（§3.3）が、強制終了・電源断・書き戻しの失敗を含むすべての実行順で成り立つことを、小さな状態モデルの網羅探索で確かめた。r8 は、r7 で写し損ねた手本の手順（`CURRENT` の置き換え、版番号、新しい WAL と回復の版の順序、導入済みの取り込み）もモデルに入れた。r9 は、応答の前に確定した変更と旧形式の選択を不変条件にし、W をすべての同期に入れ、WAL の末尾と番号の規則を作った状態で試験する。モデルは実装ではなく、本書の手順を数個のファイルと記録に縮めたものである。レビューする人も同じものを実行できるよう、この PR に含める。

- モデル: [`scripts/verification/storage_boundaries_model.py`](../scripts/verification/storage_boundaries_model.py)（Python 3 の標準ライブラリだけを使う）
- 試験: [`scripts/verification/test_storage_boundaries_model.py`](../scripts/verification/test_storage_boundaries_model.py)
- ロックの試験: [`scripts/verification/lock_protocol.py`](../scripts/verification/lock_protocol.py) と [`scripts/verification/test_lock_protocol.py`](../scripts/verification/test_lock_protocol.py)（Linux の実際の `flock` を使う）
- 実行: `python3 -B scripts/verification/storage_boundaries_model.py`（全シナリオの結果と、規則を 1 つ外したときの反例を表示する。シナリオ名を引数に渡すとそれだけを実行する。全体で数分）、`python3 -B scripts/verification/lock_protocol.py`（数分）、または `cd scripts/verification && python3 -B -m unittest -v test_storage_boundaries_model test_lock_protocol`（15 分ほど）。CI（公開面の検査のワークフロー）でも同じ試験を実行する。

**障害モデル（§5.9 の K・P・W と前提 1〜3）。** 各ファイルは、プロセスが読む内容と、電源断の後に残る内容を別に持つ。fsync はファイルの内容を耐久化するが、名前は耐久化しない。ディレクトリ操作（作成、rename、置き換えの rename、unlink）はすぐに見え、触れるディレクトリをすべて同期したときに耐久化される（前提 1）。K はプロセスだけを失う。P は、耐久化された状態に加えて、まだ耐久化されていないディレクトリ操作の**任意の部分集合**を残す（同じディレクトリの中の操作どうしでも順序を仮定しない。2 つのディレクトリにまたがる rename は 1 つの操作として、丸ごと残るか丸ごと消える。前提 2）。各ファイルについては、耐久化された内容と現在の内容の間の任意の状態を残す（WAL は記録の任意の前半、その他のファイルは壊れた内容も含む）。W は**すべての同期の呼び出し**（ファイルとディレクトリ。注入点の一覧はモデルの `SYNC_IDS`）に入る。ファイルの W は、未耐久の内容をキャッシュに残したまま clean にし、以後の fsync は何もせずに成功する。ディレクトリの W は、操作を未確定のまま残し、後で同じディレクトリの同期が成功すれば耐久化する（前提 3）。どちらの W でも、その手順は止まる（A9）。

**探索するもの。** 書き込み用の open（Op1〜Op7）、旧形式の取り込み（Lg1〜Lg4）、回復（Rc5、Rc6、回復の版の Vp1〜Vp4、Rc7）、commit（Tx2、Tx3）、取り込み（In2、In4、版の Vp1〜Vp4、In6）、Compaction（Cp2、版の Vp1〜Vp4、Cp5）、close（Cl1〜Cl8）、export（Ex1〜Ex6）を並行に動かし、すべての実行順と、各遷移の後の K・P・W（シナリオごとの回数まで）を幅優先で網羅する。停止の後は根の規則（§3.3）で正本を決め、作業領域が正本なら回復を行う。回復の Rc3〜Rc4（WAL の規則を含む）は読むだけなので 1 段にまとめ、書く段はそれぞれ遷移にする。根の規則の後片付け（準備中の作業領域、退役名、Op7）の各書き込みの後にも停止を入れる。読み取り専用の open は、停止の後に別のプロセスとして走らせる。反例は最短の手順として、§5.9 の行の番号で表示する（`Tx3!W` は Tx3 のファイルの同期の W、`Cl6!W.parent` は Cl6 の親ディレクトリの同期の W）。

**不変条件。** それぞれを別の関数で検査し、それだけを壊す負の対照を試験に置く。期待値は、どれも手順の出力からではなく、応答と同期の記録（モデルの ghost）とシナリオの初期データから作る。

| 名前 | 内容 |
|---|---|
| `acked_visible` | 応答した commit と取り込みはすべて見える |
| `durable_visible` | WAL の同期が成功した記録（そのファイルが失われていないもの）の行は、応答の前に止まったものも含めて、回復の後と close した `X.alopex` で見える（応答前に確定した変更。§11.5 の H7） |
| `record_atomic` | 1 つの WAL の記録（取り込みの記録とその通常の更新を含む）の行は、全部見えるか 1 つも見えない |
| `unselected_absent` | 旧形式の取り込みで、旧規則が選ばなかった方にだけある行は見えない（§5.5.2。§11.5 の H9） |
| `ingest_complete` | 取り込みの commit 記録が、ないファイルを指さない |
| `recovery_succeeds` | 規則どおりに作られた状態から、open が失敗しない（`MissingBase`、`AmbiguousRun`、`NoDatabase`、`NoCurrent`、`MissingWal`、`CorruptWal`、`MissingFile`、`VersionNameTaken` など） |
| `close_leaves_x` | close が成功したら、親ディレクトリには `X.alopex`（と export の名前）だけがあり、`X.alopex` は応答した行をすべて含む |
| `close_final` | close が成功を返した後、どの停止の後も作業領域が正本に戻らない |
| `export_complete` | export が `Done` を返したなら、宛先は `export_id` を持ち、宛先の行は固定の時点に見えていた行と**等しい**（足りない行も余分な行もない）。期待値は固定の時点のメモリの状態から独立に作り、export の出力から作らない |
| `export_reads_pinned` | export は、固定した作業領域の内容を最後まで読める |
| `dest_single_root` | export の宛先の親ディレクトリに、正本が 2 つ（作業領域と `X.alopex` など）並ばない |
| `ro_observed_durable` | 読み取り専用の open が返した行は、その後のどの停止と回復の後にも残る |

`durable_visible`、`record_atomic`、`unselected_absent` は、open が終わった状態と、close した `X.alopex` の両方で検査する。

**結果（r9 の規則、コミット時点で実行）。**

| シナリオ | 確かめるもの | 停止の種類 | 状態数と結果 |
|---|---|---|---|
| open-close | D1。Op1〜Op7、回復、Cl1〜Cl8 と根の規則 | K・P 2 回 | 10419、反例なし |
| close-reopen | D1。close が書いた `X.alopex` を、もう一度 open して close する | K・P 1 回 | 2798、反例なし |
| legacy | D2。v0.8 の `X.alopex` と、WAL を持つ `X.alopex.d/`（サイドカーを選ぶ。WAL にだけある行を含む）の取り込み（Lg1〜Lg4）と close。`X.alopex` にだけある行は見えてはならない | K・P 2 回、W 1 回 | 80910、反例なし |
| legacy-x | D2。v0.8 の `X.alopex` と、WAL を持たない `X.alopex.d/`（単一ファイルを選ぶ）。`X.alopex.d/` にだけある行は見えてはならない | K・P 2 回 | 15630、反例なし |
| legacy-d-only | D2。`X.alopex.d/` だけの旧形式 | K・P 2 回 | 15812、反例なし |
| ingest | D3。取り込みのファイルを WAL の記録より先に耐久化し、版に導入してから応答する（In2〜In6）。取り込みの記録は通常の更新も持つ。その後の close | K・P 2 回、W 1 回 | 46689、反例なし |
| ingest-compact | D3。導入済みの取り込みのファイルを Compaction が置き換えた後の停止と回復 | K・P 1 回、W 1 回 | 1903、反例なし |
| export | A11 を D1 の単一ファイルで使う（Ex1〜Ex6）。commit と close と並行 | K・P 1 回、W 1 回 | 12255、反例なし |
| export-busy | 宛先に開いている DB（`Y.alopex.run/`）がある export | K・P 1 回 | 543、反例なし |
| wbfail | A9。書き戻しの失敗、読み取り専用の open、再起動、その後の 2 つの commit と close | K・P 2 回、W 1 回 | 49670、反例なし |

**規則を 1 つ外したときの反例（最短）。** 20 個の規則のどれも、外すとモデルが反例を見つける。これは、各規則が防ぐ失敗をモデルが検出できること（検出力）を示すもので、規則がそれ以外の方法では置き換えられないこと（必要性）までは示さない。

| 外す規則（モデルの名前） | 本書の行 | シナリオ | 破れる不変条件 | 反例 |
|---|---|---|---|---|
| `ready_before_move` | Op3（`CURRENT` を耐久化してから Op4） | open-close | `recovery_succeeds` | Op3 の `CURRENT` を同期せずに Op4 で `X.alopex` を中へ移す → P で `CURRENT` の rename だけが失われる → 準備中の作業領域は完成しておらず、外に `X.alopex` もない（`MissingBase`、281 状態） |
| `resume_sync` | Op4（続きでは、準備中の作業領域を同期してから元を移す） | open-close | `recovery_succeeds` | Op3 の rename の後に K → 続きが同期せずに Op4 → P で `CURRENT` の rename だけが失われる（`MissingBase`、214 状態。§13.6 W30） |
| `atomic_current_replace` | Vp3（`CURRENT` を置き換えの rename で書き換える） | open-close | `recovery_succeeds` | 置き換えの代わりに、古い `CURRENT` を消してから rename する → その間に K（`NoCurrent`、1215 状態。§11.4 の B1） |
| `reuse_orphan_version` | Vp1（`CURRENT` の番号 + 1 の版ファイルを作り直す） | open-close | `recovery_succeeds` | 回復の版の Vp1 の後に K → 次の回復が同じ番号の版ファイルを書けない（`VersionNameTaken`、1326 状態。§13.6 W33） |
| `wal_before_version` | Rc6（新しい WAL を回復の版より先に耐久化する） | open-close | `recovery_succeeds` | 回復の版を先に書き、Vp3 の後に K → 版の `wal_floor` のセグメントがない（`MissingWal`、1012 状態。§13.6 W26） |
| `reuse_orphan_wal` | Rc6（新しい WAL は記録のある最後のセグメント + 1 で、同じ名前は作り直す） | open-close | `recovery_succeeds` | 番号を最大 + 1 にする → Rc6 の後に K → 次の回復が 3 を作る → P で 2 の名前だけが失われる（`CorruptWal` の欠番、923 状態。§13.6 W26、§11.5 の B2、H8） |
| `x_durable_first` | Cl5（`X.alopex` を耐久化してから Cl6） | open-close | `recovery_succeeds` | Cl5 を飛ばして Cl6〜Cl7 → P → Cl4 の rename が戻り、作業領域は消えている（`NoDatabase`、3460 状態） |
| `retire_durable_first` | Cl7（見つけた退役名は、先に親ディレクトリを同期してから消す） | open-close | `recovery_succeeds` | Cl6 の rename の後、同期の前に K → open が退役名の中身を消す → P → Cl6 の rename が戻り、空の作業領域が正本になる（`NoCurrent`、3456 状態） |
| `sync_before_publish` | Cl3（`close.tmp` を同期してから Cl4） | open-close | `recovery_succeeds` | Cl3 を飛ばして Cl4 → P → 作業領域の隣に壊れた `X.alopex`（`AmbiguousRun`、2364 状態） |
| `legacy_wal_copied` | Lg1（選んだサイドカーの WAL の記録を最初のセグメントに写す） | legacy | `acked_visible` | WAL にだけある行が取り込みで失われる（5119 状態。§11.4 の H9） |
| `ingest_durable_first` | In2（ファイルの名前を耐久化してから In4） | ingest | `ingest_complete` | In2 で作業領域を同期せずに In4 → P → 記録は残り、ファイルの名前が消える（6458 状態） |
| `installed_skips_file` | Rc4（導入済みの取り込みは元のファイルを求めない） | ingest-compact | `recovery_succeeds` | 導入の後に Compaction が元のファイルを消す → K → 回復が元のファイルを求める（`MissingFile`、1747 状態。§11.4 の H7） |
| `ingest_record_whole` | Rc4（取り込みの記録の通常の更新も再生する） | ingest | `record_atomic` | In4 の後、導入の前に K → 回復が取り込みの行だけを入れ、同じ記録の通常の更新を落とす（13960 状態。§11.5 の H7。レビューが追加で試した欠落） |
| `export_sync` | Ex3（一時名を同期してから Ex4〜Ex5） | export | `export_complete` | Ex3 を飛ばして Ex4・Ex5 で `Done` を返す → P → 宛先が空（1125 状態） |
| `export_bounded` | Ex2（V と L 以下の WAL の記録だけから作る） | export | `export_complete` | Ex1 の後の commit が宛先に入る（1317 状態。§11.4 の H10、§11.5 の H10） |
| `close_waits_pins` | Cl1（版の参照が外れるのを待つ） | export | `export_reads_pinned` | close が export の固定を追い越して作業領域を退役させる（2807 状態。§13.6 W31） |
| `dest_roots_checked` | Ex4（宛先の 5 つの名前を確かめる） | export-busy | `dest_single_root` | `Y.alopex.run/` の隣に `Y.alopex` を公開する（360 状態。§13.6 W32） |
| `cl6_failure_fails` | Cl6（親ディレクトリの同期の失敗は close の失敗） | wbfail | `close_final` | Cl6 の親の同期が W → 成功を返す → P で Cl6 の rename が戻る（14702 状態。§13.6 W27） |
| `poison` | Tx3（W の後は何も応答しない、A9） | wbfail | `acked_visible` | Tx3 の同期が W（その要求には応答しない）→ 停止状態にせず次の commit を受け、その同期は成功して応答する → P → 応答した 2 つ目の commit が見えない。失敗したページは後の同期で書かれないので、2 つ目の記録も失われる（19038 状態。§11.5 の M7） |
| `ro_refuses_run` | §5.7（読み取り専用の open は作業領域を読まない） | wbfail | `ro_observed_durable` | Tx2 の後に K → 読み取り専用の open が同期していない行を返す → P → 次の回復にその行がない（16888 状態。§11.4 の H3） |

旧形式の選択（§5.5.2）は規則として外せる形にしていない。選ばなかった方の行を読む誤りは、作った状態に対する `unselected_absent` の負の対照と、`legacy` と `legacy-x` の 2 方向のシナリオで検出する（§13.1 の試験と同じ考え方）。

**ロックの検証。** `lock_protocol.py` は、書き込み用の open、close、読み取り専用の open を、ロックの取得と名前の操作の 1 つずつで止まる手順にし、一時ディレクトリの上で実際の `flock` と rename を使って、すべての実行順を深さ優先で試す。各時点で、書き手が 2 ついないこと、書き手と読み手が同時にいないこと、close が自分の作っていない退役名を消さないこと、回復が `LOCK` を消さないこと、どの手順も先へ進めない状態（待ち合い）がないことを確かめる。確かめるのはロックと名前の手順だけで、ファイルの内容、停止、電源断は上の状態モデルが扱う（§11.5 の M4）。

| 組み合わせ | 始めの状態 | r9 の方式 |
|---|---|---|
| 書き手 A の close と、書き手 B（open と close）と、書き手 C の open | A が開いている | 5342 通り、違反なし |
| 書き手 A の close と、書き手 B（open と close）と、読み手 R の open | A が開いている | 4318 通り、違反なし |
| 書き手 B（open と close）と、書き手 C の open と、読み手 R の open | close 済みの `X.alopex` | 31140 通り、違反なし |
| 書き手 K（open の後、Cl4 で強制終了）と、書き手 B（回復と close）と、読み手 R の open | close 済みの `X.alopex` | 70170 通り、違反なし |
| 書き手 B（open と close）と、書き手 C の open と、読み手 R の open | `X.alopex.d/` だけの旧形式 | 31140 通り、違反なし |

負の対照も同じ探索で走らせる。r8 の方式（Cl7 を根のロックの外で行う）では、A の Cl6 の後に B が open と close を終えて同じ名前の退役名を作り、A の Cl7 がそれを消す（§11.5 の B1、§13.6 W28）。r7 の方式（親ディレクトリのロックファイルを close で消す）では、B と C が両方とも書き手になる（§13.6 W34）。

**§5.9 の行と検証の種類の対応。** モデルの遷移の名前は §5.9 の行の番号と同じである（モデルの `STEP_IDS`）。試験は、モデルの行がすべて §5.9 の表の行であること、各行の直後に K と P が少なくとも 1 回注入されること、探索で W が実際に入った同期の呼び出しの集合が `SYNC_IDS`（41 か所。行とファイルかディレクトリかの組）と等しいことを確かめる。§13.6 の W25（版の永続化の 4 つの停止位置）、W26（回復の再停止。切れた末尾の記録を持つ WAL で複数回止める）、W27（Cl4 の後と、Cl6 の rename と同期の間の停止）、W28（退役名の削除。`base.alopex` と WAL の削除だけが戻る P）、W30（Op3 の途中の停止）、W31（close と export の両方の順）と、Ex4 の rename の後の P の 2 通り（宛先だけか一時名だけ）は、決まった手順として再生して確かめる。再生では、P で残るディレクトリ操作の部分集合を手順の中で指定できる。WAL の規則（§5.5.1。`wal_floor` のセグメントの欠落、欠番、末尾の後ろの記録、末尾以外の切れた記録、再生する記録がない回復の後の値）、旧形式の選択（§5.5.2）と読み取り専用の open は、作った状態から直接確かめる。

| §5.9 の表 | モデルで実行 | 手本の不変条件として表で確認（実装時に注入） |
|---|---|---|
| 5.9.0 共通の手順 | S1〜S5 を、Op2、In2、Cl2〜Cl3、Ex2〜Ex5 の中で縮めて実行 | S6、S7（A5） |
| 5.9.1 論理 commit | `Tx2`、`Tx3` | Tx1、Tx4、Tx5 |
| 5.9.2 取り込み | `In2`、`In4`、In5（版の `Vp1`〜`Vp4`）、`In6` | In1、In3（A10） |
| 5.9.3 版の永続化 | `Vp1`〜`Vp4`（Op3、取り込み、Compaction、回復の版） | Vp5（A5） |
| 5.9.4 Flush | — | Fl1〜Fl5（A3、A6） |
| 5.9.5 Compaction と Reclaim | `Cp2`、Cp4（版の `Vp1`〜`Vp4`）、`Cp5` | Cp1、Cp3（A5、`requires_lsn` は Cp3） |
| 5.9.6 書き込み用の open | `Op1`〜`Op7` | — |
| 5.9.7 旧形式の取り込み | `Lg1`〜`Lg4` | — |
| 5.9.8 close | `Cl1`〜`Cl8` | — |
| 5.9.9 export | `Ex1`〜`Ex6` | — |
| 5.9.10 回復自身 | `Rc5`、`Rc6`、回復の版の `Vp1`〜`Vp4`、`Rc7`。Rc3〜Rc4 は 1 段 | Rc1、Rc2 |
| 5.9.11 割り込み | Q5 のうち、close が commit と取り込みの終わりを待つところ。Q6 と Q7（ロックの検証と export のシナリオ）、Q8 | Q1〜Q4、Q5 の背景の作業 |

**モデルに入れていないもの。** 作業領域の中の手本の手順のうち、Flush、Reclaim、WAL セグメントの切り替えと退役、follower read、削除マーカーは入れていない。これらは手本の不変条件として §3.6.1 の参照先と §5.9 の表で確かめ、実装では §13.1 と §13.2 の試験で注入する。WAL の記録の途中の断片は手本 A7 の扱いなので、モデルは記録の単位で前半を残し、断片は実装で §13.1 の「WAL の部分書き込み」として注入する。モデルは本書の規則を確かめるためのもので、実装の正しさを示すものではない。

## 14. 決定事項

| # | 論点 | 決定 | 理由 |
|---|---|---|---|
| 1 | 確定点 | 論理変更は L2 の commit 記録、物理変更は L1 の版記録。物理変更は論理内容を変えない | r1 は両方が可視性を決めており、取り込みや索引の途中状態が見えた。RocksDB の `IngestExternalFile` は MANIFEST の確定（LogAndApply）の後に seqno を公開するので、取り込みの確定点を WAL に置く本設計とは順序が違う。本設計の順序で回復できることは §5.9.2 と §13.6 W1 で示す |
| 2 | 版記録 | 版を変えるたびに全量の版ファイル `v<id>`（`CURRENT` の番号 + 1。残骸は上書き）を書き、`CURRENT`（版の番号とチェックサム）を一時名で書いて、既存の `CURRENT` を rename で置き換える（A1、A2） | lsm-tree と同じ。r6 までの追記列の manifest と切り替えは、切り替えの途中の状態と、写す全量の定義を要した（r4〜r6 の指摘）。全量の版ファイルなら途中の状態がなく、版ごとの同期回数（4 回）は版の変更が Flush と Compaction のたびだけなので問題にならない |
| 3 | 単一ファイルと運転中の形 | 運転中は作業領域（ディレクトリ形式の DB）だけを正本にし、close で単一ファイルを書き、open で単一ファイルを作業領域の中へ移す（差分 D1、§3.3） | 運転中に単一ファイルへ収束すると、単一ファイルとサイドカーの 2 つの根を比べる規則が要り、r4〜r6 の指摘の多くはそこから出た。close の書き込みは v0.8.8 からの close の収束と同じ量（§5.7）。セクション置換型の Compaction と、close で既存の単一ファイルに追記する方式は範囲外とする（§17） |
| 4 | 行配置の移行方式 | 新しい物理 ID + 段階をスキーマ世代として commit + バックフィル + `gc_safe_point` 後の回収 | TiDB の物理 ID と DDL reorg、F1 の中間状態と同じ。同じ物理キー空間での付け替えは旧世代の読み手と衝突する |
| 5 | スキーマ世代の検証 | 表ごとの世代キーを、依存した表について読み取り集合に入れる | 検証と commit が同じ直列化区間になり、0 件更新も検証できる。別の検証フックを持たずに済む |
| 6 | 保持 | `RetentionRegistry` に保持者を登録し、L2 が保持の対象ごとの下限（`mvcc_floor`、`changelog_floor`）と `gc_safe_point` を一か所で計算する | v0.9 の Changefeed、分散トランザクション、Range 複製が同じ仕組みに載る。読み手がいないときに下限が現在時刻まで進んで履歴を失うことがない |
| 7 | ファイル操作境界 | L1 内部の `LsmFs` trait が名前の耐久化まで保証する | 本番と故障注入で同じコードを通せる。現行コードにはファイル操作の抽象がないため新設する |
| 8 | 互換の対象 | 公開版（v0.8.17 以前）の形式だけ。#920 の未公開ブランチが書いた `int_pk` / `int_pk_migrating` は対象外 | 互換の約束は公開版で保存したデータに対するもの。未公開ブランチの形式を残すと、旧配置と同じ物理キー空間での付け替えが再び必要になる |
| 9 | カタログ解決のコスト | 世代をキーにした共有キャッシュ + `SchemaSnapshot` は表ごとに初回だけ解決 | キャッシュに当たれば追加コストは世代の比較 1 回、という見込みは仮説で、§13.4 の三者比較で確認する |
| 10 | 同期 API と移行 | 移行と保守は背景ワーカー。同期 API は時間枠でバッチを実行しない | 1 回の同期 I/O で枠を超えうるため、枠では最大時間を保証できない |
| 11 | 削除と退役 | 消せるものごとに「まだ要る」と表明する持ち主を列挙し、すべての表明が外れたときだけ消す。リカバリは再生の後にだけ消す | r2 の Blocker はすべて、持ち主の同意なしに消したことから出た。RocksDB の obsolete file の判定と `min_log_number_to_keep`、Pebble の WAL の回収と同じ形 |
| 12 | 正本の判定 | 名前で決める。作業領域があれば作業領域、なければ `X.alopex`。中身は、隣に `X.alopex` がある場合の `closed_run_id` と、完成した準備中の作業領域の元の識別だけを見る（§3.3）。根の名前は根のロック（親ディレクトリの `flock`）の下でだけ調べて動かす | 通番や利用状態の比較は、比べる値を書く手順の途中の停止で崩れた（r5、r6）。名前の rename は前提 2 で原子的なので、名前だけで決めれば途中の状態が 2 つの候補にならない |
| 13 | 差分の履歴 | 論理差分ログを commit と同じ確定点で KV に書き、Changefeed の保持者で回収を止める | WAL に依存すると、WAL の退役や close で再開に必要な履歴が失われる。KV にあればコンテナに入る |
| 14 | 保持の解除 | 保持者の種別ごとに解除できる者と証拠を決め、`gc_safe_point` は永続化して単調にする | Changefeed の gap と、分散 txn の解決は意味が違う。下限が過去に戻ると回収済みの版を読もうとする |
| 15 | 可視性の公開 | `commit_ts <= read_ts`、`visible_ts` は適用の後に進め、結果不明なら停止して再生で揃える | 同期後の適用失敗で部分状態を見せないため |
| 16 | 原子単位と停止点 | 変更ごとに確定する記録を 1 つに決め（§3.5）、ファイルを変える全手順を 1 操作ずつ停止点として表にする（§5.9）。手順は手本の手順を採り、手本と違う 3 か所（D1〜D3）だけを自分で書く | r1〜r6 の指摘は、自分で組み立てた手順の停止点から出ていた。手本の手順は実運用で同じ停止点を経ている。r7 の指摘の Blocker 4 件のうち 3 件は、手本を写し損ねたところ（`CURRENT` の置き換え、版番号、ロックファイル）から出たので、r8 は手本の行を引用元と 1 行ずつ照らし合わせた（§3.6.1） |
| 17 | 単体で渡せる境界 | 単体で渡せるのは close の後の `X.alopex` と export の単一ファイルだけ。運転中の作業領域を写して使うことは対応しない（§17） | 運転中の状態を単体で開けるようにするには、利用状態と由来の証拠が要り、r5・r6 の Blocker はそこから出た。v0.8 の公開版も、運転中のファイルの写しを対応する使い方にしていない |
| 18 | 運転中の回収 | 版の参照カウントだけで判断し、ディレクトリの列挙による分類は回復でだけ行う（Rc7）。`base.alopex` と `legacy.d/` は運転中に消さない | 運転中の分類は、古い `Version` だけが参照するファイルを誤って未知とみなす。RocksDB の obsolete file、Pebble の zombie から obsolete への遷移と同じ |
| 19 | 版の書き手（A3） | 版を変える操作は 1 つの書き手が 1 つずつ、直前の版に対して前提を検証してから反映する。ロック順は「commit の直列化区間 → 版の書き手」だけ | Pebble の `logLock`、RocksDB の `LogAndApply` の書き手の列と同じ。r6 までの入場券と収束の順序は、手順ごと削除した |
| 20 | 依存の前の耐久化 | 記録を根拠に別の永続状態を変える前に、その記録と名前を耐久化する。耐久化は「このプロセスが書き、その同期が成功した」ことでだけ作る。同期の失敗は致命で再試行しない（A9）。回復は読んだ WAL を書き換えず、回復の Flush（Rc5）、新しい WAL（Rc6）、回復の版（Vp1〜Vp4）をこの順に自分で書いて同期してから依存する（A6） | r4〜r6 の Blocker は、読めた記録を耐久化を確かめずに根拠にしたことから出た。RocksDB の回復の Flush がこの形で、WAL の写しや封印は要らない |
| 21 | 規則の検証 | 差分 D1〜D3、根の規則、手本との継ぎ目（`CURRENT` の置き換え、版番号、WAL と版の順序、導入済みの取り込み）を、小さな状態モデルの網羅探索で確かめ、モデルをこの PR に含めて CI で実行する。電源断は同期していないディレクトリ操作の任意の部分集合を残し、書き戻しの失敗はすべての同期の呼び出しに入れる。応答前に確定した変更（同期が成功した記録、記録の全部か無し、選ばなかった旧形式の行）も不変条件にする。規則を 1 つ外すと対応する反例が出ること（検出力）、不変条件ごとの負の対照、固定の実行順の再生、行と障害の組の到達を試験にする。ロックは実際の `flock` ですべての実行順を試す | 手本の中の手順は手本の実運用が確かめている。自分で書いた部分と継ぎ目だけをモデルにすると、モデルが小さくなり、レビューする人が全体を追える。r7 のモデルは操作の前半だけを残す強い前提で、写し損ねを見逃した |
| 22 | v0.9 の範囲 | Changefeed は保持の契約と論理差分ログの境界だけ、follower read は `begin_at` の照合の契約だけを本書の範囲にする（§17） | 検証すべき範囲を、v0.9 で実装するものに絞る |
| 23 | 由来の識別 | 由来の証拠は 2 つだけにする。作業領域の `run_id` と close が書く `closed_run_id`（作業領域の隣の `X.alopex` の判定）、`v1` に書く移す元の大きさとチェックサム（開く途中の続き）。合わなければ何も消さずに `AmbiguousRun` | r5・r6 の `attach_id` と利用状態のスロットは、運転中の写しを対応するために要った。それを非目標にしたので、残るのは根の規則が中身を見る 2 か所だけ |
| 24 | 版の自己完結 | 版ファイルは、それだけで物理状態を復元できる全量を持つ（A1）。論理状態に依存する物理変更は、依存する位置を確定前の検査（`requires_lsn`）にし、版の書き手は `flushed_lsn` がそれに届くまで確定しない | r5 は Reclaim の Edit が WAL にだけある論理状態に依存した。`requires_lsn` は版に書かず、版の書き手の検査にだけ使う |
| 25 | 失敗の扱い | 同期や rename が失敗した操作は、結果を不明として部品を停止状態にし、再オープンの根の規則と回復に決めさせる。運転中に元に戻す手順は持たない。close の原子点（Cl6）の失敗は close の失敗で、export の結果が不明なら `Unknown { export_id }` を返して確かめる手段を渡す | r5 は結果が不明な rename の後に元に戻す手順を書いており、戻した後に新しいコンテナが残る場合があった。作業領域の外の置き換えの rename をなくしたので、元に戻す対象もない。r7 は結果が不明な close を成功、export を単なる失敗として返していた |
| 27 | ロック | 根のロック（親ディレクトリの `flock`、待つ、短い間だけ）と DB のロック（作業領域の `LOCK`、close された `X.alopex`、それがなければ旧形式の `X.alopex.d/`、待たない、開いている間）の 2 つ。DB のロックは根のロックの下でだけ取る。ロックファイルは作業領域の中に置き、close でも回復の削除でも消さない（A12）。退役名を作る・消すのは根のロックの中だけ | RocksDB はロックファイルを close で消さず、`DestroyDB` だけが消す。r7 は close でロックファイルを消し、書き手が 2 つになり得た。根の状態をまたいで変わらない名前は親ディレクトリだけなので、根を動かす間のロックはそこに置く。待つロックを 1 つにしたので待ち合いにならない。r8 は退役名を根のロックの外で消し、前の close が次の世代の退役名を消せた（§11.5 の B1） |
| 26 | 順序の領域（§6.4） | 1 つの L2 は 1 つの順序の領域で、時刻が戻る適用は `OutOfOrderApply` で拒否する。複数の Range の同居は v0.9 では実現せず、満たすべき 3 つの契約だけを定める | 同居の実現には、領域ごとの単調性、FIFO、安全な上限を一度に設計する必要があり、v0.9 の基盤の範囲を超える（alopex-db/alopex#440） |

## 15. 参考実装

| 本書の要素 | 参考実装 |
|---|---|
| 版記録、`CURRENT`、末尾の扱い、リカバリ | RocksDB（VersionSet / VersionEdit / MANIFEST + CURRENT、[MANIFEST の wiki](https://github.com/facebook/rocksdb/wiki/MANIFEST)）、Pebble（`version_set.go` の manifest の切り替えと通常の追記）、fjall / lsm-tree（`version/persist.rs`）、mini-lsm（`ManifestRecord` の再生） |
| 取り込みファイルの可視性 | RocksDB（IngestExternalFile と global seqno） |
| 読み手の組の固定、リーダー資源 | RocksDB（SuperVersion、TableCache と `max_open_files`）、fjall（DescriptorTable） |
| watermark と pin | mini-lsm（`mvcc/watermark.rs`）、現行の `SnapshotRegistry` |
| 削除マーカーの除去と密度による Compaction、保守ワーカー | RocksDB（CompactOnDeletionCollector）、Pebble（tombstone 密度）、fjall（compaction worker） |
| 故障注入 | RocksDB（FaultInjectionTestFS）、Pebble（errorfs） |
| スキーマ世代と commit 時検証 | TiDB（InfoSchema の版、SchemaChecker）、CockroachDB（descriptor lease、`WaitForOneVersion`） |
| 行コーデックと物理 ID | TiDB（tablecodec、`EncodeRowKeyWithHandle`、`EncodeIntToCmpUint`、パーティションと TRUNCATE の物理 ID） |
| 移行ジョブ | TiDB（DDL reorg、`StateWriteReorganization`）、F1（オンライン非同期スキーマ変更の中間状態） |
| ラベル対応 | hnswlib（外部ラベル ↔ 内部ノード）。MVCC の公開条件は本書 §9.2 |

## 16. 既存文書への反映

本書が固まってから、別の PR で反映する。

| 文書 | 節 | 反映内容 |
|---|---|---|
| [alopex-db-design-spec.md](../concepts/alopex-db-design-spec.md) | §3.1 LSM-Tree Storage Engine | 版の永続化（版ファイルと `CURRENT`、回復、TableCache）と、運転中の作業領域・close・export を本書 §3.3、§5 に合わせる。§3.1.2 の「最下層では削除マーカーを即時除去」を §5.4 の条件に改める |
| 同上 | §3.2 Transaction Manager | commit パイプライン、`ReadView`、保持の契約を本書 §6 に合わせる |
| [file-format-comparison.md](../tech/file-format-comparison.md) | Alopex 単一最終ファイル方針 | 「確定した状態は単一ファイル」は変えない。運転中は作業領域を使い、close で単一ファイルにすることを、本書 §5.7 への参照として加える |
| alopex リポジトリ `docs/single-file-convergence.md` | 起動時の判定 | 「`lsm.wal` の有無」による判定を、§3.3 の根の規則に改める（実装時） |

## 17. 非目標

- セクション置換型の Compaction と、close で既存の単一ファイルに追記して書く量を減らす方式（決定 3）。close の書き込みは DB の大きさに比例し、v0.8.8 からの close の収束と同じ量である。reflink や `copy_file_range` で軽くする（§5.7）。
- **運転中の作業領域を写して使うこと。** 書き込み用に開いている間の `X.alopex.run/` やその中の `base.alopex` を写して別の DB として開くことは対応しない。単体で渡すのは、close の後の `X.alopex` か export の単一ファイルである（決定 17）。写した場合の動作は §13.6 W2 の通りで、誤った状態を新しいものとして見せることはないが、写した時点の内容は約束しない。
- **複数のプロセスからの同時の読み書き。** 書き込み用の open は DB のロックを排他で取り、他のプロセスの open は `Locked` で失敗する（§5.7）。close された DB の読み取り専用の open どうしは共有できる。書き手のいる DB や、回復を待つ作業領域を別のプロセスから読む仕組みは作らない（`Locked` か `RecoveryRequired`）。親ディレクトリの `flock` が使えない環境では、書き込み用の open を `Unsupported` で失敗させる。
- クラスタ層の Range 分割・移動、Changefeed の配送、分散トランザクションの協調そのもの。本書は、それらが載る確定点・保持・時刻・適用位置の境界だけを定める（§6.4）。
- 物理キー形式のバイト列の変更。`CanonicalRowKey` の形式は維持し、`table_id` の位置の意味を物理 ID にする。
- **Changefeed の配送と再開の実装。** 本書が定めるのは、論理差分ログを commit と同じ確定点で書くこと（§6.5）、保持の契約（`changelog_floor`、`changelog_gc_floor`、`ChangelogTruncated`。§3.2、§6.3）、論理差分ログの読み出しの境界だけである。カーソルの管理、配送、再開の手順は、単一サーバーでは [#508](https://github.com/alopex-db/alopex/issues/508)、クラスタでは [#441](https://github.com/alopex-db/alopex/issues/441) の範囲とする。
- **follower read の実装。** 本書が定めるのは、`begin_at` が `RangeReadRequirement` を照合する契約（§6.2）と、適用位置と `closed_ts` を commit 記録で書くこと（§6.4）だけである。v0.9 の単一ノードでは Range の要求は空で、照合は関数単体の試験で確かめる（§13.2）。適用位置を待って読む経路（read-your-own-commit の障壁と複製への振り分け）は [#274](https://github.com/alopex-db/alopex/issues/274)、Range の配置は [alopex-db/alopex#440](https://github.com/alopex-db/alopex/issues/440) の範囲とする。
- **同期の失敗からの運転中の復旧。** 同期や部分書き込みに失敗した後は、停止して再オープンする（A9）。運転中に末尾を確立し直したり、元に戻したりする仕組みは作らない。
- **複数の Range を 1 つの L2 に同居させること。** 本書は、1 つの L2 を 1 つの順序の領域とし、時刻が戻る適用を拒否する（§6.4）。同居の実現は [alopex-db/alopex#440](https://github.com/alopex-db/alopex/issues/440) の範囲とし、本書は満たすべき 3 つの契約と契約試験だけを定める。
- **ディレクトリの同期で名前が耐久化されない環境。** 前提 1〜3（§3.6.1）を §13.1 の試験で確かめられない環境は対応しない。

## 18. 実装順

1. L1: `LsmFs`（耐久化、置き換えない rename、内部の各システムコールでの故障注入を含む）、版ファイルと `CURRENT`（A1、A2）、版の書き手（A3）、物理変更の確定手順、作業領域の回復（Rc1〜Rc7、A4〜A7）、WAL の所有と退役（A8）、同期の失敗の扱い（A9）、運転中の参照カウントによる回収、`pending_outputs`、根の規則（§3.3）と書き込み用の open・close・export（差分 D1）、旧形式の取り込み（差分 D2）、根のロックと DB のロック（A12、§5.7）、TableCache。§3.5 の原子単位と §5.9 の停止点の表を、そのまま §13.1 の障害注入の試験項目にする。§13.7 のモデルの各シナリオを、実装に対する同じ順序の試験に写す。B1・B3 と §13.1。
2. L2: commit パイプラインと `applied_lsn`・`visible_ts`・停止状態、範囲の読み取り、`ReadView` と SuperVersion、`RetentionRegistry` と `gc_safe_point`、取り込みの確定（差分 D3）、順序の領域と `OutOfOrderApply`、論理差分ログ、要求記録。§13.1 の取り込み・保持者と §13.2 の pin。
3. L3: 表ごとの世代キー、物理 ID、`SchemaSnapshot` と依存の登録。B2。
4. L4: `RowCodec`、`KeyAccessPlan`、論理差分の正規形、直接呼び出しの削除。B5。
5. L5: 共有キャッシュの公開条件と物理インデックス ID。B4。
6. L6: 移行ジョブ（世代による段階と commit 条件）と保守ワーカー、同期 API からの切り離し。High。
7. §13.3 の破損検出試験で M1 の原因を確定し、§13.4 の三者比較で #920 の性能を確認する。M2・Low。

### 参照ファイル一覧

確認基点 `77cb4b6b` の主な実装箇所:

- `crates/alopex-core/src/lsm/{mod.rs, compact.rs, container.rs, snapshot.rs}`
- `crates/alopex-core/src/storage/publication.rs`、`crates/alopex-core/src/row_key_range.rs`
- `crates/alopex-sql/src/catalog/{persistent.rs, table.rs}`、`crates/alopex-sql/src/storage/key.rs`、`crates/alopex-sql/src/executor/{mod.rs, dml/row_key_migration.rs}`
- `crates/alopex-embedded/src/{lib.rs, hnsw_cache.rs}`、`crates/alopex-server/src/http/hnsw.rs`
