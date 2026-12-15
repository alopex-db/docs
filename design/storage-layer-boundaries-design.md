# ストレージ層の境界設計 (Storage Layer Boundaries)

> Status: **Draft r3 (設計提案)** / 2026-12-15
> 対象: alopex-core / alopex-sql / alopex-embedded / alopex-server / alopex-py（Alopex DB v0.9.0）
> 起点: [alopex#920](https://github.com/alopex-db/alopex/issues/920)（読み書き経路と用途別ストレージ配置の最適化）と[そのレビュー](https://github.com/alopex-db/alopex/issues/920#issuecomment-7719794003)
> 改訂: r2 は r1 に対する[設計レビュー](https://github.com/alopex-db/docs/pull/60)の 17 件を原因ごとにまとめ、確定点・保持・単一ファイルの正本の 3 点を決め直した（§3、§11.2）。r3 は r2 の再レビュー 12 件を受け、ファイルの状態分類、物理版と論理履歴の分離、保持者ごとの解除権限と境界での証拠の受け渡しを決め直した（§3.4、§11.3）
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

r1 のレビューで判明した欠陥は、個々の節の書き漏らしではなく、次の 3 つの構造上の欠落に集約された（§11.2）。r2 はこの 3 点を設計の中心に置いて全節を書き直した。

| 原因 | r1 の状態 | r2 の決定 |
|---|---|---|
| 確定点が 2 つある | L1 の版記録と L2 の commit が、それぞれ可視性を決めていた | 論理的な変更の確定点は L2 の commit 記録だけ。L1 の版記録は論理内容を変えない物理変更だけを確定する（§3.1） |
| 保持の契約がない | 削除マーカーや旧データの回収を、読み手の時刻と出力レベルだけで判断していた | 回収してよい下限を、保持者の登録による契約として L2 が一か所で決める（§3.2） |
| 単一ファイルの正本が決まらない | 運転中・収束後・クラッシュ時で正本を表で並べただけだった | 正本は版記録の通番から一意に決まり、WAL と旧状態の退役順序を固定する（§3.3） |

r2 の再レビューでは、3 つの決定を個別の手順として書いたために、同じ観測を層ごとに別の意味で扱う箇所が残った。r3 では次の 3 点を、手順ではなく層をまたぐ規則として決め直した。

| 残った原因 | r2 の状態 | r3 の決定 |
|---|---|---|
| ファイルの状態を 1 つの分類で決めていない | 「版にないファイル」を、リカバリと回収がそれぞれ別の基準で扱った | ファイルの状態を 5 つに分類する関数を L1 に 1 つだけ置き、リカバリと回収が同じ分類を使う（§5.5.1） |
| 物理版と論理履歴を同じ通番で表した | edit_seq だけで正本と再生すべき末尾を決めようとした | 物理状態の通番 `phys_seq` と論理履歴の位置 `commit_lsn` を分け、基底を選んでから同じ履歴の末尾を必ず再生する（§3.3、§5.7） |
| 保持の解除と証拠の受け渡しを保持者ごとに決めていない | 下限の計算は共通にしたが、何を保持し誰が解除できるかが一律だった | 保持者の種別ごとに、保持するもの・解除できる者・解除に必要な証拠を決め、境界での証拠と許可の表を置く（§3.2、§3.4） |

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
- 単一ファイル形式（`AlopexFileWriter` / `AlopexFileReader`、セクション、footer）。§5.7 でコンテナに版の通番を持たせる。

## 2. 設計原則

| 原則 | 内容 |
|---|---|
| **確定点は 1 つ** | 論理的な内容（行、カタログ、索引、ジョブ状態、取り込んだファイル）の可視性は L2 の commit 記録だけが決める。L1 の版記録は論理内容を変えない物理変更（Flush、Compaction、収束、回収）だけを確定する |
| **物理変更は内容を変えない** | 物理変更は、保持すべきどの時刻で読んでも結果を変えてはならない。変えうる操作は物理変更ではなく、論理的な変更として L2 を通す |
| **正本は 1 つ** | ある事実を決める場所はレイヤーごとに 1 か所だけ。他のレイヤーは参照するだけで、推定や補正をしない |
| **保持は契約** | 古い版を回収してよい下限は、保持者の登録から L2 が一か所で計算する。回収する側は数値を受け取るだけで、理由を推定しない |
| **読み手は組で固定する** | 読み手は読み取り時刻・MemTable・版・スキーマを一つの操作でまとめて取得し、最後の利用者まで保持する |
| **失敗はデータ欠落にしない** | 読めないファイル、書けない記録、状態が不明な同期は、成功扱いで続行せずエラーにする。再試行できる失敗は競合として返す |
| **下位は上位に依存しない** | 依存は上位から下位への一方向。上位から下位へは要求と数値（下限、ヒント）だけを渡す |
| **消すのは持ち主の同意の後** | ファイル、WAL、旧版、差分は、「まだ要る」と表明する持ち主がすべて外れたときだけ消す。リカバリは再生の後にだけ消す（§3.4） |
| **最適化はレイヤーの内側** | 用途別の配置やキャッシュは、そのデータを所有するレイヤーの内側で行い、外向きの契約は変えない |

## 3. 中心となる決定

### 3.1 確定点を 1 つにする

ストレージに起きる変更を 2 種類に分け、それぞれの確定点を 1 つに決める。

| 種類 | 例 | 確定点 | 確定するもの |
|---|---|---|---|
| 論理変更 | DML、DDL、移行のバックフィル、索引の更新、ジョブ状態の更新、一括投入したファイル・列セグメント・overflow の公開 | L2 の commit 記録（WAL に同期した 1 レコード） | `commit_ts` と、その時刻で見えるようになる内容の全部 |
| 物理変更 | MemTable の Flush、Compaction、単一ファイルへの収束、旧ファイル・旧物理 ID の回収 | L1 の版記録（manifest に同期した 1 Edit） | どのファイルがどのレベルに有効か。論理内容は変えない |

この分け方から次が導かれる。

- **論理変更に属するファイルは、commit 記録が確定するまで版に入らない。** 一括投入の整列済み SSTable、列セグメント、overflow は、一時名で書いて同期し、最終名へ公開しておく（版にないので見えない）。commit 記録は `FileIngest`（ファイル番号、種類、キー範囲）を含み、L1 への版の導入は commit 記録の同期後に commit パイプラインの中で行う（§5.3、§6.1）。commit 記録に参照されたファイルは、版に導入されるまで「確定済み・導入待ち」として保護され、commit 記録に参照されないものだけが孤立物になる（§5.5.1 のファイル状態分類）。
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
```

| 保持者 | 保持するもの | 解除できる者 | 解除に必要な証拠 | 保持の上限を超えたとき |
|---|---|---|---|---|
| 読み取りの pin | MVCC 版 | `ReadView` の Drop だけ | なし（揮発） | 上限なし |
| Changefeed（#508 / #441） | 論理差分ログと、その再開に必要な MVCC 版 | Changefeed の所有者 | 所有者が永続化した checkpoint の前進、または gap の記録 | 所有者が gap を永続化してから解除する。gap は購読者への通知で、トランザクションの決定ではない |
| 未解決の分散トランザクション（#187 / #274 / #275） | 開始時刻以降の MVCC 版 | トランザクションの調停者だけ | 永続化された commit / abort の決定、または fencing 済みの abort | **解除しない。** 上限を超えたら警告を出し、新しい書き込みを制限する |
| Range の複製・転送（#440） | MVCC 版と適用位置以降の journal | Range の複製を所有するクラスタ層 | 転送完了、または epoch の変更による配置の削除 | 所有者が転送を中止してから解除する |
| バックアップ | MVCC 版 | バックアップの所有者 | 完了または中止の記録 | 所有者が中止してから解除する |

- 永続的な保持者の登録・前進・解除は、KV の `__retention__/` への書き込みとして commit パイプラインを通す。種別ごとの解除権限は、その書き込みの commit 条件として L2 が検証する。
- **下限は過去に戻らない。** L2 は回収に使う前に `gc_safe_point` を永続化する。`hold(ts)` と `begin_at(read_ts)` は、`gc_safe_point` との比較と登録を同じロックの下で行い、`gc_safe_point` より古い時刻を原子的に拒否する。
- **再起動時は、永続的な保持者をすべて復元してから回収を始める。** L1 の保守ワーカーと L6 の回収は、`RetentionRegistry` の復元が終わるまで下限を受け取らない。
- L1 は `gc_safe_point` の数値を受け取って削除マーカーと旧版の除去を判断し（§5.4）、L6 は旧物理 ID の回収時期を判断する（§10.1）。どちらも保持者の中身を知らない。
- 物理変更と移行のバックフィルは論理差分ログに書かない（§6.5）。

### 3.3 単一ファイルの正本規則

正本の判定を、**物理的な基底を選ぶこと**と、**その基底の上に再生する論理履歴の末尾を決めること**の 2 つに分ける。r2 は両方を 1 つの通番で決めようとしたため、物理状態を変えない記録（収束の確認、WAL だけの commit）で判定が崩れた。

| 事実 | 表すもの | 進む契機 |
|---|---|---|
| 物理状態の通番 `phys_seq` | どのファイル集合が有効か | ファイル集合を変える Edit（Flush / Compaction / Ingest / Reclaim / Import）だけ。収束の確認（Converge）は進めない |
| `flushed_lsn` | その物理状態のファイルに反映済みの、MemTable 由来の最後の commit 位置 | Flush の Edit |
| `max_ingest_lsn` | その物理状態に導入済みの、最後の取り込み commit の位置 | Ingest の Edit |
| `commit_lsn` | 論理履歴（WAL の commit 記録）の位置 | すべての commit。物理状態を変えない commit でも進む |

**正本が切り替わる原子点は 2 つだけである。**

1. サイドカーの manifest に、ファイル集合を変える Edit を同期した時点（サイドカーの物理状態が新しくなる）。
2. コンテナを最終名へ公開し、親ディレクトリを同期した時点（コンテナがその物理状態の正本になる）。

それ以外の書き込み（Converge の記録、WAL への commit 記録、サイドカーの削除）は、物理的な基底を切り替えない。

```text
コンテナ  : { db_uuid, phys_seq = C, flushed_lsn, max_ingest_lsn }
サイドカー: manifest の最後の完全な物理状態 { phys_seq = S, flushed_lsn, max_ingest_lsn,
                                              base_container_phys_seq = B }

1. 基底の選択
   基底 = サイドカーの物理状態  if manifest が読め、db_uuid が一致し、S > C、かつ B = C
          コンテナ               if manifest がない、または S <= C
          エラー                  if db_uuid が不一致、または S > C かつ B != C
2. 末尾の再生
   同じ db_uuid の WAL にある、基底の flushed_lsn より後の確定済み commit 記録を、commit_lsn の順にすべて再生する。
   取り込みの導入は commit_lsn > 基底の max_ingest_lsn のものだけ行う（§5.5.1）。
   基底の flushed_lsn の直後から WAL が連続していなければエラー。
```

収束の手順、WAL とサイドカーの退役は §3.4 の契約に従い、§5.7 で順序を固定する。

### 3.4 削除と退役の契約

r2 の Blocker は、どれも「何かを消す・退役させる判断を、それを必要とする持ち主の同意なしに行った」ことから出ていた。r3 では、消せるものの種類ごとに「まだ要る」と表明できる持ち主を列挙し、**すべての表明が外れたときだけ削除できる**という 1 つの形に揃える。RocksDB の obsolete file の判定（どの `Version` からも参照されず、`pending_outputs` にない）と `min_log_number_to_keep`、Pebble の obsolete テーブルと WAL の回収を手本にする。

| 消すもの | 「まだ要る」と表明する持ち主（表明の形） | 表明を集める層 | 削除・退役を実行する層 |
|---|---|---|---|
| 版に載ったファイル | `Version` の参照（読み手、Compaction の入力、収束中の写し） | L1 `VersionSet` | L1 |
| 書き込み中・導入待ちのファイル | 書き込み中のトランザクションと Flush / Compaction（`pending_outputs`）、WAL 上の未導入の commit 記録（`FileIngest`） | L1 のファイル状態分類（§5.5.1）。WAL 上の参照は L2 が渡す | L1 |
| WAL セグメント | 基底になる物理状態の `flushed_lsn`（再生の下限）、未導入の取り込み commit、収束中の公開 | L1。`min_lsn_to_keep` = それらの最小 | L1 |
| MVCC の旧版・削除マーカー | 読み取りの pin、MVCC 版を保持する保持者（§3.2）、未 Flush の MemTable と導入待ちの取り込み（§5.4 条件 4） | L2 の `gc_safe_point`、L1 の版 | L1（Compaction） |
| 旧物理 ID のデータ | 旧世代を読む読み手と保持者（G2 の commit_ts と `gc_safe_point`） | L6 | L1（Reclaim） |
| 論理差分ログ | Changefeed の checkpoint（§3.2） | L2 の `changelog_floor` | L2 |
| サイドカー一式 | WAL の末尾、未収束の物理状態 | L1（§5.7 の prune 条件） | L1 |

規則:

- **表明は削除の前に永続化されているか、表明する持ち主が生きている間だけ揮発で持つ。** 再起動で失われる揮発の表明（読み取りの pin、`pending_outputs`）は、再起動後には持ち主もいないので、削除してよいことと一致する。永続の表明（保持者、WAL 上の commit 記録、版）は、再起動後に復元してから削除を始める。
- **削除は表明を集め終わってからだけ行う。** リカバリでは「版の読み込み → WAL の検証と参照の収集 → 再生 → 保持者の復元 → 削除」の順を固定し、再生前には何も消さない（§5.5.1）。
- **持ち主ごとに、表明を外せる条件と証拠が違う。** Changefeed は期限超過を gap として記録して外せるが、未解決の分散トランザクションは期限では外せない（§3.2 の表）。
- 削除・退役を実行する層は、表明の中身を解釈しない。受け取るのは「この番号・位置・時刻までは誰も必要としない」という境界の値だけである。

ある層の判断が別の層の事実に依存する箇所では、事実を持つ層が証拠を渡し、許可する層を 1 つに決める。

| 判断 | 証拠を渡す層（証拠） | 許可する層 | 実行する層 |
|---|---|---|---|
| 版にない取り込みファイルを導入する | L2（確定済みの commit 記録と commit_lsn） | L2 | L1 |
| 移行の段階・バッチを確定する | L3（世代キー）、クラスタでは capability epoch と所有者の fencing token | L2（commit 条件） | L6 |
| 再送された要求を処理する | L2（要求記録） | L2（commit 条件） | L7 |
| 保持者を外す | 保持者の種別ごとの証拠（§3.2） | 種別ごとの所有者 | L2 |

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

### 5.1 版記録

有効なファイルは**版記録（manifest）だけ**で決める。版記録は `VersionEdit` の追記列で、読み手は不変の `Version` を参照カウント付きで保持する。

```rust
/// 版に載るファイルの種類。列セグメントと overflow も SSTable と同じ規則で管理する
pub enum FileKind { SSTable, ColumnSegment, Overflow, VectorSegment }

pub struct FileMeta {
    pub number: u64,          // 一度使った番号は再利用しない
    pub kind: FileKind,
    pub level: u32,           // SSTable 以外は 0
    pub key_range: KeyRange,
    pub size: u64,
    pub crc: u32,
    pub smallest_ts: u64,     // 含まれる版の最小・最大の commit_ts
    pub largest_ts: u64,
    pub global_ts: Option<u64>, // 取り込みファイル: 全版をこの commit_ts とみなす（§5.3）
}

/// 版の差分。1 つの Edit は 1 回の同期で全部が確定するか、何も確定しない
pub struct VersionEdit {
    pub kind: EditKind,                 // Flush / Compaction / Ingest / Reclaim / Import / Converge
    pub phys_seq: u64,                  // 適用後の物理状態の通番。Converge は進めない（§3.3）
    pub base_phys_seq: u64,             // 計画を立てたときの物理状態（§5.2）
    pub flushed_lsn: u64,               // Flush が進める。他の Edit は前の値を引き継ぐ
    pub max_ingest_lsn: u64,            // Ingest が進める（§5.5.1 の冪等性）
    pub added: Vec<FileMeta>,
    pub removed: Vec<u64>,              // ファイル番号
    pub dropped_physical_ids: Vec<u32>, // 回収した旧物理 ID（§10.1）
    pub container_map: Option<ContainerMap>, // Converge: コンテナ内に移ったファイルとセクションの対応
    pub next_file_number: u64,
}

pub struct Version {
    pub phys_seq: u64,
    pub flushed_lsn: u64,
    pub max_ingest_lsn: u64,
    pub levels: Vec<Vec<Arc<FileMeta>>>,
    pub segments: Vec<Arc<FileMeta>>,   // 列セグメント・overflow・ベクトル領域
}
```

manifest と `CURRENT` の扱いは RocksDB に合わせる。

| 項目 | 規則 |
|---|---|
| `CURRENT` | 使用中の manifest ファイル名だけを指す。通常の Edit では書き換えない |
| 通常の Edit | manifest に追記して同期する。同期が成功した Edit だけが確定 |
| manifest の切り替え | 新しい manifest に現在の版の全量を書いて同期し、`CURRENT` を一時名で書いて同期、公開し、親ディレクトリを同期する。切り替えの途中で止まっても、古い `CURRENT` が古い manifest を指していて正しい |
| 末尾の破損 | リカバリは CRC の合う最後の完全な Edit までを適用し、末尾の不完全な部分を切り詰めてから次の Edit を追記する。不完全な末尾の後ろに追記することはない |
| 追記・同期の失敗 | 確定したかどうかが不明なので、`VersionSet` を停止状態にし、それ以降の物理変更を受け付けない。読み取りは続けられる。再開は再オープン（リカバリで manifest を読み直す）だけ。失敗した Edit を次の Edit と一緒に確定させる経路はない |
| ファイル番号 | 各 Edit に `next_file_number` を持たせ、リカバリでは版の値と、ディレクトリにある孤立物を含む最大の番号の大きい方から再開する |

同期の回数は、通常の Edit 1 回につき manifest の同期 1 回である。`CURRENT` の同期は manifest の切り替え時だけに発生する。

現行の `compaction.obsolete`、embedded fence、ディレクトリ列挙による推定は、この版記録に吸収して廃止する（旧形式からの取り込みは §5.5.2）。

### 5.2 物理変更の確定手順

Flush、Compaction、収束、回収はすべて次の手順で確定する。

1. 計画を、その時点の物理状態（`base_phys_seq`）に対して立てる。出力に使うファイル番号を `pending_outputs` に登録する（§3.4。登録の間は回収されない）。
2. 出力を一時名で書いて同期し、`LsmFs::publish` で最終名へ公開する（§5.8。親ディレクトリの同期を含む）。版にないので読み手からは見えない。
3. `log_and_apply` で次を検証してから Edit を追記・同期する。**これが物理変更の唯一の確定点である。**
   - 入力のファイルがすべて現在の版に残っている（並行した Compaction に取られていない）。
   - 削除マーカーや旧版を除去した Compaction では、`base_phys_seq` 以降に版へ加わったファイルのうち、**入力ファイルのキー範囲の和**と重なり、`smallest_ts` が除去した版の時刻以下のものがない（§5.4）。出力の範囲ではなく入力の範囲で調べるので、出力が空でも、除去したキーが出力の範囲の外でも検査から漏れない。
   - Flush では、それより古い immutable MemTable がすべて導入済みである（§5.4 条件 4）。
   - 検証に失敗したら Edit を書かず、出力を `pending_outputs` から外して回収対象にし、計画を立て直す。
4. Edit の同期後に `pending_outputs` から外す。入力を参照する `Version` がなくなったら、入力ファイルを削除する。

Flush は MemTable の内容をそのまま SSTable にする物理変更である。MemTable にある版はすべて commit 記録で確定済みなので、Flush の Edit は可視性を変えない。Flush の Edit は `flushed_lsn` をその MemTable の最後の commit_lsn に進め、WAL の再生の下限が上がる（§3.4）。

### 5.3 取り込み（論理変更に属するファイル）

一括投入（CSV / Parquet の整列済み SSTable）、列セグメント、大きなトランザクションの overflow は、論理変更の一部として L2 が確定する。

1. ファイルを staging 名で書いて同期する。L1 はそのファイル番号を、書き込み中のトランザクションの `pending_outputs` として登録する（§3.4。トランザクションが終わるまで回収されない）。ファイル内の版の時刻は仮の値で、実際の時刻は確定時に `global_ts` として決まる（RocksDB の取り込みファイルの global seqno と同じ扱い）。
2. トランザクションの commit で、L2 が commit パイプラインの中で `commit_ts` と `commit_lsn` を採番し、`FileIngest`（ファイル番号、種類、キー範囲）を含む commit 記録を WAL に書いて同期する。**ここで確定する。** これ以降、ファイルは WAL 上の commit 記録が「まだ要る」と表明している状態になる。
3. 同じパイプラインの中で、L1 が staging 名から最終名へ公開し（§5.8）、`global_ts = commit_ts`、`max_ingest_lsn = commit_lsn` とした Ingest の Edit を同期して版に導入する。その後に `pending_outputs` から外す。公開時刻を進めるのは導入の後なので（§6.1）、導入前に始まった読み手からは見えない。
4. 2 と 3 の間で止まった場合、リカバリは WAL の末尾から `FileIngest` の参照を集めてファイルを保護し、`commit_lsn > max_ingest_lsn` なら導入する（§5.5.1）。2 より前に止まった場合、staging 名のファイルはどの記録にも参照されないので、再生の後に回収される。
5. 導入済みのファイルを Compaction が別のファイルに置き換えた後に再生が起きても、導入するかどうかは `max_ingest_lsn` との比較で決まり、そのファイルが今あるかどうかには依存しない。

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
- 取り込みファイルは commit 時に `global_ts` を受け取り、その commit は導入まで次の commit を通さない。WAL の再生はリカバリの中で、保守ワーカーの開始より前に終わる（§5.5.1）。旧形式からの Import の Edit は最初の Edit である。
- 移行のバックフィルや再送された要求も通常の commit なので、新しい時刻を受け取る。過去の時刻で版を書く経路はない。

既存の方式設計 [alopex-db-design-spec.md §3.1.2](../concepts/alopex-db-design-spec.md) にある「最下層では削除マーカーを即時除去する」は、この 4 条件を満たすときだけに改める（§16）。

### 5.5 リカバリ

#### 5.5.1 通常のリカバリ

L1 は、版にないファイルも含めてディレクトリのすべてのファイルを、次の**ファイル状態分類**の 1 つの関数で扱う。リカバリと運転中の回収は同じ関数を使う。

| 状態 | 判定 | 扱い |
|---|---|---|
| Live | 現在の版にある | 読む。存在しない、または読めなければ open を失敗させる |
| Pending | 版にないが、`pending_outputs` にある（運転中）、または WAL の末尾の確定済み commit 記録の `FileIngest` に参照され、その `commit_lsn > max_ingest_lsn`（リカバリ中） | 保護する。リカバリでは再生で導入する。存在しない、または読めなければ open を失敗させる |
| Retired | Edit の `removed` に記録され、どの `Version` からも参照されない | 削除する |
| Staged | staging 名で、どの記録にも参照されない | 削除する |
| Unknown | 最終名で、上のどれでもない | 消さずに `quarantine/` へ移して警告する |

リカバリの順序は固定で、手順 6 より前には何も消さない。

1. §3.3 の規則で物理的な基底（コンテナかサイドカーか）を選ぶ。
2. 基底の版を復元する（サイドカーなら `CURRENT` が指す manifest の完全な Edit を順に適用する）。
3. WAL の、基底の `flushed_lsn` より後の部分を検証して読む（連続性と CRC。末尾の不完全な記録は切り詰める）。commit 記録の `FileIngest` を集め、Pending の集合を作る。
4. Live と Pending のファイルの存在・大きさ・CRC を確認する。
5. WAL の末尾を `commit_lsn` の順に再生する。行の変更は MemTable に適用し、`FileIngest` は `commit_lsn > max_ingest_lsn` のものだけ Ingest の Edit で導入する。それ以下のものは導入済み（その後 Compaction で置き換えられていても）なので何もしない。
6. 状態分類を行い、Retired と Staged を削除し、Unknown を隔離する。
7. `RetentionRegistry` の永続的な保持者を復元してから（§3.2）、公開時刻を設定し、保守ワーカーと回収を始める。

読めないファイルを読み飛ばして open を成功させることはしない。

#### 5.5.2 旧形式からの最初の版

v0.8.17 以前の公開版が書いたデータは、初回の open で `EditKind::Import` の Edit を 1 つ作って版記録へ移る。旧形式の読み手が読んでいた集合を、そのまま最初の版にする。

| 旧形式 | 集合を表すもの | 配置を表すもの | 退役を表すもの |
|---|---|---|---|
| コンテナ単体（v0.8.8 以降） | コンテナの SSTable セクション | `LsmManifest` の `table_levels` | なし |
| 稼働中のサイドカー（v0.8.x） | `sst/*.sst` の列挙 | コンテナの `table_levels`、なければ L0 | `compaction.obsolete`（ALXOBS01）に記録されたファイル |
| サイドカーとコンテナの両方 | 旧規則（`lsm.wal` があればサイドカー）で選んだ方 | 同上 | 同上 |

- 取り込みは何も削除しない。旧規則で集合から外れたファイルも消さず、Import の Edit に `legacy_excluded` として記録だけする。削除は、取り込み後の最初の収束が成功し、コンテナを別の場所で開いて全件を照合できた後に、`Reclaim` の Edit で行う。
- 旧規則で集合に入るファイルが読めない場合、旧形式で廃棄記録と出力の関係が判別できない場合（廃棄記録にない出力と、その入力が両方残っている等）は、ファイルを保全したまま open を失敗させ、どのファイルが判別できないかをエラーに含める。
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

### 5.7 単一ファイルの正本規則

[単一最終ファイル方針](../tech/file-format-comparison.md)は「MANIFEST 相当を `.alopex` の footer に含め、別ファイルの MANIFEST は持たない」と定めている。本設計はこれを変えず、コンテナの Metadata セクションに次を加える。

```rust
pub struct ContainerIdentity {
    pub db_uuid: [u8; 16],      // DB の作成時に決め、変えない
    pub phys_seq: u64,          // このコンテナが表す物理状態
    pub flushed_lsn: u64,
    pub max_ingest_lsn: u64,
}
```

サイドカーの manifest の各物理状態には `base_container_phys_seq`（その物理状態が参照するコンテナ内のセクションが属するコンテナ）を持たせる。基底の選択と末尾の再生は §3.3 の規則で行う。現行の「`lsm.wal` があればサイドカーが正」は、この規則に置き換える。

**収束（converge）** は運転中に何度行ってもよい。

1. 物理変更の経路を収束が占有する（収束が終わるまで、ファイル集合を変える Edit は確定しない。commit は止めない）。現在の物理状態 `S`（`flushed_lsn`、`max_ingest_lsn`）を `Version` の参照で固定する。
2. コンテナを一時名で書き、`phys_seq = S` を入れて同期する。
3. 一時名からコンテナの最終名へ公開し、親ディレクトリを同期する。**ここが原子点で、以後 `S = C` なので基底はコンテナになる。** サイドカーの WAL にある `flushed_lsn` より後の commit は、引き続きその上に再生される。
4. サイドカーの manifest に Converge の記録（`container_map` で、コンテナ内に移ったファイルと新しいセクションの対応を書く。`phys_seq` は進めない）を追記して同期する。これ以降のサイドカーの物理変更は `base_container_phys_seq = S` を前提にする。
5. 物理変更の経路を解放する。

3 と 4 の間で止まった場合、`S = C` なのでコンテナが基底になる。サイドカーの manifest は古いセクション参照を持つが使われず、次の open でコンテナを基底に manifest を作り直す（manifest の切り替え）。

**WAL の退役** は §3.4 の `min_lsn_to_keep` だけで決める。収束そのものは WAL を退役させない。

```text
min_lsn_to_keep = min( 基底になり得る最新の物理状態の flushed_lsn + 1,
                       未導入の取り込み commit の commit_lsn )
```

基底になり得る最新の物理状態は、サイドカーの manifest かコンテナのうち §3.3 で選ばれる方で、その Edit または公開の同期が完了したものに限る。論理差分の履歴は WAL ではなく KV の論理差分ログにあるので（§6.5）、WAL の退役で Changefeed の再開に必要な履歴は失われない。

**サイドカーの削除（prune）** は、WAL の末尾がなくなったことを確かめてからだけ行う。

1. 新しい commit を止める（commit パイプラインを閉じる）。
2. MemTable を Flush し、物理状態 `S+1`（`flushed_lsn` = 最後の commit_lsn）を確定する。
3. 上の収束を `S+1` で行う。
4. コンテナの `flushed_lsn` が WAL の最後の確定 commit の `commit_lsn` と等しく、未導入の取り込みがないことを照合する。一致しなければ prune しない。
5. `lsm.wal` → manifest → `sst/` → ディレクトリ本体の順に削除し、それぞれの後に親ディレクトリを同期する。

| 停止点 | 状態 | 基底と再生 |
|---|---|---|
| コンテナ V のまま、サイドカーで Flush の V+1 を確定し、`flushed_lsn` まで WAL を退役させて停止 | `S = V+1 > C = V`、`B = V` | サイドカーが基底。WAL の末尾を再生 |
| 収束の手順 3 の直後 | `S = C` | コンテナが基底。サイドカーの WAL の末尾を再生 |
| 収束の手順 4（Converge の記録）の直後 | `S = C`（Converge は `phys_seq` を進めない） | 同上 |
| 同じ物理状態のまま WAL にだけ commit が追加された後 | `S = C`、WAL に `flushed_lsn` より後の記録 | コンテナが基底。その記録をすべて再生 |
| 収束の手順 2 の途中 | コンテナの一時名だけがある | 一時名は Staged。サイドカーが基底 |
| prune の `lsm.wal` 削除後 | 手順 4 の照合で末尾はない | コンテナが基底。再生なし |
| prune の manifest 削除後 | サイドカーの manifest がない | コンテナが基底。残った `sst/` は Unknown ではなく prune の残りとして削除する（コンテナに識別子があり、`lsm.wal` も manifest もない場合に限る） |

収束の受け入れ試験として、正常に収束した後のコンテナを別のディレクトリへ単体でコピーして開き、全件と論理差分ログを元の DB と照合する（§13.1）。

### 5.8 ファイル操作境界と耐久化

L1 の中に、ファイル操作の唯一の入口となる trait を置き、本番とテストで同じコードを通す。**名前の耐久化は `LsmFs` が保証する。** 呼び出し側は「公開したら耐久化済み」とだけ扱い、ディレクトリの同期を自分で行わない。

```rust
pub trait LsmFs: Send + Sync {
    fn open(&self, path: &Path) -> Result<Box<dyn LsmFile>>;
    fn create(&self, path: &Path) -> Result<Box<dyn LsmFile>>;
    /// 同期済みの一時ファイルを最終名へ公開し、親ディレクトリを同期する。
    /// 親ディレクトリの同期に失敗したら Err(Durability::Unknown) を返す
    fn publish(&self, from: &Path, to: &Path) -> Result<(), FsError>;
    fn remove(&self, path: &Path) -> Result<(), FsError>;
    fn list(&self, dir: &Path) -> Result<Vec<PathBuf>, FsError>;
}

/// テスト用: 指定した操作・回数・パスで失敗、遅延、強制終了、破損を注入する
pub struct FaultInjectingFs<F: LsmFs> { /* ... */ }
```

| 失敗 | 扱い |
|---|---|
| 出力の公開（§5.2 手順 2）で `Durability::Unknown` | 出力を使わず Edit も書かない。出力は次回のリカバリで孤立物として回収される |
| manifest の追記・同期の失敗 | `VersionSet` を停止状態にする（§5.1） |
| `CURRENT` の公開で `Durability::Unknown` | `VersionSet` を停止状態にする。再オープンで、どちらの manifest を指しているかを読み直す |
| コンテナの公開（§5.7 手順 3）で `Durability::Unknown` | 手順 4 以降に進まず、WAL を退役させない。次回の open で通番から正本を決め直す |

現行の `replace_file`（Windows 以外では `rename` のみ）は `LsmFs::publish` の実装の一部として使い、親ディレクトリの同期を `publish` に加える。

## 6. L2 MVCC とトランザクション

### 6.1 commit パイプライン（唯一の論理確定点）

すべての論理変更は、L2 の commit パイプラインを通って一度だけ確定する。

```text
commit(txn):
  直列化区間に入る
    1. 読み取り集合と書き込み集合の競合を検証する。読み取り集合には、スキーマ世代キー（§7.3）、
       要求記録キー（§6.4）、クラスタでは capability epoch と所有者の fencing token のキー（§10.1）を含む
    2. commit_ts と commit_lsn を採番する（外部時刻が与えられていればそれを検証して使う、§6.4）
    3. commit 記録を WAL に追記して同期する   ← ここで確定
       { commit_lsn, commit_ts, TxnKind, 書き込み集合（論理差分ログ §6.5 と要求記録を含む）,
         FileIngest[], 適用位置[] }
    4. MemTable に適用し、FileIngest があれば L1 に Ingest の Edit を導入する
    5. 公開時刻 visible_ts を commit_ts に進める
  直列化区間を出る
```

- **可視条件は `commit_ts <= read_ts` である。** 新しい読み手の `read_ts` は `visible_ts` 以下から取る。`visible_ts` は手順 4 がすべて終わってから進むので、適用途中の状態はどの読み手にも見えない。
- 手順 3 より前に失敗した場合、何も見えず、何も確定していない。
- **手順 3 の同期結果が不明な場合、または手順 4 が失敗した場合**、その commit は確定している可能性がある。L2 は停止状態になり、`visible_ts` を進めず、以降の commit を受け付けない（読み取りは `visible_ts` 以下で続けられる）。再オープンのリカバリが WAL を再生して状態を揃える。呼び出し元には「結果不明」を返し、要求記録（§6.4）で後から結果を確かめられるようにする。
- 二次インデックス、FTS、HNSW の確定済みの内容、カタログ、ジョブ状態、再開点、論理差分、要求記録はすべて書き込み集合に含まれる。L5 の索引登録が失敗したら commit 自体を失敗させ、表だけが見える状態は作らない。
- 物理変更（§5.2）はこのパイプラインを通らない。物理変更は論理内容を変えないので、可視性の判断に関わらない。

### 6.2 ReadView の取得

読み取りの開始は 1 つの操作で、読み取り時刻と、その時刻で読むべき MemTable と版の組、必要なら Range の適用位置をまとめて取得する。

```rust
pub struct ReadView {
    pub read_ts: u64,
    pub pin: SnapshotPin,             // Drop で解除する
    pub sv: Arc<SuperVersion>,        // { memtables, immutables, version }
    pub applied: Vec<AppliedPosition>,// { range_id, epoch, applied_index }。単一ノードでは空
}

/// v0.9 のための予約: follower read などで、読む前に満たすべき Range の適用位置
pub struct RangeReadRequirement { pub range_id: u64, pub epoch: u64, pub min_applied_index: u64 }

pub enum ReadError {
    BelowSafePoint,                                // read_ts < gc_safe_point。上位は失敗を返す
    NotYetApplied { range_id: u64, applied: u64 }, // 上位は待つ
    EpochMismatch { range_id: u64, current: u64 }, // 上位は経路を引き直す
}

impl Mvcc {
    /// SuperVersion の切り替え（Flush の導入）と同じロックの下で、
    /// 時刻の採番・pin の登録・SuperVersion の取得を行う
    pub fn begin(&self) -> ReadView;
    /// 外部から読み取り時刻を指定する（§6.4）。gc_safe_point との比較と pin の登録、
    /// 適用位置の照合を同じロックの下で行う
    pub fn begin_at(&self, read_ts: u64, ranges: &[RangeReadRequirement]) -> Result<ReadView, ReadError>;
}
```

- Flush は、新しい SSTable を含む版と、Flush 済みの MemTable を除いた MemTable 群を、新しい `SuperVersion` として同じロックの下で入れ替える（RocksDB の SuperVersion と同じ）。読み手が「古い版」と「Flush 後の MemTable」という食い違った組を持つことはない。
- 適用位置は、適用したエントリの内容と同じ commit 記録で KV に書かれる（§6.4）。`begin_at` は `visible_ts` 時点の適用位置を同じロックの下で読むので、照合した位置と読む状態が食い違うことはない。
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
    pub fn hold(&self, holder: RetentionHolder, ts: u64) -> Result<RetentionGuard, BelowSafePoint>;
    pub fn advance(&self, holder: &RetentionHolder, ts: u64) -> Result<()>;
    /// 種別ごとに受け付ける証拠が決まっている。合わない証拠は拒否する
    pub fn release(&self, holder: &RetentionHolder, evidence: ReleaseEvidence) -> Result<()>;
    pub fn mvcc_floor(&self) -> u64;
    pub fn changelog_floor(&self) -> u64;
    /// mvcc_floor まで回収を許可し、その値を永続化してから返す。単調にしか進まない
    pub fn authorize_gc(&self) -> u64;
}
```

- 永続的な保持者の `hold` / `advance` / `release` は、KV の `__retention__/` への書き込みとして commit パイプラインを通す。証拠の検証（決定キーが確定済みか、fencing token が現行か）は、その commit の読み取り集合に入れて行う。
- `authorize_gc` が返した値だけが L1 と L6 に渡る。再起動後は、永続的な保持者の復元が終わるまで `authorize_gc` は前回の永続値を返す（進めない）。
- v0.9 で使う保持者の実装はそれぞれの issue が所有する。単一ノードで最初に保持者を持つのは [#508](https://github.com/alopex-db/alopex/issues/508)（単一サーバーの Changefeed の checkpoint と retention）である。保持の上限を超えたときの扱いは §3.2 の表のとおりで、Changefeed だけが gap を記録して外せる（#508 の「retention 超過時は gap を明示」）。

### 6.4 外部時刻・Range の適用位置・要求記録（v0.9 のための予約）

クラスタ層の実装は本書の範囲外だが、次の境界を L2 に予約し、単一ノードの実装でも型として持つ。

| 境界 | 内容 | 使う issue |
|---|---|---|
| 外部時刻 | `begin_at(read_ts, …)` と `commit_at(commit_ts)`。時刻の供給元（Chirps の HLC / TSO）は L2 の外にあり、L2 は単調性と `gc_safe_point` 以上であることだけを検証する | #187、#274 |
| 適用位置 | Raft で適用したエントリの `(range_id, epoch, applied_index)` を、そのエントリが書いた内容と**同じ commit 記録**に含める。再適用は `applied_index` 以下を捨てることで冪等になる。読み手は `RangeReadRequirement` で必要な位置を渡し、不足・epoch の不一致・期限切れを区別して受け取る（§6.2） | #440、#274 |
| 要求記録 | 下の契約で、再送された要求の二重実行を防ぐ | [#504](https://github.com/alopex-db/alopex/issues/504)、#275 |
| 移行の権限 | 段階の変更とバッチの commit 条件に、capability epoch と所有者の fencing token を含める（§10.1） | #187 |
| 保持者 | §6.3 の `Changefeed`、`DistributedTxn`、`RangeReplica` | #441、#508、#187、#440 |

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
- **出さないもの。** `TxnKind::Reorganization`（移行のバックフィル、旧物理 ID の回収）は差分を出さない。移行中の二重書きでは、L4 が論理行として 1 件だけ出す。Flush、Compaction、収束は commit 記録を作らないので差分に現れない。
- **保持。** 差分ログは KV のデータなので、Flush・Compaction・収束を通ってコンテナに入る。WAL を退役させても、単体コンテナへ収束しても、`changelog_floor` より新しい差分は残る。L2 は `changelog_floor` より古いエントリだけを削除する。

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
- **旧物理 ID の回収は、旧を見る読み手と保持者がいなくなってからである。** L6 は `gc_safe_point` で時期を判断し、L1 に `Reclaim` の Edit（`dropped_physical_ids`）を依頼する。L1 は旧 ID の範囲を含むファイルを、Compaction の中で読み捨てる（範囲の削除）。
- ジョブの状態と再開点は KV に永続化する。強制終了の後は、open 時にジョブ状態を読んで再開点から続ける。

- **移行の権限（v0.9 のための予約）。** 段階の変更とバックフィルのバッチは、表の世代キーに加えて、移行ジョブの所有者キー `__jobs__/<job_id>/owner`（fencing token）を読み取り集合に入れて commit する。所有者を移すときは新しい token を書くので、古い所有者のバッチや段階の変更は、表の世代が G1 のままでも競合になる。クラスタでは同じ方法で capability epoch のキー（#187 の capability intersection を確定した結果）も読み取り集合に入れ、新形式の書き込みの前に capability が確定していることを commit 条件にする。単一ノードでは所有者はローカルの 1 つで、capability は常に満たされる。lease の実装は #187 に残す。

### 10.2 保守ワーカー

- Compaction、回収、収束の要否は、L1 の保守ワーカーが**版の状態から**判断する（レベルの大きさ、削除マーカーの密度、`legacy_excluded` と `dropped_physical_ids` の有無）。要求を別に記録しなくても、再起動後に版を見れば同じ要求が再発見される。
- 移行ジョブは Compaction を呼ばない。上位レイヤーが渡すのは「進めてよい」というヒントだけである。
- Compaction の失敗はワーカーが記録して再試行する。manifest の失敗（§5.1）だけは再試行せず、停止状態にする。

### 10.3 同期 API との関係

- 移行ジョブと保守ワーカーは背景のワーカーで実行し、`flush` / `close` などの同期 API の中でバッチを実行しない。同期 API に時間枠を与えて「残り時間で次のバッチを始めるか」を判断する方式は、1 回の同期で枠を超えうるため採らない。
- `flush` は自分の MemTable の耐久化（Flush の Edit の同期）だけを待つ。
- `close` は実行中のバッチを中止（トランザクションの abort）して待ち、収束（§5.7）を行う。中止したバッチは次の open で再開点から続く。`close` の所要時間は、収束と abort の時間で決まり、移行の残量には依存しない。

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

### 11.2 r1 の設計レビュー（[PR #60](https://github.com/alopex-db/docs/pull/60)）

| 重大度 | 指摘 | 原因 | r2 の規則 |
|---|---|---|---|
| Blocker | 二重書きの宛先が旧行と衝突する | 確定点（キー空間に世代がない） | §7.1 物理 ID を L3 が割り当てる、§8.1 新旧は別の物理 ID |
| Blocker | 旧形式の writer を止める時点とバックフィル完了条件がない | 確定点 | §10.1 段階はスキーマ世代、G1 の commit で旧 writer は競合、全範囲完了が切り替えの前提 |
| Blocker | 出力より下だけでは削除済みの値が復活する | 保持 | §5.4 入力以外の全ファイルを検査、§5.2 確定時に基準版を検証 |
| Blocker | 単体コンテナとサイドカーのどちらから再生するか一意に決まらない | 単一ファイルの正本 | §3.3、§5.7 通番による正本の判定と退役の順序、§5.5.2 旧形式からの最初の版 |
| High | VersionEdit と論理トランザクションで確定の責任が分かれている | 確定点 | §3.1、§5.3 取り込みは commit 記録で確定、§6.1 commit パイプライン、§5.1 `FileKind` |
| High | `replace_file` の再利用だけでは名前の永続化が完了しない | 単一ファイルの正本（耐久化の責任） | §5.8 `LsmFs::publish` が親ディレクトリを同期し、失敗時の扱いを定める |
| High | CURRENT を Edit ごとの確定位置にするのは独自の選択 | 単一ファイルの正本（耐久化の責任） | §5.1 CURRENT は manifest 名だけ、末尾の切り詰め、失敗時の停止、ファイル番号 |
| High | 世代の検証と書き込みの確定を直列化する | 確定点 | §7.2 依存の登録、§7.3 世代キーを読み取り集合に含め同じ直列化区間で検証 |
| High | バッチの開始判定は同期 API の最大時間を保証しない | 確定点（保守と移行の所有者） | §10.2、§10.3 背景ワーカー、close は abort して待つ |
| High | 2 世代という上限を誰が守るか | 確定点 | §7.4 読み手は無制限（MVCC）、書き手は現在の世代だけ、キャッシュ容量は別、表ごとの世代 |
| High | 共有キャッシュへ載せてよいかは三つ組からは判定できない | 確定点 | §9.2 確定済みの内容だけ、`content_ts` で識別、ローカル・rollback は隔離、ロードは元の時刻に登録 |
| High | 旧版に勝っても #920 の改善を失っている場合がある | 検証 | §13.4 旧版・#920・再実装の三者比較、条件と許容幅を事前に固定 |
| High | v0.9 用の保持・再生契約がローカル世代だけでは足りない | 保持 | §3.2、§6.3 保持者の登録、§6.4 外部時刻と適用位置、§6.5 物理変更は CommitDelta に出さない |
| High | RowID 配置の主キー範囲には連続した物理範囲がない場合がある | 確定点（L4 の契約） | §8.2 `KeyAccessPlan`、逆引き、`ExternalRowId::Raw` |
| High | GC の安全点はタイムスタンプの数値だけでは保持できない | 保持 | §6.2 時刻・pin・SuperVersion を 1 つの操作で取得、§6.3 下限は L2、回収の判断は L6、物理回収は L1 |
| Medium | M1 の失敗原因はまだ仮説 | 検証 | §11.1 M1 を仮説と明記、§13.3 適合試験 |
| Low | 起動時の一時保持と常設キャッシュの上限を区別する | 単一ファイルの正本（旧形式の入力） | §1 の事実を訂正、§5.5.2 旧形式ごとに集合・配置・退役を表すもの、§5.6 起動時も上限に従う |

### 11.3 r2 の再レビュー（[PR #60 review 6344108822](https://github.com/alopex-db/docs/pull/60#pullrequestreview-6344108822)）

| 重大度 | 指摘 | 原因 | r3 の規則 | 最悪の割り込み手順 |
|---|---|---|---|---|
| Blocker | WAL が参照する確定済み取り込みファイルを再生前に消す | ファイル状態の分類が 1 つでない | §3.4 削除と退役の契約、§5.5.1 ファイル状態分類とリカバリの順序、§5.3 `max_ingest_lsn` による冪等性 | §13.6 W1 |
| Blocker | Converge の記録が正本の判定を反転させる | 物理版と論理履歴の混同 | §3.3 `phys_seq` と `commit_lsn` の分離、正本が切り替わる原子点、§5.7 収束・WAL の退役・prune | §13.6 W2 |
| Blocker | 出力の範囲での再検査が、空の出力や範囲外のキーを見逃す | 古い版の源を列挙していない | §5.4 4 つの源、§5.2 入力範囲での再検査と FIFO の Flush | §13.6 W3 |
| Blocker | WAL の退役で Changefeed の再開に必要な差分履歴が失われる | 保持するものを区別していない | §6.5 論理差分ログを commit と同じ確定点で KV に書く、§3.2 `changelog_floor` | §13.6 W4 |
| High | 期限超過ですべての保持者を外すと未解決 txn の履歴を失う | 保持者ごとの解除権限がない | §3.2 種別ごとの解除権限と証拠、`gc_safe_point` の単調性、復元後に回収を開始、§6.3 | §13.6 W5 |
| High | 外部 read_ts と下限の比較では follower の適用待ちを表せない | 適用位置を ReadView に結んでいない | §6.2 `RangeReadRequirement` と `ReadError`、§6.4 | §13.6 W6 |
| High | 表世代の OCC では migration owner と capability epoch を検証できない | 権限の証拠が commit 条件にない | §10.1 所有者の fencing token と capability epoch を読み取り集合に入れる | §13.6 W7 |
| High | 要求 ID と結果の保存だけでは二重実行を防げない | 要求記録が直列化点にない | §6.4 要求記録の契約 | §13.6 W8 |
| High | TxnKind と二重書きの除外だけでは正規の CommitDelta が決まらない | 差分の内容の所有者がいない | §6.5 L4 が正規形を作り、L2 が永続化と順序を持つ | §13.6 W9 |
| High | 可視条件の不等号が逆 | 公開の規則がない | §6.1 `commit_ts <= read_ts`、`visible_ts` は適用の後、結果不明時の停止 | §13.6 W10 |
| Medium | 正常対照でキャッシュを温めている | 試験手順 | §13.3 対照と破損を独立したコピーで行い、実際の read を観測 | — |
| Medium | 10 回の反復と p99 の標本単位が未分離 | 試験手順 | §13.4 run 内の観測数、run 間の集計と信頼区間、退行の向き、保留の規則 | — |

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

- `FaultInjectingFs` で、Flush・Compaction・取り込み・収束・回収・manifest の切り替え・prune の各段階（一時ファイル作成、書き込み、同期、公開、親ディレクトリの同期、manifest 追記、`CURRENT` の公開、入力削除、WAL の退役、サイドカーの各削除）に、失敗・遅延・強制終了を注入する。再オープン後の内容と論理差分ログが、注入前の確定状態と一致すること。
- 取り込みの途中（staging 書き込み後・commit 記録前、commit 記録後・版の導入前）で停止し、再オープン後に前者では見えず回収され、後者では見えること。導入の前に始まった読み手からは、どちらでも見えないこと。導入済みの取り込みファイルを Compaction で置き換えた後に停止し、再生で二重に導入されないこと。
- §5.7 の停止点の表のすべてで停止し、§3.3 の規則が正しい基底と末尾を選ぶこと。特に、Converge の記録の直後、prune の各削除の直後、同じ物理状態のまま WAL にだけ commit を追加した後を含める。正常に収束したコンテナを別のディレクトリへ単体でコピーして開き、全件と論理差分ログを照合すること。
- Changefeed の有効なカーソルを保持したまま、変更 → 収束 → WAL の退役 → 単体コピー → 再開を行い、カーソル以降の差分が順序とトランザクション境界を保って得られること。
- 削除マーカーを除去する Compaction で、出力が 0 件になる場合と、除去したキーが出力の範囲の外にある場合に、計画後・確定前に古い版を含むファイルが加わる順序を注入し、確定が拒否されること。
- 永続的な保持者を持つ DB を強制終了し、再オープン時に保持者の復元より前に回収が始まらないこと。`gc_safe_point` より古い `hold` と `begin_at` が拒否されること。
- v0.8.x の各形式（§5.5.2 の表）の fixture を開き、旧版の読み手と同じ内容が読めること。判別できない fixture では、ファイルを消さずに open が失敗すること。
- ファイル記述子の上限を下げた状態で open し、成功した場合は全キーが読めること、読めない場合はエラーになること。

### 13.2 並行性

- 移行の各段階（G0→G1、G1 のバックフィル中、G1→G2、G2→G3）と、INSERT、主キー更新、DELETE、0 件の UPDATE / DELETE、UPSERT、MERGE、COPY、HNSW の upsert を並行に走らせる。各トランザクションが開始時の世代で一貫した結果を得るか、再試行できる競合になること。旧世代の読み手が、新配置の行を読まないこと。
- 長い読み取り（pin）を保持したまま Flush・Compaction・移行の回収を進め、読み取りの結果が変わらないこと。
- HNSW を変更して rollback するトランザクションと、同じインデックスを読むトランザクションを並行に走らせ、後者が未確定のラベルを見ないこと。
- 整数の最小値・最大値、DECIMAL、NULL、降順 LIMIT の範囲境界と、`KeyAccessPlan` の 3 種類を RowCodec の単体試験で確認すること。
- HTTP、Python、CLI の各公開面で、同じ行が同じ ID で往復すること。

### 13.3 破損検出（M1）

M1 の失敗原因は仮説の段階なので、次の観測を別々に行う試験で切り分ける。正常な対照で読んだブロックがキャッシュに残ると、破損させた後もディスクを読まずに正常な結果を返せるので、対照と破損は**独立したコピー**で行う。

1. 同じ fixture から 2 つのコピー A、B を作る。
2. A で、固定したキーについて L1 の診断 API からファイル番号・ブロック・オフセットを特定し、正常に読めることを確かめる（対照）。
3. B を、A とは別のプロセスで開く前に、特定したオフセットのバイトを破損させる。
4. B を開いてキーを読み、`FaultInjectingFs` の読み取り記録と CRC 検査の計数で、(a) 対象オフセットの実際の read が起きたこと、(b) CRC エラーが返ること、(c) 走査が早期に止まって対象に到達しなかった場合は、それが到達しなかったこととして区別して報告されること、をそれぞれ確認する。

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

- 状態を分けて測る: 新規作成、移行中、移行後 / cold、warm / 単独、並行負荷あり、長い読み取りの保持あり。
- **反復と集計。** 10 回の run は互いに独立したプロセスで、準備 3 回の後に行う。分位点（p50 / p99）は各 run の中の観測から求め、10 run の値の中央値と、ブートストラップによる 95% 信頼区間を報告する。1 run の観測数が 1,000 未満の用途では p99 を判定に使わない（保留とする）。1 run 1 回の用途は 10 run の中央値と最小・最大だけを報告する。
- **許容幅。** 退行の向きに対して、再実装の中央値が #920 の中央値から 5% 以内、判定に使える p99 は 10% 以内であり、どちらも v0.8.17 より悪くないこと。信頼区間が許容幅の境界をまたぐ場合は合格にも不合格にもせず保留とし、run を増やして測り直す。許容幅を超える用途があれば、その用途の配置（§12）を直すまで #920 をマージしない。

### 13.5 品質ゲート

- 該当モジュールを含むすべての機能構成で、MSRV と最新の安定版 Rust の両方で `cargo clippy -- -D warnings` を通す。

### 13.6 規則に対する最悪の割り込み手順

r2 の再レビューの Blocker と High について、r3 の規則を守ったうえで考えられる最悪の実行順を時刻順に並べ、望ましくない結果が起きないことを示す。

**W1 取り込みファイルの回復（Blocker）**

1. txn T が取り込みファイル F を staging 名で書く。F は T の `pending_outputs` にある（§5.3 手順 1）。
2. T の commit 記録（`commit_lsn = 100`、`FileIngest F`）が同期される。
3. Ingest の Edit の前に強制終了する。
4. 再オープン: 基底の版を復元する。F は版にない。
5. WAL の `flushed_lsn` より後を読み、`FileIngest F`（100 > `max_ingest_lsn`）を見つけ、F を Pending にする（§5.5.1 手順 3）。
6. 再生で F を導入し、`max_ingest_lsn = 100` を同期する（手順 5）。
7. 状態分類と削除は手順 6 で初めて行われ、F は Live なので消えない。

変形: F を導入した後、Compaction が F を G に置き換えて F を削除し、Flush の前に停止する。WAL には lsn 100 の記録が残るが、版の `max_ingest_lsn = 100` なので再生は何も導入しない。F が今ないことは判断に使わない。

**W2 単一ファイルの正本（Blocker）**

1. 物理状態 10、`flushed_lsn = 500`。収束でコンテナを `phys_seq = 10` として公開し、親ディレクトリを同期する（原子点。`C = 10`）。
2. サイドカーに Converge の記録を追記する。`phys_seq` は 10 のまま（`S = 10`）。
3. commit が lsn 501〜510 を WAL に書く。物理状態は変わらない。
4. 強制終了する。
5. 再オープン: `S = C = 10` なのでコンテナが基底。WAL の 500 より後（501〜510）をすべて再生する。

変形 1（prune 中）: commit を止め、Flush で物理状態 11（`flushed_lsn = 510`）、収束でコンテナを 11 として公開、`flushed_lsn` と WAL の最後（510）の一致を照合した後、`lsm.wal` を削除した直後に停止する。コンテナが基底で、再生すべき記録は照合済みでない。manifest を削除した直後に停止しても同じ。

変形 2: 公開の後、Converge の記録の前に停止する。`S = C` でコンテナが基底になり、サイドカーの古いセクション参照は使われない。収束中は物理変更の経路を収束が占有しているので、公開と Converge の記録の間にサイドカーの物理状態が進むことはない。

**W3 削除マーカー（Blocker）**

1. MemTable M1 に `k@30`、M2 に削除マーカー `k@50` がある（M1 が古い）。
2. FIFO の規則で、M1 の Flush（SST U、`k@30` を含む）が導入されるまで、M2 の Flush（SST T）は導入されない。
3. Compaction の計画（基準 `phys_seq = 20`）は入力 {T}。入力以外の U が `k` を含むので、削除マーカーは残す（条件 2）。
4. 並行して U を含む Compaction が V を出力し、`phys_seq = 21` で導入する。
5. 手順 3 の Compaction の確定時、`phys_seq = 20` 以降に加わった V のキー範囲が入力 T のキー範囲と重なり、`smallest_ts <= 50` なので、確定を拒否する（§5.2 手順 3）。出力が空でも、`k` が出力の範囲外でも、入力の範囲で調べるので同じ。

M1 が M2 より後に導入される順序は FIFO の検証で起きない。`k@30` を MemTable に持つ M3 が M2 より新しいことも、commit 順の採番で起きない。WAL の再生で `k@30` が戻ることは、`commit_lsn(k@30) < commit_lsn(k@50) <= flushed_lsn` なので起きない。

**W4 Changefeed の再開（Blocker）**

1. Changefeed のカーソルが A（`commit_ts = 100`）で、保持者として 100 を宣言している（永続）。
2. B（110）と C（120）が commit される。それぞれの差分が `__changelog__/110`、`__changelog__/120` に、commit と同じ確定点で書かれる。
3. Flush と収束で WAL を `flushed_lsn` まで退役させ、prune して単体コンテナにする。
4. コンテナを別の場所にコピーして開く。保持者を復元してから回収が始まるので、`changelog_floor = 100` が守られる。
5. カーソル 100 から `__changelog__/` を読むと、B と C が commit 順に、1 エントリ 1 トランザクションの境界つきで得られる。

保持の上限を超えた場合、所有者が gap を永続化してから保持者を外す。購読者はカーソルの位置で gap を受け取り、欠けた差分を黙って飛ばすことはない。

**W5 保持の解除（High）**

1. 分散 txn D が prepare 済みで、時刻 200 を保持している。
2. 保持の上限を超える。D は `DistributedTxn` なので期限では外れない。L2 は警告を出し、新しい書き込みを制限する。
3. 調停者が abort を決めて永続化した後、`release(D, TxnResolved)` が通る。決定キーが確定していなければ拒否する。
4. 別の要求が `hold(150)` または `begin_at(150)` を試みる。`gc_safe_point = 180` なら、比較と登録が同じロックの下なので拒否される。
5. 再起動直後に回収が走ることはない。保持者の復元が終わるまで `authorize_gc` は前回の永続値を返す。

**W6 follower の適用待ち（High）**

1. 先行 commit が Range 7 の index 30 で適用される予定。follower の適用位置は 29。
2. 読み手が `begin_at(read_ts, [{range 7, epoch 3, min_applied_index 30}])` を呼ぶ。
3. L2 は `visible_ts` 時点の適用位置（29）を、SuperVersion の取得と同じロックの下で読み、`NotYetApplied` を返す。上位は待つ。
4. その間に配置が変わり epoch が 4 になると、`EpochMismatch` を返す。上位は経路を引き直す。index の数値だけを比べることはない。

**W7 移行の所有者（High）**

1. 所有者 A（token 5）がバッチを始め、所有者キーを読み取り集合に入れる。
2. lease が B に移り、所有者キーに token 6 が時刻 300 で書かれる。表の世代は G1 のまま。
3. A のバッチの commit（時刻 310）は、読み取り後に所有者キーが書かれているので競合になる。段階の変更も同じ。

**W8 再送要求（High）**

1. 要求 R の初回が応答を失い、クライアントが再送する。初回の実行がまだ commit されていない。
2. 初回と再送がどちらも `__requests__/R` を「なし」と読み、どちらも書き込み集合に入れる。
3. 先に commit した方だけが確定する。後の方は、読んだ後に同じキーが書かれているので競合になる。
4. 再試行した方は記録を読み、`payload_hash` が一致すれば記録した結果を返す。変更は 1 回だけ確定する。

**W9 正規の CommitDelta（High）**

1. txn が行 x を INSERT → UPDATE → DELETE し、行 y を UPDATE し、表 t に列を追加する。
2. L4 は x の before（なし）と after（なし）からエントリを出さない。y は before と after の 1 件、DDL は文の順に 1 件を出す。
3. 一括投入では、取り込む範囲の既存の行を読み取り集合に入れて before を得る。ファイルの番号と範囲だけから差分を作らない。
4. L2 はこれを 1 エントリとして commit と同じ確定点で書く。スナップショットの差（commit 前後の `ReadView` の差）と一致することを §13.2 で照合する。

**W10 可視性（High）**

1. commit_ts 20 の commit が WAL に同期され、MemTable への適用中に失敗する。
2. `visible_ts` は 10 のまま進まない。`read_ts = 10` の読み手は commit_ts 20 の版を見ない（`20 <= 10` が偽）。
3. L2 は停止状態になり、以降の commit を受け付けない。再オープンで WAL を再生し、commit_ts 20 を含む状態に揃える。呼び出し元は結果不明を受け取り、要求記録で結果を確かめられる。

## 14. 決定事項

| # | 論点 | 決定 | 理由 |
|---|---|---|---|
| 1 | 確定点 | 論理変更は L2 の commit 記録、物理変更は L1 の版記録。物理変更は論理内容を変えない | r1 は両方が可視性を決めており、取り込みや索引の途中状態が見えた。RocksDB も、取り込みファイルの可視性は seqno（WAL 側）で、MANIFEST はファイル集合だけを持つ |
| 2 | 版記録 | `VersionEdit` の追記列。`CURRENT` は manifest 名だけを指し、切り替え時だけ書く | RocksDB、Pebble と同じ。Edit ごとに `CURRENT` を書く方式は、Edit とポインタの間の停止、失敗した Edit の巻き込みを規定する必要があり、同期回数も増える |
| 3 | 単一ファイルの Compaction | 運転中はサイドカー、収束で `.alopex` へ書く現行方式を維持し、正本は物理状態の通番と論理履歴の位置で決める（§3.3） | セクション置換型の Compaction は空き領域管理という別の不変条件を持ち込むため、本書の範囲外とする |
| 4 | 行配置の移行方式 | 新しい物理 ID + 段階をスキーマ世代として commit + バックフィル + `gc_safe_point` 後の回収 | TiDB の物理 ID と DDL reorg、F1 の中間状態と同じ。同じ物理キー空間での付け替えは旧世代の読み手と衝突する |
| 5 | スキーマ世代の検証 | 表ごとの世代キーを、依存した表について読み取り集合に入れる | 検証と commit が同じ直列化区間になり、0 件更新も検証できる。別の検証フックを持たずに済む |
| 6 | 保持 | `RetentionRegistry` に保持者を登録し、L2 が保持の対象ごとの下限（`mvcc_floor`、`changelog_floor`）と `gc_safe_point` を一か所で計算する | v0.9 の Changefeed、分散トランザクション、Range 複製が同じ仕組みに載る。読み手がいないときに下限が現在時刻まで進んで履歴を失うことがない |
| 7 | ファイル操作境界 | L1 内部の `LsmFs` trait が名前の耐久化まで保証する | 本番と故障注入で同じコードを通せる。現行コードにはファイル操作の抽象がないため新設する |
| 8 | 互換の対象 | 公開版（v0.8.17 以前）の形式だけ。#920 の未公開ブランチが書いた `int_pk` / `int_pk_migrating` は対象外 | 互換の約束は公開版で保存したデータに対するもの。未公開ブランチの形式を残すと、旧配置と同じ物理キー空間での付け替えが再び必要になる |
| 9 | カタログ解決のコスト | 世代をキーにした共有キャッシュ + `SchemaSnapshot` は表ごとに初回だけ解決 | キャッシュに当たれば追加コストは世代の比較 1 回、という見込みは仮説で、§13.4 の三者比較で確認する |
| 10 | 同期 API と移行 | 移行と保守は背景ワーカー。同期 API は時間枠でバッチを実行しない | 1 回の同期 I/O で枠を超えうるため、枠では最大時間を保証できない |
| 11 | 削除と退役 | 消せるものごとに「まだ要る」と表明する持ち主を列挙し、すべての表明が外れたときだけ消す。リカバリは再生の後にだけ消す | r2 の Blocker はすべて、持ち主の同意なしに消したことから出た。RocksDB の obsolete file の判定と `min_log_number_to_keep`、Pebble の WAL の回収と同じ形 |
| 12 | 正本の判定 | 物理状態の通番と論理履歴の位置を分け、基底を選んでから末尾を再生する | 物理状態を変えない記録（収束の確認、WAL だけの commit）で判定が崩れないようにする |
| 13 | 差分の履歴 | 論理差分ログを commit と同じ確定点で KV に書き、Changefeed の保持者で回収を止める | WAL に依存すると、収束や退役で再開に必要な履歴が失われる。KV にあればコンテナに入る |
| 14 | 保持の解除 | 保持者の種別ごとに解除できる者と証拠を決め、`gc_safe_point` は永続化して単調にする | Changefeed の gap と、分散 txn の解決は意味が違う。下限が過去に戻ると回収済みの版を読もうとする |
| 15 | 可視性の公開 | `commit_ts <= read_ts`、`visible_ts` は適用の後に進め、結果不明なら停止して再生で揃える | 同期後の適用失敗で部分状態を見せないため |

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
| [alopex-db-design-spec.md](../concepts/alopex-db-design-spec.md) | §3.1 LSM-Tree Storage Engine | 版記録（manifest、`CURRENT`、`VersionEdit`、リカバリ、TableCache）を本書 §5 に合わせる。§3.1.2 の「最下層では削除マーカーを即時除去」を §5.4 の条件に改める |
| 同上 | §3.2 Transaction Manager | commit パイプライン、`ReadView`、保持の契約を本書 §6 に合わせる |
| [file-format-comparison.md](../tech/file-format-comparison.md) | Alopex 単一最終ファイル方針 | 変更なし。本書 §5.7 から参照する |
| alopex リポジトリ `docs/single-file-convergence.md` | 起動時の判定 | 「`lsm.wal` の有無」を §5.7 の通番による判定に改める（実装時） |

## 17. 非目標

- セクション置換型の Compaction（決定 3）。
- クラスタ層の Range 分割・移動、Changefeed の配送、分散トランザクションの協調そのもの。本書は、それらが載る確定点・保持・時刻・適用位置の境界だけを定める（§6.4）。
- 物理キー形式のバイト列の変更。`CanonicalRowKey` の形式は維持し、`table_id` の位置の意味を物理 ID にする。

## 18. 実装順

1. L1: `LsmFs`（耐久化を含む）、版記録と `CURRENT`、物理変更の確定手順、ファイル状態分類と `pending_outputs`、リカバリの順序、正本の規則と収束・prune、旧形式からの取り込み、TableCache。B1・B3 と §13.1。
2. L2: commit パイプラインと `visible_ts`、`ReadView` と SuperVersion、`RetentionRegistry` と `gc_safe_point`、取り込みの確定、論理差分ログ、要求記録。§13.1 の取り込み・保持者と §13.2 の pin。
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
