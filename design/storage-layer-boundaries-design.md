# ストレージ層の境界設計 (Storage Layer Boundaries)

> Status: **Draft r2 (設計提案)** / 2026-12-15
> 対象: alopex-core / alopex-sql / alopex-embedded / alopex-server / alopex-py（Alopex DB v0.9.0）
> 起点: [alopex#920](https://github.com/alopex-db/alopex/issues/920)（読み書き経路と用途別ストレージ配置の最適化）と[そのレビュー](https://github.com/alopex-db/alopex/issues/920#issuecomment-7719794003)
> 改訂: r1 に対する[設計レビュー](https://github.com/alopex-db/docs/pull/60)の 17 件を原因ごとにまとめ、確定点・保持・単一ファイルの正本の 3 点を決め直した（§3、§11.2）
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
| **最適化はレイヤーの内側** | 用途別の配置やキャッシュは、そのデータを所有するレイヤーの内側で行い、外向きの契約は変えない |

## 3. 中心となる 3 つの決定

### 3.1 確定点を 1 つにする

ストレージに起きる変更を 2 種類に分け、それぞれの確定点を 1 つに決める。

| 種類 | 例 | 確定点 | 確定するもの |
|---|---|---|---|
| 論理変更 | DML、DDL、移行のバックフィル、索引の更新、ジョブ状態の更新、一括投入したファイル・列セグメント・overflow の公開 | L2 の commit 記録（WAL に同期した 1 レコード） | `commit_ts` と、その時刻で見えるようになる内容の全部 |
| 物理変更 | MemTable の Flush、Compaction、単一ファイルへの収束、旧ファイル・旧物理 ID の回収 | L1 の版記録（manifest に同期した 1 Edit） | どのファイルがどのレベルに有効か。論理内容は変えない |

この分け方から次が導かれる。

- **論理変更に属するファイルは、commit 記録が確定するまで版に入らない。** 一括投入の整列済み SSTable、列セグメント、overflow は、一時名で書いて同期し、最終名へ公開しておく（版にないので見えない）。commit 記録は `FileIngest`（ファイル番号、種類、キー範囲）を含み、L1 への版の導入は commit 記録の同期後に commit パイプラインの中で行う（§5.3、§6.1）。commit 記録がなければ、そのファイルは孤立物として回収される。
- **スキーマ世代の検証と commit は同じ直列化点で行う。** 世代を KV のキーとして持ち、DML が依存した表の世代キーを読み取り集合に入れる。DDL は世代キーを書く。通常の書き込み競合の検出がそのまま世代の不一致を検出する（§7.3）。
- **行配置の移行は、新しい物理 ID への論理変更として行う。** 新旧の配置は別の物理キー空間を持ち、旧世代の読み手が見るキーを新世代の書き込みが上書きすることはない（§8.1、§10.1）。
- **移行の各段階はスキーマ世代として確定する。** 旧形式の書き手を止める時点、二重書きの開始、切り替えは、すべて世代の commit で、古い世代で始めた書き手は commit 時に競合になる（§10.1）。

### 3.2 保持の契約

古い版（削除マーカー、上書きされた値、旧物理 ID のデータ、退役したファイル）を回収してよい下限を `retention_floor` と呼び、L2 だけが計算する。

```text
retention_floor = min( 現在の確定時刻,
                       読み取りの pin,
                       永続的な保持者（Changefeed の checkpoint、未解決の分散トランザクション、
                                      Range の複製・スナップショット転送、バックアップ） )
```

- 保持者は L2 の `RetentionRegistry` に種類・識別子・時刻を登録する。読み取りの pin は揮発性、それ以外は KV に永続化し、再起動後に再登録される。読み手がいなくても、永続的な保持者がいれば下限は進まない。
- L1 は `retention_floor` の数値を受け取って削除マーカーと旧版の除去を判断し（§5.4）、L6 は旧物理 ID の回収時期を判断する（§10.1）。どちらも保持者の中身を知らない。
- 物理変更と移行のバックフィルは Changefeed に論理更新として出さない。Changefeed の元は L2 の commit 記録のうち、論理的な行の変化だけである（§6.5）。

### 3.3 単一ファイルの正本規則

版記録の各 Edit に単調増加する通番（`edit_seq`）を振り、コンテナとサイドカーのどちらが正本かを通番から一意に決める。

```text
コンテナ  : { db_uuid, converged_edit_seq = C, converged_lsn }
サイドカー: { db_uuid, manifest の最後の完全な Edit の edit_seq = S, base_container_edit_seq = B }

正本 = サイドカー   if サイドカーの manifest が読め、db_uuid が一致し、S > C
       コンテナ     if S <= C（サイドカーは収束済みの残り）
       エラー        if db_uuid が不一致、B > C（サイドカーの前提のコンテナが失われた）、
                       または正本が参照するファイルが欠けている・読めない
```

退役の順序は「新しい状態が正本として耐久化され、親ディレクトリまで同期された後にだけ、古い状態を退役させる」に固定する（§5.7）。旧版の形式から最初の版を作るときは、旧形式の読み手が読んでいた集合をそのまま版にし、判別できないファイルは消さずに保全して open を失敗させる（§5.5.2）。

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
| L2 | `commit_ts` の採番、可視性、競合検出、保持の下限 | 論理変更は commit 記録の同期で一度に見え、それ以前は誰にも見えない。`retention_floor` より新しい版は回収されない | `ReadView`、`retention_floor`、`CommitDelta` | `alopex-core/src/lsm/snapshot.rs`、`txn/`、`kv/` |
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
}

/// 版の差分。1 つの Edit は 1 回の同期で全部が確定するか、何も確定しない
pub struct VersionEdit {
    pub edit_seq: u64,                  // 単調増加。§5.7 の正本判定に使う
    pub kind: EditKind,                 // Flush / Compaction / Ingest / Converge / Reclaim / Import
    pub base_edit_seq: u64,             // 計画を立てたときの版（§5.2）
    pub added: Vec<FileMeta>,
    pub removed: Vec<u64>,              // ファイル番号
    pub dropped_physical_ids: Vec<u32>, // 回収した旧物理 ID（§10.1）
    pub log_number: Option<u64>,        // この Edit で不要になった WAL の位置
    pub next_file_number: u64,
}

pub struct Version {
    pub edit_seq: u64,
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

1. 計画を、その時点の版（`base_edit_seq`）に対して立てる。
2. 出力を一時名で書いて同期し、`LsmFs::publish` で最終名へ公開する（§5.8。親ディレクトリの同期を含む）。版にないので読み手からは見えない。
3. `log_and_apply` で次を検証してから Edit を追記・同期する。**これが物理変更の唯一の確定点である。**
   - 入力のファイルがすべて現在の版に残っている（並行した Compaction に取られていない）。
   - 計画が削除マーカーや旧版の除去に使った条件（§5.4）が、現在の版でも成り立つ。具体的には、`base_edit_seq` 以降に追加されたファイルのうち、出力のキー範囲と重なり、かつ `smallest_ts` が除去した版より古いものがない。
   - 検証に失敗したら Edit を書かず、出力を孤立物として回収し、計画を立て直す。
4. 入力を参照する `Version` がなくなったら、入力ファイルを削除する。

Flush は MemTable の内容をそのまま SSTable にする物理変更である。MemTable にある版はすべて commit 記録で確定済みなので、Flush の Edit は可視性を変えない。Flush の Edit の `log_number` で、その MemTable の内容を含む WAL が不要になる。

### 5.3 取り込み（論理変更に属するファイル）

一括投入（CSV / Parquet の整列済み SSTable）、列セグメント、大きなトランザクションの overflow は、論理変更の一部として L2 が確定する。

1. ファイルを一時名で書き、同期して最終名へ公開する（版にないので見えない）。ファイル内の版の時刻は仮の値で、実際の `commit_ts` は確定時に決まる（RocksDB の取り込みファイルの global seqno と同じ扱い）。
2. トランザクションの commit で、L2 が commit パイプラインの中で `commit_ts` を採番し、`FileIngest` を含む commit 記録を WAL に書いて同期する。**ここで確定する。**
3. 同じパイプラインの中で、L1 が `EditKind::Ingest` の Edit を版に導入する。導入前に始まった読み手は、`commit_ts` が自分の読み取り時刻より新しいので見えない。
4. 2 と 3 の間で止まった場合、リカバリが WAL の commit 記録から Ingest の Edit を再適用する（ファイル番号で冪等）。2 より前に止まった場合、ファイルは版にも commit 記録にもないので孤立物として回収される。

索引への登録（L5）、カタログの更新（L3）も同じトランザクションに含める。表だけが見えて索引がない、という途中状態は存在しない。

### 5.4 削除マーカーと旧版の除去条件

Compaction は、キー `k` の版のうち、`retention_floor`（§6.3）以下で最新のものより古い版を捨ててよい。削除マーカー自体を捨ててよいのは、次の 3 つをすべて満たすときだけとする。

1. 削除マーカーの `commit_ts` が `retention_floor` 以下である。
2. 計画の基準版において、**入力以外のすべてのファイル**（レベルを問わない）のキー範囲が `k` を含まない。現行の [`compact.rs:327-347`](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/crates/alopex-core/src/lsm/compact.rs#L327-L347) が入力以外の全レベルを検査しているのと同じ条件で、「出力レベルより下だけ」には緩めない。L0 で重なる古いファイルが入力から外れた計画でも、この条件で削除マーカーは残る。
3. 確定時に §5.2 の手順 3 の検証が通る。

既存の方式設計 [alopex-db-design-spec.md §3.1.2](../concepts/alopex-db-design-spec.md) にある「最下層では削除マーカーを即時除去する」は、条件 1 と 2 を満たすときだけに改める（§16）。

### 5.5 リカバリ

#### 5.5.1 通常のリカバリ

1. §5.7 の規則で正本（コンテナかサイドカーか）を決める。
2. `CURRENT` が指す manifest を読み、完全な Edit を順に適用して `Version` を復元する。
3. 版にあるファイルの存在、大きさ、CRC を確認する。存在しない、または読めない場合は open をエラーで失敗させる。
4. 版にないファイルのうち、ファイル番号が `next_file_number` 以上の一時名・最終名を孤立物として削除する。それ以外の版にないファイルは、Edit の `removed` に記録されていれば削除し、記録がなければ消さずに `quarantine/` へ移して警告する。
5. WAL を最後の Edit の `log_number` から再生する。commit 記録に `FileIngest` があれば、Ingest の Edit を再適用する。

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
    pub db_uuid: [u8; 16],           // DB の作成時に決め、変えない
    pub converged_edit_seq: u64,     // このコンテナが表す版の edit_seq
    pub converged_lsn: u64,          // この版に含まれる最後の WAL 位置
}
```

サイドカーの manifest の先頭レコードには `db_uuid` と、前提にしたコンテナの `base_container_edit_seq` を書く。正本の判定は §3.3 の規則で行う。現行の「`lsm.wal` があればサイドカーが正」は、通番による判定に置き換える。

収束（converge）と退役の順序を固定する。

1. 正本（サイドカー）の現在の版 `S` と、`S` が含む WAL 位置 `L` を取る。
2. コンテナを一時名で書き、`converged_edit_seq = S`、`converged_lsn = L` を入れて同期する。
3. 一時名からコンテナの最終名へ公開し、**親ディレクトリを同期する**。この時点でコンテナが正本になりうる（`S <= C` になる）。
4. サイドカーの manifest に `EditKind::Converge`（`converged_edit_seq = S`）を追記して同期する。
5. 4 の後にだけ、`L` 以前の WAL を退役させる。サイドカーを残して運転を続ける場合、サイドカーは引き続き新しい Edit を書き、`S' > C` になれば再び正本になる。
6. サイドカーの削除（prune）は、ハンドルを閉じた後、`lsm.wal` → manifest → `sst/` → ディレクトリ本体の順に行う。途中で止まっても `S <= C` なのでコンテナが正本になる。

この順序で、レビューの 2 つの停止点は次のように扱われる。

| 停止点 | 状態 | 判定 |
|---|---|---|
| コンテナ V を残してサイドカーで V+1 の Flush を確定し、WAL を退役させ、収束前に停止 | `S = V+1 > C = V` | サイドカーが正本。退役した WAL の内容は V+1 の SSTable にある |
| 収束で置換した後、古いサイドカーが残ったまま停止 | `S <= C` | コンテナが正本。サイドカーの SSTable は採用しない |
| 手順 2 の途中で停止 | コンテナの一時名だけがある | 一時名は孤立物。サイドカーが正本 |

収束の受け入れ試験として、正常に収束した後のコンテナを別のディレクトリへ単体でコピーして開き、全件を元の DB と照合する（§13.1）。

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
    1. 読み取り集合（スキーマ世代キーを含む、§7.3）と書き込み集合の競合を検証する
    2. commit_ts を採番する（外部時刻が与えられていればそれを検証して使う、§6.4）
    3. commit 記録を WAL に追記して同期する   ← ここで確定
       { commit_ts, 書き込み集合, FileIngest[], 適用位置[]（§6.4）, TxnKind }
    4. MemTable に適用し、FileIngest があれば L1 に Ingest の Edit を導入する
    5. 可視化する（この commit_ts 以下の読み取りで見えるようにする）
  直列化区間を出る
```

- 手順 3 より前に失敗した場合、何も見えない。手順 3 の後に止まった場合、リカバリが WAL から手順 4 を再実行する。
- 二次インデックス、FTS、HNSW の確定済みの内容、カタログ、ジョブ状態、再開点はすべて書き込み集合に含まれる。L5 の索引登録が失敗したら commit 自体を失敗させ、表だけが見える状態は作らない。
- 物理変更（§5.2）はこのパイプラインを通らない。物理変更は論理内容を変えないので、可視性の判断に関わらない。

### 6.2 ReadView の取得

読み取りの開始は 1 つの操作で、読み取り時刻と、その時刻で読むべき MemTable と版の組をまとめて取得する。

```rust
pub struct ReadView {
    pub read_ts: u64,
    pub pin: SnapshotPin,             // Drop で解除する
    pub sv: Arc<SuperVersion>,        // { memtables, immutables, version }
}

impl Mvcc {
    /// SuperVersion の切り替え（Flush の導入）と同じロックの下で、
    /// 時刻の採番・pin の登録・SuperVersion の取得を行う
    pub fn begin(&self) -> ReadView;
    /// 外部から読み取り時刻を指定する（§6.4）
    pub fn begin_at(&self, read_ts: u64) -> Result<ReadView, TsError>;
}
```

- Flush は、新しい SSTable を含む版と、Flush 済みの MemTable を除いた MemTable 群を、新しい `SuperVersion` として同じロックの下で入れ替える（RocksDB の SuperVersion と同じ）。読み手が「古い版」と「Flush 後の MemTable」という食い違った組を持つことはない。
- `ReadView` は、それを使う最後のイテレータやキャッシュのロードが終わるまで保持する。`SnapshotPin` の Drop で pin が外れる。
- L1 は `ReadView` の中身を知らない。L1 が受け取るのは `retention_floor` の数値と、`Version` の参照カウントだけである。

### 6.3 保持の契約

```rust
pub enum RetentionHolder {
    ReadPin,                                   // 揮発。ReadView ごと
    Changefeed { feed_id: u64 },               // 永続。checkpoint の時刻
    DistributedTxn { txn_id: u128 },           // 永続。未解決の分散トランザクションの開始時刻
    RangeReplica { range_id: u64, epoch: u64 },// 永続。複製・スナップショット転送が必要とする時刻
    Backup { backup_id: u64 },                 // 永続
}

impl RetentionRegistry {
    pub fn hold(&self, holder: RetentionHolder, ts: u64) -> RetentionGuard;
    pub fn advance(&self, holder: &RetentionHolder, ts: u64);
    /// 回収してよい下限。保持者がいなければ現在の確定時刻
    pub fn floor(&self) -> u64;
}
```

- 永続的な保持者の登録・更新・解除は、KV の `__retention__/` への書き込みとして commit パイプラインを通す。再起動時に読み直して再登録する。
- `floor()` は L1 の Compaction（§5.4）と L6 の回収（§10.1）が使う唯一の値である。
- v0.9 で使う保持者（Changefeed、分散トランザクション、Range 複製）の実装はそれぞれの issue が所有する。本書は登録の型と、下限がそれらを越えて進まないことだけを定める。単一ノードで保持者を持つのは、[#508](https://github.com/alopex-db/alopex/issues/508)（単一サーバーの Changefeed の checkpoint と retention）が最初になる。保持の上限（ディスク使用量や期限）を越えた保持者は、黙って下限を進めず、保持者側にギャップとして通知して解除する（#508 の「retention 超過時は gap を明示」と同じ）。

### 6.4 外部時刻と Range の適用位置（v0.9 のための予約）

クラスタ層の実装は本書の範囲外だが、次の境界を L2 に予約し、単一ノードの実装でも型として持つ。

| 境界 | 内容 | 使う issue |
|---|---|---|
| 外部時刻 | `begin_at(read_ts)` と `commit_at(commit_ts)`。時刻の供給元（Chirps の HLC / TSO）は L2 の外にあり、L2 は単調性と `retention_floor` 以上であることだけを検証する | #187、#274 |
| 適用位置 | Raft で適用したエントリの `(range_id, epoch, applied_index)` を、そのエントリが書いた内容と**同じ commit 記録**に含める。行と適用位置が別々に確定することはなく、再適用は `applied_index` 以下を捨てることで冪等になる | #440 |
| 冪等性の記録 | 要求の識別子と結果を、変更と同じ commit 記録に含める | [#504](https://github.com/alopex-db/alopex/issues/504)、#275 |
| 保持者 | §6.3 の `Changefeed`、`DistributedTxn`、`RangeReplica` | #441、#508、#187、#440 |

### 6.5 CommitDelta と Changefeed

Changefeed の元は、commit 記録から作る論理的な変更（[#507](https://github.com/alopex-db/alopex/issues/507) の CommitDelta）だけとする。

- commit 記録は `TxnKind` を持つ。`User`（通常の DML / DDL）だけが行の変化として CommitDelta に出る。`Reorganization`（移行のバックフィル、旧物理 ID の回収）は物理配置の変更なので出さない。
- 移行中の二重書き（§10.1）で、1 つの論理的な行の変更が新旧 2 つの物理キーに書かれても、CommitDelta には L4 が論理行として 1 件だけ出す。
- Flush、Compaction、収束は commit 記録を作らないので、CommitDelta に現れない。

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

- **読み手が使う世代の数に上限はない。** 読み手は `read_ts` でカタログを読んで世代を解決するので、何世代前の定義でも MVCC で読める。読み手が見る旧世代のデータは `retention_floor` が保持する（§6.3）。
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
| 切り替え（Switched） | G2 | 新 | 新 | `retention_floor` が G2 の commit_ts を越える（旧を読む読み手と保持者がいない） |
| 回収（Cleanup） | G3 | 新 | 新 | 旧物理 ID の範囲を回収し、G3 を commit |
| 完了 | G3 | 新 | 新 | — |

- **旧形式の書き手を止める時点は G1 の commit である。** G0 で書き始めたトランザクションは、G1 の commit の後に commit しようとすると、世代キーの競合（§7.3）で失敗する。G1 の書き手は RowCodec の `write_targets` に従い、INSERT、UPDATE、DELETE、主キーの変更（旧ハンドルの削除と新ハンドルの挿入）を新旧両方に反映する。
- **バックフィルのバッチは通常の論理変更（`TxnKind::Reorganization`）である。** バッチは旧配置の範囲を読み取り集合に入れて読み、新配置へ書き、インデックスの内容と再開点を同じ commit で書く。読んだ後に通常の書き手が同じ行を変更して先に commit していれば、バッチは競合になって読み直す。新配置にすでにある行（G1 の書き手が書いたもの）は、旧配置の版より新しいので上書きしない。
- **切り替えの前提は全範囲の完了である。** 再開点が範囲の終わりに達していなければ G2 を commit しない。
- **旧物理 ID の回収は、旧を見る読み手と保持者がいなくなってからである。** L6 は `retention_floor` で時期を判断し、L1 に `Reclaim` の Edit（`dropped_physical_ids`）を依頼する。L1 は旧 ID の範囲を含むファイルを、Compaction の中で読み捨てる（範囲の削除）。
- ジョブの状態と再開点は KV に永続化する。強制終了の後は、open 時にジョブ状態を読んで再開点から続ける。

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
| B1 | 廃棄記録の書き込み失敗後、削除した値が再オープンで戻る | §5.1 版記録だけが有効集合を決める、§5.2 確定は 1 回で計画時と確定時の版を検証、§5.4 削除マーカーは入力以外の全ファイルと `retention_floor` で判断、§5.7 正本は通番で決める |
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

- `FaultInjectingFs` で、Flush・Compaction・取り込み・収束・回収・manifest の切り替えの各段階（一時ファイル作成、書き込み、同期、公開、親ディレクトリの同期、manifest 追記、`CURRENT` の公開、入力削除、WAL の退役）に、失敗・遅延・強制終了を注入する。再オープン後の内容が、注入前の確定状態と一致すること。
- 取り込みの途中（ファイル公開後・commit 記録前、commit 記録後・版の導入前）で停止し、再オープン後に前者では見えず、後者では見えること。導入の前に始まった読み手からは、どちらでも見えないこと。
- §5.7 の停止点（収束の各手順の間）すべてで停止し、通番による判定が正しい正本を選ぶこと。正常に収束したコンテナを別のディレクトリへ単体でコピーして開き、全件を照合すること。
- v0.8.x の各形式（§5.5.2 の表）の fixture を開き、旧版の読み手と同じ内容が読めること。判別できない fixture では、ファイルを消さずに open が失敗すること。
- ファイル記述子の上限を下げた状態で open し、成功した場合は全キーが読めること、読めない場合はエラーになること。

### 13.2 並行性

- 移行の各段階（G0→G1、G1 のバックフィル中、G1→G2、G2→G3）と、INSERT、主キー更新、DELETE、0 件の UPDATE / DELETE、UPSERT、MERGE、COPY、HNSW の upsert を並行に走らせる。各トランザクションが開始時の世代で一貫した結果を得るか、再試行できる競合になること。旧世代の読み手が、新配置の行を読まないこと。
- 長い読み取り（pin）を保持したまま Flush・Compaction・移行の回収を進め、読み取りの結果が変わらないこと。
- HNSW を変更して rollback するトランザクションと、同じインデックスを読むトランザクションを並行に走らせ、後者が未確定のラベルを見ないこと。
- 整数の最小値・最大値、DECIMAL、NULL、降順 LIMIT の範囲境界と、`KeyAccessPlan` の 3 種類を RowCodec の単体試験で確認すること。
- HTTP、Python、CLI の各公開面で、同じ行が同じ ID で往復すること。

### 13.3 破損検出（M1）

M1 の失敗原因は仮説の段階なので、次の 4 つを別々に観測する試験で切り分ける。

1. 固定したキーについて、L1 の診断 API で、それを含むファイル番号とブロックを特定する。
2. ブロックキャッシュと TableCache を空にする。
3. 正常な状態で、そのキーを読めること（対照）。
4. 特定したブロックのバイトを破損させ、(a) 走査がそのブロックに到達したこと、(b) CRC エラーが返ること、(c) 走査が早期に止まってブロックに到達しない場合は、それが到達しなかったこととして区別して報告されること、をそれぞれ確認する。

### 13.4 性能計測

- 比べるのは 3 つ: 公開版 v0.8.17、#920 の実装（`77cb4b6b`）、本設計による再実装。同じビルド条件（release、同じ Rust のバージョンと機能フラグ）、同じデータ、L7 の公開 API だけを使い、各文の結果の値と件数を正解集合とすべて照合する。
- 旧版データの生成は計測とは別の手順にし、各版が自分の形式で開く。移行の進み具合はジョブ状態で判定する。
- 用途ごとの指標:

| 用途 | 指標 |
|---|---|
| 点検索 | p50 / p99、TableCache のロック待ち、ファイルの再オープン回数 |
| 範囲走査・降順 LIMIT | rows/s、マージするファイル数、pin の保持時間 |
| 列検索 | 枝刈りしたセグメント数、読み取りバイト数 |
| 全文検索 | posting の読み取り数、上位の順位の一致 |
| ベクトル検索 | 世代更新後の再ロード時間、recall@10 |
| 大きなトランザクション | overflow の書き込みバイト数、commit の p99 |
| 一括投入 | rows/s、二重書き・索引・版記録の同期回数 |

- 状態を分けて測る: 新規作成、移行中、移行後 / cold、warm / 単独、並行負荷あり、長い読み取りの保持あり。
- 反復は、準備 3 回の後に 10 回測り、中央値と p99 を報告する。許容幅は事前に固定する: 再実装の中央値は、どの用途でも #920 の中央値から 5% 以内、p99 は 10% 以内とし、v0.8.17 より遅くならないこと。これを超える用途があれば、その用途の配置（§12）を直すまで #920 をマージしない。

### 13.5 品質ゲート

- 該当モジュールを含むすべての機能構成で、MSRV と最新の安定版 Rust の両方で `cargo clippy -- -D warnings` を通す。

## 14. 決定事項

| # | 論点 | 決定 | 理由 |
|---|---|---|---|
| 1 | 確定点 | 論理変更は L2 の commit 記録、物理変更は L1 の版記録。物理変更は論理内容を変えない | r1 は両方が可視性を決めており、取り込みや索引の途中状態が見えた。RocksDB も、取り込みファイルの可視性は seqno（WAL 側）で、MANIFEST はファイル集合だけを持つ |
| 2 | 版記録 | `VersionEdit` の追記列。`CURRENT` は manifest 名だけを指し、切り替え時だけ書く | RocksDB、Pebble と同じ。Edit ごとに `CURRENT` を書く方式は、Edit とポインタの間の停止、失敗した Edit の巻き込みを規定する必要があり、同期回数も増える |
| 3 | 単一ファイルの Compaction | 運転中はサイドカー、収束で `.alopex` へ書く現行方式を維持し、正本は通番で決める | セクション置換型の Compaction は空き領域管理という別の不変条件を持ち込むため、本書の範囲外とする |
| 4 | 行配置の移行方式 | 新しい物理 ID + 段階をスキーマ世代として commit + バックフィル + `retention_floor` 後の回収 | TiDB の物理 ID と DDL reorg、F1 の中間状態と同じ。同じ物理キー空間での付け替えは旧世代の読み手と衝突する |
| 5 | スキーマ世代の検証 | 表ごとの世代キーを、依存した表について読み取り集合に入れる | 検証と commit が同じ直列化区間になり、0 件更新も検証できる。別の検証フックを持たずに済む |
| 6 | 保持 | `RetentionRegistry` に保持者を登録し、L2 が `retention_floor` を一か所で計算する | v0.9 の Changefeed、分散トランザクション、Range 複製が同じ仕組みに載る。読み手がいないときに下限が現在時刻まで進んで履歴を失うことがない |
| 7 | ファイル操作境界 | L1 内部の `LsmFs` trait が名前の耐久化まで保証する | 本番と故障注入で同じコードを通せる。現行コードにはファイル操作の抽象がないため新設する |
| 8 | 互換の対象 | 公開版（v0.8.17 以前）の形式だけ。#920 の未公開ブランチが書いた `int_pk` / `int_pk_migrating` は対象外 | 互換の約束は公開版で保存したデータに対するもの。未公開ブランチの形式を残すと、旧配置と同じ物理キー空間での付け替えが再び必要になる |
| 9 | カタログ解決のコスト | 世代をキーにした共有キャッシュ + `SchemaSnapshot` は表ごとに初回だけ解決 | キャッシュに当たれば追加コストは世代の比較 1 回、という見込みは仮説で、§13.4 の三者比較で確認する |
| 10 | 同期 API と移行 | 移行と保守は背景ワーカー。同期 API は時間枠でバッチを実行しない | 1 回の同期 I/O で枠を超えうるため、枠では最大時間を保証できない |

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

1. L1: `LsmFs`（耐久化を含む）、版記録と `CURRENT`、物理変更の確定手順、正本の規則、旧形式からの取り込み、TableCache。B1・B3 と §13.1。
2. L2: commit パイプライン、`ReadView` と SuperVersion、`RetentionRegistry`、取り込みの確定。§13.1 の取り込みと §13.2 の pin。
3. L3: 表ごとの世代キー、物理 ID、`SchemaSnapshot` と依存の登録。B2。
4. L4: `RowCodec`、`KeyAccessPlan`、直接呼び出しの削除。B5。
5. L5: 共有キャッシュの公開条件と物理インデックス ID。B4。
6. L6: 移行ジョブ（世代による段階）と保守ワーカー、同期 API からの切り離し。High。
7. §13.3 の破損検出試験で M1 の原因を確定し、§13.4 の三者比較で #920 の性能を確認する。M2・Low。

### 参照ファイル一覧

確認基点 `77cb4b6b` の主な実装箇所:

- `crates/alopex-core/src/lsm/{mod.rs, compact.rs, container.rs, snapshot.rs}`
- `crates/alopex-core/src/storage/publication.rs`、`crates/alopex-core/src/row_key_range.rs`
- `crates/alopex-sql/src/catalog/{persistent.rs, table.rs}`、`crates/alopex-sql/src/storage/key.rs`、`crates/alopex-sql/src/executor/{mod.rs, dml/row_key_migration.rs}`
- `crates/alopex-embedded/src/{lib.rs, hnsw_cache.rs}`、`crates/alopex-server/src/http/hnsw.rs`
