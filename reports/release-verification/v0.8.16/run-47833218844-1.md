# リリース確認レポート: v0.8.16

> 総合結果: **✅ 全ステップ成功**

v0.8.16 の crates.io / PyPI 公開パッケージを使い、下記の全シナリオを実行した。
ライブラリ、ファイル永続化、CLI、HTTP、gRPC、単一メンバーのcluster-aware経路を確認した。
各ステップの結果と実行時間を以下に示す。

## ステップ

### 1. 公開パッケージの隔離インストール ✅

crates.io の完全一致 CLI/server と PyPI wheel を隔離先へインストールする。製品コードはリポジトリからビルドせず、Cargo の出力先を全シナリオで共有する。

> 実行時間: **690.199 秒**

### 2. verify-release-embedded ビルド ✅

公開検証用の3つの bin source を一時 crate へコピーし、ALOPEX_VERSION と完全一致する crates.io 公開版 alopex-embedded/alopex-core/alopex-sql だけを依存としてビルドする。固定 Cargo.toml の追随漏れと repository path 混入の双方を防ぐ。

> 実行時間: **251.365 秒**

### 3. 公開版 alopex-embedded 実行時依存 smoke ✅

最小の依存crateを共有ライブラリ探索環境なしで実行し、#179の実行時parser欠落を検出する。

> 実行時間: **0.008 秒**

### 4. 公開版 SQL transaction failure conformance ✅

公開版 alopex-embedded の別プロセスを transaction 中に強制終了し、未 commit/rollback 済み書込みの不可視性、acknowledged commit の再起動後可視性、savepoint failure recovery、並行 session 競合を再検証する。

> 実行時間: **0.027 秒**

### 5. mode-parity 検証 (verify.py) ✅

「ライブラリ・組み込み・サーバー・gRPC・クラスタの各サーフェスが同一 SQL コーパスに対して同一結果を返す」ことを機械検証する。S2a(単一プロセス内での全ペア比較)・S2b(writer/reader を分けた永続化データの相互可搬性)・S2c(旧版データの全reader互換)を全件実行し、SKIPを許可しない。

> 実行時間: **8.703 秒**

### 6. mode-parity デモ (demo.py) ✅

上記の機械検証と同一のコーパスを使い、「One Engine, Four Forms」を人間向けに実演する。第1幕(ライブラリ/インメモリ)で実行した結果が、第2幕(組み込み/ファイル永続化)・第3幕(シングルノードサーバー、HTTP と gRPC の両方)・第4幕(サーバー停止後に CLI で再オープン)・第5幕(cluster-aware 単一メンバー)を通じて一貫することを確認する。

> 実行時間: **1.022 秒**

### 7. v0.7 機能デモ: demo_cluster.py ✅

cluster status API のクロスサーフェス実証(D2)。single_node/cluster_aware の両モードでの起動、membership の join/leave によるライフサイクル遷移、Chirps 不可時の degraded フォールバックを、HTTP と CLI の両方で観測し、フィールドが一致することを確認する。

> 実行時間: **0.704 秒**

### 8. v0.7 機能デモ: demo_routing.py ✅

SQL 実行がすべてルーティング判定を経由し、その決定理由が診断として観測できることを実証する(D3)。v0.7 のライブ実行は local_only であり、分散が必要な操作は明示的に拒否されることを確認する。

> 実行時間: **0.267 秒**

### 9. v0.7 機能デモ: demo_dataframe_p3.py ✅

DataFrame の string/datetime/list 名前空間関数と explode/implode の往復変換が Python API の実測値を期待値と比較する(D4)。to_dict(as_series=False)で通常のリストを明示し、Rustの呼び出し例も表示する。

> 実行時間: **0.061 秒**

### 10. v0.8.16 回帰保証: alopex-sql aggregate state/distinct/parallel ✅

crates.io 公開版 alopex-sql だけを依存にした一時 Rust crate をコンテナ内で作成し、Accumulator state/merge、COUNT 以外の DISTINCT 集約、単一プロセス partial→final parallel aggregate が v0.8.16 で実際に動作することを確認する。リポジトリ内の alopex 製品ソースはビルドしないため、公開 artifact の振る舞い保証になる。

> 実行時間: **42.832 秒**

### 11. v0.8.16 SQL scalar/PRAGMA 動作保証 ✅

crates.io/PyPI から取得した v0.8.16 の CLI で、ハッシュ・UUID・エンコード・文字列関数と PRAGMA の公開利用経路を確認する。ソースの cargo build は行わず、インストール済みの alopex CLI だけを実行する。

> 実行時間: **0.051 秒**

### 12. v0.8.16 v0.8 SQL correctness incl. native JSON/JSONB, JSON-on-TEXT, FETCH/WITH TIES pagination, TRY_CAST, standard predicates, frames, named WINDOW, and QUALIFY (demo_sql_v08.py) ✅

PyPI 公開版で、v0.8 系の JSON-on-TEXT scalar/table/aggregate、FETCH FIRST/OFFSET/WITH TIES pagination、TRY_CAST/CAST failure contract、truth/distinctness/row-value predicate、TIMESTAMP 書込み、数値型昇格、SUM(INTEGER)、IN/BETWEEN、異種数値 JOIN、重複 range-variable 拒否を実行し、値とエラー型を確認する。

> 実行時間: **0.060 秒**

### 13. v0.8.16 v0.8.11 SQL mutation contracts ✅

PyPI公開版で、CHECK/FK、RETURNING/ON CONFLICT、SEQUENCE/CURRVAL、CSV COPY round-trip、未知FORMAT拒否、information_schema introspectionを自己検証する。

> 実行時間: **0.049 秒**

### 14. v0.8.16 組み込み API サーフェス (demo_api_surfaces.py) ✅

PyPI 公開版の Python バインディングから SQL を実行する経路を実演する。Database.new()(SF-MEM)/ Database.open(path)(SF-FILE)でのコーパス実行と再オープン、Transaction の commit/rollback、execute_sql_stream() の反復取得、統計関数と PRAGMA を Python から実行する。最後に CLI/HTTP/gRPC/Rust API/Python API の 5 経路が同一コーパスに対して同一の正規化結果を返すことを表示する。従来の mode-parity(4 経路)に Python API を加えた確認である。

> 実行時間: **0.753 秒**

### 15. v0.8.16 ベクトル検索 API (demo_vector_api.py) ✅

PyPI 公開版の Python バインディングから、SQL 経由とネイティブ API の両方でベクトル検索を実行する。API 不在時だけ issue #82 を明記して SKIP とし、存在時は全メソッドを呼び出して L2 距離と node_count を表示する。

> 実行時間: **0.285 秒**

### 16. v0.8.16 Embedded API 全シナリオ ✅

crates.io 公開版 alopex-embedded/alopex-core/alopex-sql だけでビルドした専用バイナリを使い、保存・KV/transaction・local SQL 全カテゴリ・catalog/cluster 診断・owned/SQL stream・DataFrame/columnar・Vector/HNSW・large value・fail-closed 境界の11シナリオを Rust Embedded API から自己検証付きで実演する。外部 cluster、Python 専用 API、未 provision の V08 segment、default feature 外 S3 は成功に偽装せず明示的な境界として確認する。

> 実行時間: **0.025 秒**

### 17. v0.8.16 public vector scenario ✅

PyPI wheel の get_vectors、HNSW バッチ投入、重複キーの原子的な拒否、kNN EXPLAIN と streaming を自己検証する。

> 実行時間: **0.106 秒**

---

## 検証環境

| 項目 | 値 |
|---|---|
| 対象バージョン | v0.8.16 |
| 開始日時 (UTC) | 2026-12-07T13:41:30.124121Z |
| 終了日時 (UTC) | 2026-12-07T13:58:07.734258Z |
| パッケージ取得元 | crates.io / PyPI |
| Rust製品の導入 | crates.ioの公開crateをコンパイル（作業コピーの製品コードは使用しない） |
| Rust | `rustc 1.96.0 (ac68faa20 2026-05-25)` |
| Nim(ビルド専用イメージ) | `not used (parser bundled in public crates)` |
| Python | `3.11` |

## 証跡

| 項目 | 値 |
|---|---|
| 検証スイート | scenarios |
| Verifier commit | `6e2c91311f7e6f1e985b322991283d02a95251ae` |
| Commit | `d9ff8783b8d18a63d167204e55902ea6cd90dcd1` |
| Tag | `alopex-py-v0.8.16` |
| Run | `47833218844` / attempt `1` |
| 責務層 | Public package scenarios |
| 失敗段階 | なし |
| 実行 | https://github.com/alopex-db/alopex/actions/runs/47833218844 |
