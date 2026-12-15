# ストレージ層の境界設計 (Storage Layer Boundaries)

> Status: **Draft (設計提案)** / 2026-12-15
> 対象: alopex-core / alopex-sql / alopex-embedded / alopex-server / alopex-py（Alopex DB v0.9.0）
> 起点: [alopex#920](https://github.com/alopex-db/alopex/issues/920)（読み書き経路と用途別ストレージ配置の最適化）と[そのレビュー](https://github.com/alopex-db/alopex/issues/920#issuecomment-7719794003)
> 関連: [alopex-db-design-spec.md §3.1 / §3.2](../concepts/alopex-db-design-spec.md),
> [file-format-comparison.md「Alopex 単一最終ファイル方針」](../tech/file-format-comparison.md),
> [単一 `.alopex` ファイルへの収束（v0.8.8）](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/docs/single-file-convergence.md)

## 0. この文書の位置づけ

#920 は、読み書きのすべての経路と、用途別のストレージ配置（点検索、範囲走査、列検索、全文検索、ベクトル検索、大きなトランザクション、一括投入）を高速化する変更である。その実装に対するレビューでは、マージ不可の不具合が 5 件再現された。いずれも個別の実装ミスではなく、**どのレイヤーが何を保証するかが決まっていない**ために、複数の場所が同じ事実を別々に決めていたことが原因である。

本文書は永続化層から公開面までを 7 つのレイヤーに分け、各レイヤーが所有するもの、そのレイヤーだけが保証する不変条件、レイヤー間で受け渡すものを定める。目標は次の 3 点である。

1. すべての経路と用途で速く、かつ正しさを構造で保証する。レビューの不具合は「見つけて直す」のではなく、本書の規則によって起こり得ない状態にする（§10）。
2. 旧版（v0.8.x）で保存されたデータを変換なしで読み書きでき、新しい配置へ使用中に安全に置き換えられる。最終状態は単一の `.alopex` ファイルとし、運転中の WAL、一時ファイル、経路別キャッシュは許容する（[単一最終ファイル方針](../tech/file-format-comparison.md)）。
3. v0.9 のクラスタ基盤（Range 単位の複製・移動、世代の不一致を競合として返す契約）の土台とする。

## 1. 現状 (As-Is) — 事実

確認基点: `77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721`（`perf/920-read-opt`）。

| 領域 | 現行実装 | 問題 |
|---|---|---|
| 有効ファイル集合 | 正本が 5 つある: [`load_sstable_levels:2593`](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/crates/alopex-core/src/lsm/mod.rs#L2593) による `.sst` の列挙、[`compact.rs:41`](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/crates/alopex-core/src/lsm/compact.rs#L41) の `compaction.obsolete` 記録（ALXOBS01）、[`container.rs:654`](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/crates/alopex-core/src/lsm/container.rs#L654) の embedded fence、[`container.rs:222`](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/crates/alopex-core/src/lsm/container.rs#L222) の manifest `table_levels`、メモリ上のレベル構成 | Compaction の出力が正式名で先に存在し、廃棄記録の書き込みに失敗すると「記録されていない有効ファイル」になる |
| 読めないファイル | [`mod.rs:2642`](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/crates/alopex-core/src/lsm/mod.rs#L2642) で `Skipping unreadable SSTable` を警告して続行。リーダーは全保持（[`mod.rs:192`](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/crates/alopex-core/src/lsm/mod.rs#L192) 上限 256） | 有効集合が「開けたファイル」に縮む |
| カタログ | [`lib.rs:251`](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/crates/alopex-embedded/src/lib.rs#L251) の `PersistentCatalog` を一度読み込んで全トランザクションで共有。未確定 DDL は [`persistent.rs:1014`](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/crates/alopex-sql/src/catalog/persistent.rs#L1014) の `CatalogOverlay` | 表定義と行配置が、トランザクションの読み取り点と無関係に最新へ切り替わる |
| 行配置 | [`table.rs:305`](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/crates/alopex-sql/src/catalog/table.rs#L305) の表プロパティ `alopex.row_key_layout`（なし / `int_pk` / `int_pk_migrating`）と移行カーソル | 配置の世代が可変プロパティで、版として扱われていない |
| キー変換 | [`flip_row_key_sign:436`](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/crates/alopex-sql/src/catalog/table.rs#L436) の呼び出しが [`lib.rs:235`](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/crates/alopex-embedded/src/lib.rs#L235)、[`lib.rs:1501`](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/crates/alopex-embedded/src/lib.rs#L1501)、[`hnsw.rs:149`](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/crates/alopex-server/src/http/hnsw.rs#L149) に分散 | 同じ行が呼び出し元によって別の物理キーになる |
| 派生キャッシュ | [`lib.rs:254`](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/crates/alopex-embedded/src/lib.rs#L254) 〜 [`lib.rs:276`](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/crates/alopex-embedded/src/lib.rs#L276) の `hnsw_cache_epoch`、`hnsw_cache_gate`、`table_info_cache_epoch` をその場ごとに無効化 | キャッシュにどの世代のものかという識別がない |
| 移行と保守 | [`migrate_row_keys:524`](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/crates/alopex-sql/src/executor/mod.rs#L524) を flush / close から 100 ms の枠で呼び、最後に同期で `compact_all` | 行配置の移行と LSM の保守が同じ処理に同居し、Compaction の失敗が記録されない |

すでにあり、本設計でそのまま使うもの:

- [`SnapshotRegistry:18`](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/crates/alopex-core/src/lsm/snapshot.rs#L18): 使用中の読み取り時刻と、そこから求める watermark（mini-lsm の Watermark を移植）
- [`replace_file:32`](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/crates/alopex-core/src/storage/publication.rs#L32): 同期済みファイルの最終名への公開と親ディレクトリの同期
- [`CanonicalRowKey:39`](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/crates/alopex-core/src/row_key_range.rs#L39): 行キーの物理形式 `0x01 | table_id (u32 BE) | handle (u64 BE)`

## 2. 設計原則

| 原則 | 内容 |
|---|---|
| **正本は 1 つ** | ある事実（有効なファイル集合、表の定義、行の物理キー）を決める場所はレイヤーごとに 1 か所だけ。他のレイヤーは参照するだけで、推定や補正をしない |
| **確定するまで見えない** | 新しいファイル、新しいスキーマ世代、新しい行配置は、確定記録の書き込みで一度に可視になる。途中状態を読み手に見せない |
| **読み手は世代を固定する** | 読み手は開始時の世代（ファイル集合、スキーマ、インデックス）を保持し、途中で最新に切り替わらない |
| **失敗はデータ欠落にしない** | 読めないファイル、書けない記録は、成功扱いで続行せずエラーにする。再試行できる失敗は競合として返す |
| **下位は上位に依存しない** | 依存は上位から下位への一方向。上位から下位へは要求（ヒント）だけを渡す |
| **最適化はレイヤーの内側** | 用途別の配置やキャッシュは、そのデータを所有するレイヤーの内側で行い、外向きの契約は変えない |

## 3. レイヤーと責務

```text
L7 公開面            SQL / Rust API / alopex-py / HTTP / CLI
L6 ジョブ            行配置の移行ジョブ（再開可能、バッチ単位で commit）
L5 派生インデックス   二次インデックス / FTS / HNSW とそのキャッシュ
L4 行コーデック       (表, スキーマ世代, 主キー) ↔ 行ハンドル ↔ 物理キー
L3 スキーマ世代       世代付きカタログ / SchemaSnapshot / commit 時の世代検証
L2 MVCC              読み取り点 / watermark / commit 検証フック
L1 ファイル集合と版    版記録 / Flush・Compaction の確定 / リーダー資源 / ファイル操作境界
```

| レイヤー | 所有する責務 | そのレイヤーだけが保証する不変条件 | 上位へ渡すもの | 主なモジュール（現行） |
|---|---|---|---|---|
| L1 | SSTable の作成・公開・削除、版記録、リカバリ、開いているファイル | 有効集合は版記録だけが決める。版にあるファイルが読めなければ open は失敗する | 不変の `Version` | `alopex-core/src/lsm/`、`compaction/`、`storage/publication*` |
| L2 | 読み取り点、可視性、競合検出、watermark | 読み手は開始時の版と MemTable の組を保持する | `ReadView`、commit 検証フック | `alopex-core/src/lsm/snapshot.rs`、`txn/`、`kv/` |
| L3 | 表・インデックス・行配置の定義と世代 | 定義は読み取り点で解決し、commit 時に世代を検証する | `SchemaSnapshot` | `alopex-sql/src/catalog/`、`alopex-embedded/src/catalog*.rs` |
| L4 | 行ハンドルと物理キー・外部 ID の対応 | 同じ行はどの公開面から書いても同じ物理キーになる | `RowCodec` | `CanonicalRowKey`、`alopex-sql/src/storage/key.rs` |
| L5 | 派生インデックスとそのキャッシュ | 利用者の世代に合わないキャッシュを返さない | 行ハンドルでの検索結果 | `alopex-sql` の索引、`alopex-embedded/src/hnsw_cache.rs`、FTS |
| L6 | 長い変換の状態と再開点 | 移行は世代の切り替えで一度に完了する | ジョブ状態 | `migrate_row_keys` を置き換え |
| L7 | 利用者に見せる結果の形 | ID 変換は L4 だけを通す | API の結果 | `alopex-embedded`、`alopex-server`、alopex-py、alopex-cli |

## 4. L1 ファイル集合と版

### 4.1 版記録

有効な SSTable は**版記録（manifest）だけ**で決める。版記録は版の差分（`VersionEdit`）の追記列と、最新の確定位置を指すポインタからなる。読み手は不変の `Version` を参照カウント付きで保持する。

```text
manifest（追記）:  Edit 1 → Edit 2 → Edit 3 → Edit 4   ← 確定はここで 1 回
current        →  manifest の確定位置

Version N   : { L0: [7, 8], L1: [5, 6], L2: [3] }  ← 読み手が保持
Version N+1 : { L0: [],     L1: [9],    L2: [3] }  ← Edit 4 適用後

版にないファイル = 作業中か孤立物（読み手からは見えない）
```

```rust
/// 版の差分。Flush・Compaction・取り込みはすべて 1 つの Edit で確定する
pub struct VersionEdit {
    pub added: Vec<(u32, SSTableMeta)>,  // レベル、ファイル番号、キー範囲、サイズ、CRC
    pub removed: Vec<(u32, u64)>,        // レベル、ファイル番号
    pub log_number: Option<u64>,         // この Edit で永続化済みになった WAL の位置
    pub next_file_number: u64,
    pub last_sequence: u64,
}

/// 不変の版。読み手が解放するまでファイルを消さない
pub struct Version {
    pub levels: Vec<Vec<Arc<SSTableMeta>>>,
}

impl VersionSet {
    /// Edit を manifest に追記・同期してから current を進める
    pub fn log_and_apply(&self, edit: VersionEdit) -> Result<Arc<Version>>;
    pub fn current(&self) -> Arc<Version>;
}
```

現行の `compaction.obsolete`、embedded fence、ディレクトリ列挙による推定は、この版記録に吸収して廃止する。

### 4.2 Flush / Compaction の確定手順

1. 出力を一時名で書く。
2. 出力を同期し、`storage::publication` で最終名へ公開する。この時点では版にないので読み手からは見えない。
3. `VersionEdit { added: 出力, removed: 入力 }` を `log_and_apply` で確定する。**これが唯一の確定点である。**
4. 入力を参照する `Version` がなくなったら入力ファイルを削除する。

手順 3 より前に失敗・強制終了した場合、出力は孤立物としてリカバリ時に回収され、データは入力のまま残る。手順 4 の削除に失敗しても版は正しく、残ったファイルは次回のリカバリで回収される。

### 4.3 削除マーカーの除去条件

Compaction が削除マーカーを捨てられるのは、次の両方を満たすときだけとする。

1. **確定済みの `Version`** において、出力レベルより下のレベルに同じキーを含みうる SSTable がない。
2. 削除マーカーのシーケンス番号が watermark（§5.2）以下である。

判断の材料は確定済みの版だけで、ディレクトリにあるファイルや未確定の出力は使わない。

### 4.4 リカバリ

1. current から manifest を読み、Edit を順に適用して `Version` を復元する。
2. 版にあるファイルの存在とメタデータを確認する。存在しない、または読めない場合は open をエラーで失敗させる。
3. 版にないファイル（一時名、最終名とも）を孤立物として削除する。
4. WAL を `log_number` から再生する。

読めないファイルを読み飛ばして open を成功させることはしない。

### 4.5 リーダー資源

```rust
/// 開いている SSTable の上限付きキャッシュ
pub struct TableCache {
    capacity: usize,
    readers: Mutex<LruCache<u64, Arc<SSTableReader>>>,
}

impl TableCache {
    /// 必要時に開き、上限を超えたら使われていないリーダーから閉じる
    pub fn get(&self, meta: &SSTableMeta) -> Result<Arc<SSTableReader>>;
}
```

open 時は各ファイルのメタデータを確認したら閉じ、全リーダーを保持しない。上限に達して開けない場合は、使われていないリーダーを閉じて再試行し、それでも開けなければエラーを返す。

### 4.6 単一ファイル形式との対応

[単一最終ファイル方針](../tech/file-format-comparison.md)は「MANIFEST 相当を `.alopex` の footer に含め、別ファイルの MANIFEST は持たない」と定めている。本設計はこれを変えない。

| 状態 | 版の正本 |
|---|---|
| 運転中 | 作業領域（サイドカー）の manifest |
| 収束（converge）後 | `.alopex` に書いた `Version`（[v0.8.8 の収束](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/docs/single-file-convergence.md)と同じ書き出し） |
| 収束中のクラッシュ | `.alopex` の確定済みセクション。サイドカーは manifest から復元し、残りは孤立物として回収 |

### 4.7 ファイル操作境界と故障注入

L1 の中に、ファイル操作の唯一の入口となる trait を置き、本番とテストで同じコードを通す。

```rust
pub trait LsmFs: Send + Sync {
    fn open(&self, path: &Path) -> Result<Box<dyn LsmFile>>;
    fn create(&self, path: &Path) -> Result<Box<dyn LsmFile>>;
    fn publish(&self, from: &Path, to: &Path) -> Result<()>;  // 公開と親ディレクトリの同期
    fn remove(&self, path: &Path) -> Result<()>;
    fn list(&self, dir: &Path) -> Result<Vec<PathBuf>>;
    fn sync_dir(&self, dir: &Path) -> Result<()>;
}

/// テスト用: 指定した操作・回数で失敗や強制終了を注入する
pub struct FaultInjectingFs<F: LsmFs> { /* ... */ }
```

## 5. L2 MVCC とトランザクション

### 5.1 読み取り点と版の固定

トランザクションの開始時に、読み取り点と、その時点の `Version` および MemTable 群をまとめて保持する。トランザクション中に Flush や Compaction が確定しても、保持した組は変わらない。

```rust
pub struct ReadView {
    pub start_ts: u64,
    pub version: Arc<Version>,
    pub memtables: Arc<MemTableSet>,
}
```

### 5.2 watermark

`SnapshotRegistry` を、L2 が公開する唯一の「古い版を捨ててよい下限」とする。L1 の Compaction は削除マーカーと旧バージョンの除去に、L6 の移行ジョブは旧配置データの回収可否に、これを使う。

### 5.3 commit 時検証フック

commit は「書き込みセットの検証 → 上位レイヤーの検証フック → 適用」の順で行う。L3 はこのフックにスキーマ世代の検証を登録する。L2 は上位レイヤーの内容を知らずにフックを呼ぶだけである。

```rust
pub trait CommitValidator: Send + Sync {
    /// 不一致なら再試行できる競合を返す
    fn validate(&self, txn: &TxnContext) -> Result<(), CommitConflict>;
}
```

## 6. L3 スキーマ世代

### 6.1 世代付きカタログ

表・インデックス・行配置の定義には世代（schema version）を持たせる。DDL と行配置の切り替えは、新しい世代として**データと同じトランザクションで** commit する。カタログは既に KV（`__catalog__/`）に保存されているので、読み取り点で読めば世代付きの定義が得られる。

共有の `PersistentCatalog` は、最新で上書きするキャッシュではなく、世代をキーにした読み取りキャッシュに改める。同時に有効な世代は高々 2 つに保つ。

### 6.2 SchemaSnapshot

```rust
/// トランザクションが見る定義: 読み取り点で解決した世代 + 自分の未確定 DDL
pub struct SchemaSnapshot {
    pub schema_version: u64,
    base: Arc<CatalogAtVersion>,
    overlay: CatalogOverlay,
}
```

SQL の実行、キー変換（L4）、派生インデックス（L5）はすべて `SchemaSnapshot` を受け取り、共有カタログを直接見ない。

### 6.3 commit 時の世代検証

トランザクションが書いた表について、commit 時に開始時の世代と現在の世代が同じことを検証する。異なる場合は再試行できる競合として返し、0 件更新の成功は返さない。この競合の形は、v0.9 のクラスタ層で世代不一致を返す契約と揃える。

### 6.4 行配置の世代

行配置（旧来の RowID 配置 / 主キー配置）は表の世代の一部とし、可変の表プロパティには置かない。移行中は旧配置と新配置を別々の世代として持ち、切り替えは世代の commit で一度に行う（§9.1）。

## 7. L4 行コーデック

### 7.1 キー体系

物理キーの形式は現行の `CanonicalRowKey` を維持する。

```text
Row key:   0x01 | table_id (u32 BE) | handle (u64 BE)
Index key: 0x02 | index_id (u32 BE) | encoded_value(s) | handle (u64 BE)
```

| 行配置 | handle の値 | 順序 |
|---|---|---|
| 旧来（v0.8.x） | 採番した RowID | 挿入順 |
| 主キー配置 | 整数主キーの符号ビットを反転した値 | 主キー順 |

旧版のファイルは変換せずにそのまま読み書きでき、RowCodec が両方の配置を解釈する。上位レイヤーには違いを見せない。

### 7.2 API

```rust
/// (表, スキーマ世代, 主キー) と行ハンドル・物理キー・外部 ID の対応を決める唯一のモジュール
impl RowCodec {
    pub fn handle_for_row(schema: &SchemaSnapshot, table: TableId, row: &[SqlValue]) -> Result<RowHandle>;
    pub fn row_key(schema: &SchemaSnapshot, table: TableId, handle: RowHandle) -> Vec<u8>;
    /// 主キーの範囲を物理キーの範囲に変換する（境界の加減算はここだけ）
    pub fn key_range(schema: &SchemaSnapshot, table: TableId, pk: PkRange) -> RowKeyRange;
    pub fn external_id(schema: &SchemaSnapshot, table: TableId, handle: RowHandle) -> ExternalRowId;
}
```

すべての関数が `SchemaSnapshot` を必須引数にとり、確定済みカタログを直接見る経路を持たない。`flip_row_key_sign` と主キー配置の判定は RowCodec の内部に移し、alopex-embedded と alopex-server からの直接呼び出しは削除する。

## 8. L5 派生インデックス

### 8.1 行ハンドルでの記録

二次インデックス、FTS、HNSW は、行の参照を行ハンドルで記録する。公開面に返すときの ID 変換は RowCodec（L4）に任せ、FTS の内部 `row_id` などを公開しない。

### 8.2 キャッシュの識別

```rust
pub struct DerivedCacheKey {
    pub index_id: u64,
    pub schema_version: u64,
    pub generation: u64,   // インデックス内容の世代（commit ごとに進む）
}
```

利用者の `SchemaSnapshot` と読み取り点に合わないキャッシュは返さない。現行の `hnsw_cache_epoch`、`hnsw_cache_gate`、`table_info_cache_epoch` による個別の無効化は、この識別子に置き換える。[トランザクションローカルな HNSW キャッシュの公開](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/docs/hnsw-transaction-cache-publication.md)の条件も、この識別子で判定する。

### 8.3 行ハンドルが変わるとき

行配置の移行で行ハンドルが変わる場合は、インデックス内のラベル対応を、新しい世代の変更として同じトランザクションで更新する。古い世代のグラフは世代が合わないため、再登録も参照もされない。

## 9. L6 ジョブと保守

### 9.1 行配置の移行ジョブ

```text
Pending → Backfilling → Switching → Cleanup → Done
          バッチごとに   世代を commit  watermark 後に
          通常の txn で   （§6.4）      旧配置の削除を
          commit                       L1 に依頼
```

- ジョブの状態と再開点は KV に永続化し、強制終了後は再開点から続ける。
- バックフィル中の書き込みは、新旧両方の配置に反映する。
- 旧配置データの削除は、旧世代を見る読み手がいなくなったこと（watermark）を確認してから L1 に依頼する。

### 9.2 Compaction の起動

移行ジョブは Compaction を呼ばない。Compaction の要否は L1 の保守ワーカーが判断する。

- 削除マーカーの密度によるトリガーを L1 に持たせる。
- 上位レイヤーは「進めてよい」というヒントだけを渡す。
- Compaction の失敗は保守ワーカーが記録し、再試行する。

### 9.3 時間枠

flush / close などから与えられる時間枠は、次のバッチを始めるかどうかの判断にだけ使う。1 バッチの最大所要時間は API の契約として定め、枠を超えて同期処理を続けない。

## 10. レビュー指摘との対応

| ID | 再現された事象 | 責務が混ざった箇所 | 起こり得なくする規則 |
|---|---|---|---|
| B1 | 廃棄記録の書き込み失敗後、削除した値が再オープンで戻る | Compaction の出力が正式名で先に存在し、有効集合を列挙で決めている | §4.1 版記録だけが有効集合を決める、§4.2 確定は 1 回、§4.3 除去判断は確定済み版だけ |
| B2 | 移行前に始めたトランザクションで行が 1 → 0 件、UPDATE / DELETE が 0 件で成功 | 共有カタログが読み取り点と無関係に最新配置へ切り替わる | §6.2 SchemaSnapshot、§6.3 commit 時の世代検証、§6.4 配置は世代 |
| B3 | ファイル記述子の上限が低いと open が成功し、キーが欠ける | 読めない有効ファイルを読み飛ばし、全リーダーを保持 | §4.4 版にあるファイルが読めなければ open 失敗、§4.5 TableCache |
| B4 | 移行前に検索した HNSW が移行後に誤った主キーを返す | キャッシュ済みグラフに新しい変換を当てている | §8.2 世代付きキャッシュ、§8.3 ラベル対応の更新、§7.2 変換は L4 だけ |
| B5 | 同じトランザクション内で作った HNSW に別のキーが混ざる | キー変換が確定済みカタログだけを見る | §7.2 RowCodec は SchemaSnapshot（未確定 DDL を含む）を必須とする |
| High | 最後の `compact_all` が最大 542 ms、失敗しても再試行されない | 移行（L6）が保守（L1）を同期で呼ぶ | §9.2 移行は Compaction を呼ばない、§9.3 時間枠はバッチ判断だけ |
| M1 | 破損検出テストが 5/5 で失敗 | 破損位置と走査範囲の対応が偶然に依存 | §4.7 故障注入で破損位置を指定し、走査範囲と CRC エラーを分けて検証 |
| M2 | ベンチが旧版にない API を呼ぶ、5 ms 未満の flush で終了判定、200 文中の最後だけ照合 | 計測が内部 API に依存 | §12.3 計測は L7 の公開 API だけを使う |
| Low | clippy `chunks_exact_to_as_chunks` 2 件 | — | §12.4 品質ゲート |

## 11. 用途別最適化の配置

| 用途 | 置くレイヤー | 守る契約 |
|---|---|---|
| 点検索・小口更新（主キー配置、Bloom フィルター、ブロックキャッシュ） | L4、L1 | 同じ行は同じ物理キー。キャッシュは `Version` に従属 |
| 範囲走査・全件走査・降順 LIMIT | L4（順序を保つキー）、L1（マージイテレータ） | 範囲の境界計算は L4 だけ |
| 列検索・集計 | カラムナセグメント | 版記録にセクションとして載る |
| 全文検索 | L5 | 行ハンドルで記録、世代付きキャッシュ |
| ベクトル検索（グラフ領域と連続ベクトル領域の展開） | L5 | 行ハンドルで記録、世代付きキャッシュ、ラベル対応の更新 |
| 大きなトランザクション | L1（overflow、一時ファイル） | 1 つの確定記録でまとめて可視にする |
| CSV・Parquet の一括投入 | L1（整列済みファイルの取り込み）、L5 | 取り込みは `VersionEdit` として確定 |

運転中の一時ファイル・経路別に再配置した一時状態は、各レイヤーの内側で自由に使ってよい。それらは版記録に載らない限り読み手から見えず、リカバリで回収される。

## 12. 共通適合試験（実装時の受け入れゲート）

### 12.1 障害注入

- `FaultInjectingFs` で Flush・Compaction・収束の各段階（一時ファイル作成、書き込み、同期、公開、manifest 追記、入力削除）に失敗と強制終了を注入し、再オープン後の内容が注入前の確定状態と一致すること。
- ファイル記述子の上限を下げた状態で open し、成功した場合は全キーが読めること、読めない場合はエラーになること。

### 12.2 並行性

- 行配置の移行ジョブと、INSERT、主キー更新、UPSERT、MERGE、COPY、HNSW の upsert を並行に走らせ、各トランザクションが開始時の世代で一貫した結果を得るか、再試行できる競合になること。
- 整数の最小値・最大値、DECIMAL、NULL、降順 LIMIT の範囲境界を RowCodec の単体試験で確認すること。
- HTTP、Python、CLI の各公開面で、同じ行が同じ ID で往復すること。

### 12.3 性能計測

- 計測は L7 の公開 API だけを使い、旧版と新版を同じ条件で比べる。旧版データの生成は計測とは別の手順にする。
- 移行の進み具合はジョブの状態で判定し、各文の結果の値と件数をすべて照合する。
- #920 で 2026-12-14 に計測した改善を退行させないこと。

### 12.4 品質ゲート

- MSRV と最新の安定版 Rust の両方で `cargo clippy -- -D warnings` を通す。

## 13. 決定事項

| # | 論点 | 決定 | 理由 |
|---|---|---|---|
| 1 | ディレクトリ形式の版記録 | `VersionEdit` の追記列 + 確定位置のポインタ | RocksDB、fjall、mini-lsm と同じ。確定点が 1 か所になる。毎回全量を置き換える方式は、Compaction ごとの書き込み量が有効ファイル数に比例する |
| 2 | 単一ファイルの Compaction | 運転中はサイドカー、収束で `.alopex` へ書く現行方式を維持する | 正しさの問題は版記録の一元化で解ける。セクション置換型の Compaction は空き領域管理という別の不変条件を持ち込むため、本書の範囲外とする |
| 3 | 行配置の移行方式 | 新しい世代 + バックフィル + 世代の切り替え + watermark 後の回収 | TiDB の DDL reorg と同じ。同じ表の中で行ごとに付け替える方式は 1 つの世代に 2 つの配置が混在し、B2・B4 の原因になった。移行中は一時的にディスク使用量が増えるが、最終状態には影響しない |
| 4 | カタログ解決のコスト | 世代をキーにした共有キャッシュ + `SchemaSnapshot` は世代番号を保持 | 読み取り時の追加コストは世代番号の比較 1 回。点検索の計測で退行がないことを確認する |
| 5 | ファイル操作境界 | L1 内部の `LsmFs` trait（§4.7） | 本番と故障注入で同じコードを通せる。現行コードにはファイル操作の抽象がないため新設する |

## 14. 参考実装

| 本書の要素 | 参考実装 |
|---|---|
| 版記録、確定手順、リカバリ | RocksDB（VersionSet / VersionEdit / MANIFEST + CURRENT、`InstallCompactionResults`）、fjall / lsm-tree（persist_version + CURRENT、`recover_levels`）、mini-lsm（`ManifestRecord::Compaction` の再生） |
| 読み手の版固定、リーダー資源 | RocksDB（SuperVersion、TableCache と `max_open_files`）、fjall（DescriptorTable） |
| 削除マーカーの密度による Compaction、保守ワーカー | RocksDB（CompactOnDeletionCollector）、Pebble（tombstone 密度）、fjall（compaction worker） |
| 故障注入 | RocksDB（FaultInjectionTestFS）、Pebble（errorfs） |
| スキーマ世代と commit 時検証 | TiDB（InfoSchema の版、schema checker）、CockroachDB（descriptor lease） |
| 行コーデック | TiDB（tablecodec、`EncodeRowKeyWithHandle`、`EncodeIntToCmpUint`） |
| 移行ジョブ | TiDB（DDL reorg、`StateWriteReorganization`）、F1（オンラインスキーマ変更） |
| ラベル対応 | hnswlib（外部ラベル ↔ 内部ノード） |

## 15. 既存文書への反映

| 文書 | 節 | 反映内容 |
|---|---|---|
| [alopex-db-design-spec.md](../concepts/alopex-db-design-spec.md) | §3.1 LSM-Tree Storage Engine | 版記録（manifest、`VersionEdit`、リカバリ、TableCache）と、削除マーカーの除去条件を本書 §4 に合わせる |
| 同上 | §3.2 Transaction Manager | `ReadView`、watermark、commit 検証フックを本書 §5 に合わせる |
| [file-format-comparison.md](../tech/file-format-comparison.md) | Alopex 単一最終ファイル方針 | 変更なし。本書 §4.6 から参照する |
| alopex リポジトリ `docs/single-file-convergence.md` | — | 収束で `.alopex` に書く内容を `Version` と明記する（実装時） |

## 16. 非目標

- セクション置換型の Compaction（決定事項 2）。
- クラスタ層の Range 分割・移動そのもの。本書は、その土台となる世代と確定点の契約だけを定める。
- 物理キー形式の変更。`CanonicalRowKey` の形式は維持する。

## 17. 実装順

1. L1: `LsmFs`、版記録、確定手順、リカバリ、TableCache。B1・B3 と障害注入試験。
2. L2・L3: `ReadView`、`SchemaSnapshot`、commit 時の世代検証。B2。
3. L4: `RowCodec` への集約と直接呼び出しの削除。B5。
4. L5: `DerivedCacheKey` とラベル対応。B4。
5. L6: 移行ジョブと保守ワーカーの分離。High。
6. 計測の作り直しと #920 の性能確認。M1・M2・Low。

### 参照ファイル一覧

確認基点 `77cb4b6b` の主な実装箇所:

- `crates/alopex-core/src/lsm/{mod.rs, compact.rs, container.rs, snapshot.rs}`
- `crates/alopex-core/src/storage/publication.rs`、`crates/alopex-core/src/row_key_range.rs`
- `crates/alopex-sql/src/catalog/{persistent.rs, table.rs}`、`crates/alopex-sql/src/storage/key.rs`、`crates/alopex-sql/src/executor/mod.rs`
- `crates/alopex-embedded/src/{lib.rs, hnsw_cache.rs}`、`crates/alopex-server/src/http/hnsw.rs`
