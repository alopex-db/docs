# docs
AlopexDB concepts, design documents, and specifications

## Public Surface References

- [v0.7 公開サーフェス](guides/v0.7-surfaces.md): 実在するcluster-aware、CLI、Python、DataFrame、SQL parser/WASMの境界
- [Skulk v0.3 公開サーフェス](guides/skulk-v0.3-surfaces.md): Skulk の現行ストレージ形式、3つのingestプロトコル、未達項目の境界
- 公開情報の回帰チェック: `bash scripts/check-public-surface.sh`

## Product Lines

Alopex DB 本体と Skulk は**独立したリポジトリ・独立したバージョン系列**である。

| 製品 | 系列 | ロードマップ |
|---|---|---|
| Alopex DB（本体） | [![Latest Alopex DB release](https://img.shields.io/github/v/release/alopex-db/alopex?sort=semver&label=latest)](https://github.com/alopex-db/alopex/releases/latest) | [alopex-milestones.md](roadmap/alopex-milestones.md) |
| Alopex Skulk（時系列DB） | [![crates.io](https://img.shields.io/crates/v/alopex-skulk.svg)](https://crates.io/crates/alopex-skulk) | [skulk-milestones.md](roadmap/skulk-milestones.md) |

## Query / Graph Architecture

- [共通Query IRとGraph trackの接続契約](design/query-graph-ir-contract.md): SQL/PGQ、Elastic Aggregation、Rust/Python、Graph演算子、transaction/snapshot、分散実行と共通試験。
- [Graph DB機能・性能調査](tech/graph-database-feature-performance-research.md): Graph ETLの到達条件と比較基準。
- [確率的データ構造（スケッチ）の実装方式の比較検討](design/probabilistic-sketch-implementation-study.md): 各手法が集約バケットの計算順序と状態に合うかの判定と、API・SQL・専用ストレージの方式の比較（alopex#1042）。

## Storage Architecture

- [ストレージ層の境界設計](design/storage-layer-boundaries-design.md): 永続化層を7つの層に分け、版記録・MVCC・スキーマ世代・行コーデック・派生インデックス・保守ジョブの責務と、#920 のレビュー指摘を構造上起こり得なくする規則。

## Performance Reports

- [Alopex v0.8.16 性能比較](reports/alopex-v0.8.16-performance.md): 公開Python wheelとPolars・SQLite・PostgreSQL・DataFusion・hnswlib・Faissの再測定、相対値と検索精度。
- [Alopex v0.8.16 JQaRA 全文書ベクトル検索](reports/alopex-v0.8.16-jqara-vector-search.md): JQaRA の全文書 144,372 件で、Alopex DB・pgvector・sqlite-vec のベクトル検索の待ち時間、nDCG@10、索引の構築時間を比べた結果と再現スクリプト。
