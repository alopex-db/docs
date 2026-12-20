# ストレージ層の境界設計 (Storage Layer Boundaries)

> Status: **Draft r20 (設計提案)** / 2026-12-19
> 対象: alopex-core / alopex-sql / alopex-embedded / alopex-server / alopex-py（Alopex DB v0.9.0）
> 起点: [alopex#920](https://github.com/alopex-db/alopex/issues/920)（読み書き経路と用途別ストレージ配置の最適化）と[そのレビュー](https://github.com/alopex-db/alopex/issues/920#issuecomment-7719794003)
> 改訂: r15 は、L1（永続化層）を、出荷済みの v0.8.8 の方式（サイドカー `X.alopex.d/` と単一ファイル `X.alopex` への収束）から組み直した。r11〜r13 が自分で作ったブロックの形式、移行の記録、ロックファイルの削除はすべて取り下げた（§0.2）。経緯は §0.1、取り下げたものと残したものは §11.2 にある。r16 は、r15 の検査モデルのレビューで見つかった穴を、手本のある 12 の規則で閉じ、規則と同じ名前でモデルを作り直した（§0.3、§5.2、§13.6）。r17 は、r15 の設計書のレビューで残った指摘のうち、名前の公開の途中の状態と残るファイルを、手本のある規則 R-PUB、R-STAGE と R-PRUNE の 2 段目で閉じ、close の約束を「`X.alopex` の完成」と「サイドカーの後始末」に分けた（§0.4、§3.3.1、§5.2）。r18 は、残る 12 件を 5 つの原因にまとめ、開くときにサイドカーが記録した位置の footer だけを使うこと、採番と所有の位置、commit の受付と close・`converge()` の境、結果の分からない取り込み、記録の形式と自己検査を、手本のある規則 R-SEQ、R-ADMIT、R-CONV、R-UNC、R-REC、R-SST と R-A-OPEN、R-PRUNE の変更で閉じた。R-A-SYNC1 はいらなくなったので外した（§0.5、§5.2）。r19 は、後段の文を規則表に合わせ、モデルが成功を返す位置を直した（§0.6）。r20 は、r19 の再レビューの Low 4 件を直した（§11.7）
> 関連: [alopex-db-design-spec.md §3.1 / §3.2](../concepts/alopex-db-design-spec.md),
> [file-format-comparison.md「Alopex 単一最終ファイル方針」](../tech/file-format-comparison.md),
> [単一 `.alopex` ファイルへの収束（v0.8.8）](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/single-file-convergence.md),
> [単一プロセスのロック（v0.8.8）](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/single-process-lock.md),
> [WAL overflow の形式と旧版の締め出し](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/wal-overflow-format.md),
> [v0.9.0 ロードマップ](../roadmap/alopex-milestones.md)

## 0. この文書の位置づけ

#920 は、読み書きのすべての経路と、用途別のストレージ配置（点検索、範囲走査、列検索、全文検索、ベクトル検索、大きなトランザクション、一括投入）を高速化する変更である。その実装に対するレビューでは、マージ不可の不具合が 5 件再現された。いずれも個別の実装ミスではなく、**どのレイヤーが何を保証するかが決まっていない**ために、複数の場所が同じ事実を別々に決めていたことが原因である。

本文書は永続化層から公開面までを 7 つのレイヤーに分け、各レイヤーが所有するもの、そのレイヤーだけが保証する不変条件、レイヤー間で受け渡すものを定める。目標は次の 3 点である。

1. すべての経路と用途で速く、かつ正しさを構造で保証する。レビューの不具合は「見つけて直す」のではなく、本書の規則によって起こり得ない状態にする（§11）。
2. 旧版（v0.8.17 以前の公開版）で保存されたデータを読めること、そのデータを新しい配置へ置き換えられること。依頼者の要件は次のとおりである（2026-12-14、2026-12-16 の依頼者の言葉）。「旧バージョンで保存されている互換性を保つこと、そのレイアウトで読み込みはできること、新しいレイアウトにスムーズに置換できる事」「プロセスが生きている間の、一時ファイルやキャッシュを認めると言っています。プロセス終了後に単一ファイルである要件は変えていません」。
3. v0.9 のクラスタ基盤（Multi-Raft の Range 配置 [alopex-db/alopex#440](https://github.com/alopex-db/alopex/issues/440)、分散 Changefeed [alopex-db/alopex#441](https://github.com/alopex-db/alopex/issues/441)、ノード間の協調 [alopex-db/alopex#187](https://github.com/alopex-db/alopex/issues/187)、分散の可視性と再試行 [alopex-db/alopex#274](https://github.com/alopex-db/alopex/issues/274) / [alopex-db/alopex#275](https://github.com/alopex-db/alopex/issues/275)）が、作り直しなしに載る土台とする。クラスタの実装そのものは本書の範囲外で、受け渡す境界だけを予約する（§6.4）。

### 0.1 r1〜r20 の経緯

| 版 | 受けたレビュー | 主な変更 |
|---|---|---|
| r2〜r8 | r1〜r7 の設計レビュー（各 11〜20 件） | 確定点、保持の契約、原子単位、版の直列路、由来の証拠を足し、r7 からは RocksDB の手順を写した |
| r9〜r10 | （レビューに出していない） | r10 で DB を常に `X.alopex` 1 つにし、表とジャーナルをその中のブロックに置いた（SQLite の LSM1 拡張の形）。規則を TLA+ で検査し始めた |
| r11 | （レビューに出していない） | 旧形式の表をその場で使い、運転しながら移す |
| r12 | r11 の設計書（21 件）と検査モデル（8 件） | 移行の確定点、開くときの同期、取り込み表の保持 |
| r13 | （レビューに出していない） | プロセスがどう終わっても `X.alopex` だけが残ると約束し、移行の記録を `X.alopex` の中に置いた |
| r15 | r13 の約束を依頼者が退けた | 出荷済みの v0.8.8 のサイドカーと収束から組み直し、close で変わった分を `X.alopex` の末尾に足す（§0.2） |
| r16 | r15 の検査モデル（8 件） | manifest、Flush の順序、footer の位置の決め方、同期の位置、旧版の締め出しを手本のある規則にし、モデルを作り直した（§0.3） |
| r17 | r15 の設計書（22 件のうち r16 で閉じなかった 16 件） | 名前の公開の途中の状態をモデルに足し、R-PUB、R-STAGE、R-PRUNE の 2 段目を手本から決め、close の約束を分けた（§0.4） |
| r18 | r15 の設計書（r17 で閉じなかった 12 件） | 開くときに記録した位置の footer だけを使い、採番と所有の位置、commit の受付、`converge()` の約束、結果の分からない取り込み、記録の形式を手本から決めた（§0.5） |
| r19 | r18 の設計書と検査モデルの再レビュー（設計書 4 件、モデル 2 件） | 規則は変えず、外した規則と変えた規則を述べていた後段の文を規則表に合わせ、R-REC の手本の引用を直し、モデルが成功を返す位置を名前の同期と L の記録の後にした（§0.6） |
| r20 | r19 の設計書と検査モデルの再レビュー（両 PR とも可、設計書 Low 2 件、モデル Low 2 件） | 規則は変えず、参照実装の表と参照一覧と状態の数を規則表と §13.6 に合わせ、何も変わっていない `converge()` がモデルで manifest を書かないようにした（§11.7） |

r13 までの本文は、この PR のコミット `40a7818` にある。レビューとの対応表（r1〜r13 の §11）も同じコミットにある。

### 0.2 r15 で変えた理由

依頼者から次の 4 点を指摘された（2026-12-18）。

- 「それが約束出来ない状況になるなら壊れて当然です。そもそも失敗しない前提のシステムなんてクソです。」r13 は、強制終了と電源断のあとも `X.alopex` だけが残ると約束していた。約束できない状況まで約束したので、規則が増え続けた。
- 「参考プロジェクトの責務分離、障害復旧の事例を調べてますか？完全オリジナルな発想、創造はやめて下さい」r11〜r13 のブロックの形式、移行の記録 MR0 / MR1、開く手順の規則 O1〜O10 は、どれも手本を写したものではなかった。
- 「alopexdbのそもそものの哲学についてなんにも学んでませんよね？」「alopexdbのドキュメントを徹底的に学んで下さい。」r10〜r13 は、AlopexDB がすでに出荷している永続化の方式から出発していなかった。

AlopexDB の文書（alopex、docs、docs-internal、alopex-db.github.io、agent-skills の 470 ファイル）と、関係する issue と PR（alopex-db/alopex#178、#181、#594、#595、#640、#682、#683、#684、#920、#943）を読み直した。分かったことは次のとおりである。

- **単一ファイルの意味は、すでに決まっている。** 「『単一ファイル』とは最終状態を指す」（[`single-file-convergence.md` L16](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/single-file-convergence.md#L16)）。プロセスが動いている間はサイドカー `X.alopex.d/`（`lsm.wal`、`sst/`、`checkpoint.meta`）が作業の形で、収束（converge）が出荷済みのコンテナ形式で `X.alopex` を書く。「クラッシュ時はサイドカーが常に正」（D7、[L66](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/single-file-convergence.md#L66)）。所有者も alopex-db/alopex#594 で「X.alopex.d/ は、プロセスがデータを保持している間の作業形（中間形式）で、保持プロセスが終了すると単一ファイルになります」と書いている。
- **#920 の問題は、この方式の残りの宿題と同じ場所にある。** v0.8.8 は、open でコンテナ全体をサイドカーへ展開し、収束で全体を書き直す（O(N)、収束中はディスクを 2 倍使う。[L88](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/single-file-convergence.md#L88)）。その解消は D13 の (A)「コンテナ内 SSTable セクションの in-place 読み出し」と (C)「in-place compaction とコンテナの増分更新」として、すでに follow-up に切ってある（[L74](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/single-file-convergence.md#L74)）。D3 は、セクションの先頭が SSTable の先頭と一致するので「将来の in-place 読みへ形式変更なしで移行できる」と書いている。
- **ロックファイルは消さないと決まっている。** single-process-lock の D8 は「ロックファイルは解放時も削除しない。…残置される `X.alopex.lock` / `.alopex.lock` は排他状態を持たない**不活性な痕跡**であり、配布物は従来どおり `X.alopex` 1 本だけコピーすればよい。」（[L134–L137](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/single-process-lock.md#L134-L137)）。alopex-db/alopex#595 も、v0.8.15 の終了後に「`x.alopex` と `x.alopex.lock` だけが残ります（方針どおり）」と書いている。r13 はロックファイルを消すとしており、この方針に反していた。

r15 は次のように組み直した。

1. **L1 は v0.8.8 の方式そのものから出発する。** 起動の 1 行ルール、サイドカー、収束、D7、D8 の削除の順、ロックはそのまま使う。
2. **変えるのは D13 (A) と (C) だけにする。** open はコンテナの表をその場で読み（展開しない）、サイドカーには変わった分だけを置く。close は変わった分だけを `X.alopex` に書き戻す。
3. **変わった分を `X.alopex` のどこに書くかは、前例のある 2 つの方式をモデルで比べて決めた。** 末尾に追記して新しい footer を書く方式（CouchDB、OpenBSD の btree.c）と、空きブロックに書いて 2 つのヘッダーを交互に書く方式（DuckDB、LMDB）である。形式を変えずに済み、旧版が読める前者を採る（§3.6）。
4. **外への約束は、制御された終わり方（close、エラーで止まったあとの close）に限る。** 強制終了と電源断では、何が壊れうるか、どう見分けるか、何に戻るかを書く（§3.3）。

採る方式の規則は R-FENCE、R-A-APPEND、R-A-SYNC1、R-A-FOOT、R-A-OPEN、R-A-REWRITE、R-PRUNE の 7 つで、比べた方式の規則は R-B-SYNC1、R-B-HDR、R-B-REUSE である。どれも同じ名前で TLA+ のモデル FM-STORAGE-003 に書いた（§5.9、§13.6）。r11〜r13 のモデル FM-STORAGE-001 と FM-STORAGE-002 は、同じ変更で取り下げた。

### 0.3 r16 で変えた理由

r15 の検査モデルのレビュー（[alopex-db/alopex#1021 review 6408307276](https://github.com/alopex-db/alopex/pull/1021#pullrequestreview-6408307276)、Blocker 2、High 5、Medium 1）を受けた。指摘を原因ごとにまとめると 3 つになる。設計の穴は、直す前に r15 のモデルで反例として再現した（§13.6）。

1. **どの表が生きていて、どこにあるかを、1 つの記録が決めていなかった。** r15 は、生きている表の集合を manifest に、表が `X.alopex` にあるかを manifest の記録に持たせ、R-A-REWRITE の後にはその記録が実際の `X.alopex` と食い違った。close は同じ表をもう一度足した（Blocker、r15 のモデルで再現）。集合を `sst/` の一覧から作る経路も残っていた（High）。r16 では、集合は manifest だけが決め（R-MAN）、表の置き場は選んだ footer だけが決める（R-A-APPEND）。
2. **モデルが、耐久になる順序の違う書き込みを 1 つの遷移にまとめていた。** Flush は表と manifest と `checkpoint.meta` を 1 遷移で書き、WAL を回収しなかった（Blocker）。R-FENCE は manifest と `lsm.wal` を 1 遷移で書いた（High）。Metadata・SectionIndex と footer は 1 つの記録で、電源断で別々に壊れなかった（High、再現）。末尾の footer を L に記録する前に同期していなかった（High、再現）。r16 では、出荷済みのコードと手本の順に合わせて遷移を分け、順序を規則にした（R-FLUSH、R-FENCE の 2 段、R-A-SYNC1 の位置、R-A-OPEN の同期）。v0.8.17 が残したサイドカーと新しい DB も始まりの状態に加え、その移行を R-MIG にした。
3. **旧版が close の後に読む値を、版と時刻まで見ていなかった。** close が書く Metadata の `wal_format_version` と、取り込んだ表の行の時刻（`ingest_ts`）が、v0.8.17 の reader で正しく読めるかを確かめていなかった（High）。r16 では R-VER と R-MAT にした。

証跡の書き方の指摘（Medium）は、強制終了と電源断の回数を別に数えるようにして、構成ごとに「強制終了だけ」「電源断だけ」「両方」と書き分けた。

r15 で比べた方式 (b)（空きブロックと 2 つのヘッダー）は、モデルから外した。上の 2 の穴は方式 (b) でも同じ原因で起き（§13.6）、r16 はその方式を採らないので、採らない方式の規則を保つ意味がない。比べた結果と手本は §3.6.3 に残す。

r16 の規則は R-FENCE、R-MIG、R-MAN、R-FLUSH、R-A-APPEND、R-A-SYNC1、R-A-FOOT、R-A-OPEN、R-A-REWRITE、R-PRUNE、R-VER、R-MAT の 12 で、規則ごとに手本を §5.2 に書いた。新しく足した規則の手本は、どれも出荷済みのコードか、固定したコミットの参考実装である。L2 より上（§6〜§10）は変えていない。指摘ごとの対応は §11.3 にある。

### 0.4 r17 で変えた理由

r15 の設計書のレビュー（[alopex-db/docs#60 review 6408376897](https://github.com/alopex-db/docs/pull/60#pullrequestreview-6408376897)、22 件）のうち 6 件は r16 で閉じていた。残る 16 件を原因ごとにまとめ、原因ごとに手本を先に探し、設計の穴は直す前にモデルで反例として再現した。指摘ごとの対応は §11.4 にある。

**1. 名前の公開の途中の状態と、残るファイル**（4 件）。r16 のモデルは、rename と unlink を、書いた遷移で耐久になるものとして扱っていた。実際には、rename も unlink も、親ディレクトリを同期するまでは電源断で前に戻りうる。出荷済みの `save_checkpoint_meta` も、rename の後に親ディレクトリを同期してから戻る（[checkpoint.rs L85–L102](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/checkpoint.rs#L85-L102)）。r17 のモデルは、名前ごとに「同じ OS から見える値」と「媒体にある値」を分け、ディレクトリの同期を別の遷移（`SyncDir`）にし、同期の I/O エラーで書き手が止まる遷移（`ErrStop`）を足した。広げたモデルでは、r16 の規則のままだと次の 4 つの反例が出た（§13.6）。

- open が見た名前を耐久にしないまま commit を受け付けると、その後の電源断で、open が頼った manifest や `lsm.wal` の名前が前に戻り、開けない（`no_open_dir_sync`）。
- Compaction が、入力を外した manifest の名前が耐久になる前に入力を消すと、電源断で前の manifest に戻り、それが指す入力がない（`delete_inputs_early`）。
- Drop が `lsm.wal` の削除を同期する前に残りを消すと、電源断で `lsm.wal` だけが戻り、manifest のないサイドカーになる（`prune_rest_early`）。
- R-A-REWRITE の途中の強制終了で残った `X.alopex.tmp` は、次の close が追記で終わると誰も消さず、`X.alopex` と並んで残る（`no_stage`）。

r17 は、これを手本のある規則で閉じた。R-PUB は、open が見た名前を耐久にしてから commit を受け付け、置き換えで外したものは置き換えた名前が耐久になってから消す（RocksDB の open が回復した状態を MANIFEST に書き直してから書き込みを受け付けること、MANIFEST の書き込みが失敗したときの隔離）。R-STAGE は、ロックを持った open が自分の一時ファイルを消す（出荷済みのステージングの照合、RocksDB の一時ファイル）。R-PRUNE の 2 段目は、`lsm.wal` の削除を同期してから残りを消す（出荷済みの `prune_sidecar` の順）。

close の約束も 2 つに分けた。r16 は、close とその後の Drop の削除をまとめて 1 つの約束にしていたので、close が成功を返した後に削除が失敗すると、約束が守られたかを呼び出し側が知る方法がなかった。r17 では、close の成功は「`X.alopex` が完成していて、中身も名前も耐久である」ことだけを意味し、サイドカーの削除は Drop の後始末とした（§3.3.1）。SQLite の `sqlite3WalClose` も、checkpoint の後の WAL の削除の結果を close の戻り値に含めない。モデルでは、前者を新しい不変条件 `UnitCopyAfterClose`、後者を `SingleFileAtRest` で確かめる。

残りの指摘（記録の自己検査、末尾の確かめ方、出荷済みの外部の約束、結果の分からない書き込み、費用の計測）の扱いは §11.4 の表にある。

### 0.5 r18 で変えた理由

この節の状態の数は、r18 のモデルで出した数である。現在のモデルの数は §13.6 にある。

r15 の設計書のレビュー（[alopex-db/docs#60 review 6408376897](https://github.com/alopex-db/docs/pull/60#pullrequestreview-6408376897)、22 件）のうち、r16 と r17 で 10 件を閉じた。残る 12 件を原因ごとにまとめると 5 つになる。原因ごとに手本を先に探し、設計の穴は、直す前に、r17 の規則に戻したモデルで反例として再現した（§13.6）。指摘ごとの対応は §11.5 にある。

**1. 開くときに、サイドカーが記録していない位置の footer を使っていた**（2 件、[comment 4975832790](https://github.com/alopex-db/docs/pull/60#discussion_r4975832790)、[comment 4975832850](https://github.com/alopex-db/docs/pull/60#discussion_r4975832850)）。r17 の R-A-OPEN は、`lsm.wal` がある open で、末尾の footer が使えればそれを使った。しかし末尾の 64 バイトは、追記の途中で止まった表のバイトが footer の形をしているだけかもしれない。表は SSTable の生のバイト列なので、値の中に footer と同じ 64 バイトを置ける。r18 のモデルは、表のバイトが footer に見える場合（`Forge`）を持つ。r17 の選び方に戻すと、最初の close が表を足したところで強制終了し、次の open がその表のバイトを footer として使って開けない反例が出た（`adopt_end_footer`、`RecoverOpens`、2,451 状態）。

r18 の R-A-OPEN は、`lsm.wal` がある open では、サイドカーが記録した位置の footer だけを使い、末尾のバイトは見ない。記録は 2 つある。manifest の L と、R-A-REWRITE が rename の前に manifest に書く書き直し先（長さと footer の 64 バイト）である。`X.alopex` がちょうど書き直し先で、その footer が使えればそれを使い、そうでなければ L の footer を使う。L の footer が使えなければ、空の DB に戻らずに失敗する（D4）。SQLite の WAL も、frame の salt が WAL のヘッダーと合わなければその frame を使わず（[wal.c L1032–L1047](https://github.com/sqlite/sqlite/blob/b0bd9841a570a7548fe027cecb06ade67664dafd/src/wal.c#L1032-L1047)）、回復は commit の frame が持つ DB の大きさだけを使う（[L1543–L1556](https://github.com/sqlite/sqlite/blob/b0bd9841a570a7548fe027cecb06ade67664dafd/src/wal.c#L1543-L1556)）。書き直し先を使ったときは、`X.alopex` とその名前を耐久にしてから、L をその位置に書き直す（`Rerecord`）。

`lsm.wal` がない open は、出荷済みのとおり末尾の footer を使う。`lsm.wal` を消すのは、footer を書いた後に `X.alopex` 全体を同期した後だけなので（R-PRUNE）、そのときの末尾の footer は、全体が耐久な `X.alopex` の footer である。r17 の R-A-SYNC1（footer の前の同期）は、強制終了の後に見えた末尾の footer を信じるための規則だった。r18 では、信じる footer が全体の同期の後のものだけになったので、R-A-SYNC1 を外した。安全な構成はすべて R-A-SYNC1 なしで調べた（§13.6）。

**2. 採番と所有の位置**（2 件、[comment 4975832825](https://github.com/alopex-db/docs/pull/60#discussion_r4975832825)、[comment 4975832885](https://github.com/alopex-db/docs/pull/60#discussion_r4975832885)）。r17 の R-FENCE は、`lsm.wal` を新しく作るときに、`checkpoint.meta` と次の時刻をどこから始めるかを決めていなかった。出荷済みの rehydrate は、footer の `wal_sequence_number`（収束した LSN）で `checkpoint.meta` を書き、空の WAL をその次から作る（D5、[container.rs L552–L574](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/container.rs#L552-L574)）。また r17 の manifest は表の集合だけを持ち、その集合が WAL のどこまでを含むかを持たなかった。そのため、Flush が manifest を置き換えた後、`checkpoint.meta` を進める前に止まると、回復は同じ取り込みの記録を WAL からもう一度再生し、取り込んだ表を「集合の表」と「Flush 前の表」の両方として持った。r18 のモデルは時刻の採番と、表を誰が持つかを持つ。r17 の規則に戻すと、R-FENCE の直後の強制終了で次の時刻が応答済みの時刻を下回る反例（`no_init_pos`、`MonoTs`、44 状態）と、Flush の manifest の後の強制終了で同じ取り込みを二重に持つ反例（`no_applied`、`NoDoubleOwn`、294 状態）が出た。

r18 は R-SEQ を足した。R-FENCE は、manifest の Flush 済みの位置 `flushed_lsn` と `checkpoint.meta` を、footer の `wal_sequence_number` にする（出荷済みの D5 と同じ値）。Flush は、集合と `flushed_lsn` を 1 回の manifest の置き換えで変える。回復は、`checkpoint.meta` と `flushed_lsn` の大きい方より後の記録だけを再生し、次の位置を「再生した最後の位置と、その開始位置の大きい方 + 1」にする。出荷済みの回復（[mod.rs L665–L712](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/mod.rs#L665-L712)）に `flushed_lsn` を足したものである。RocksDB も、Flush の MANIFEST の記録に、その Flush で要らなくなった WAL の番号を持たせ（[db_impl_files.cc L975–L1000](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl_files.cc#L975-L1000)）、回復はそれより前の WAL を再生しない。単一ノードでは `commit_ts` は `commit_lsn` と同じ値である（出荷済みの再生は lsn を時刻にも使う。[mod.rs L2243–L2257](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/mod.rs#L2243-L2257)）。

**3. commit の受付と、close・`converge()` の境**（2 件、[comment 4975832858](https://github.com/alopex-db/docs/pull/60#discussion_r4975832858)、[comment 4975832910](https://github.com/alopex-db/docs/pull/60#discussion_r4975832910)）。r17 の close は、最後の MemTable を Flush した後に入った commit を `X.alopex` に入れないまま成功を返せた。r17 の `converge()` は次の close に印を付けるだけで、出荷済みの「単体でコピーしても完全に復元できる」約束（[mod.rs L1034–L1047](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/mod.rs#L1034-L1047)）を守っていなかった。r18 のモデルは、close と `converge()` の各段階の間に commit が入る遷移を持つ。commit の受付を止めないと、close が成功を返した後の `X.alopex` に応答済みの commit がない反例が出た（`no_commit_lock`、`UnitCopyAfterClose`、670 状態）。`converge()` を印だけにすると、戻った後の `X.alopex` に応答済みの commit がない（`converge_mark_only`、`UnitCopyAfterClose`、27 状態）。close が戻った後の commit を Drop が見ずにサイドカーを消すと、その commit が消える（`drop_not_current`、`OldNeverWrong`、164 状態）。

r18 は R-ADMIT と R-CONV を足し、R-PRUNE に条件を足した。R-ADMIT は、close と `converge()` が始まりから戻るまで commit を受け付けないことである。出荷済みの `converge()` も `commit_lock` を持って収束する（[mod.rs L1043–L1047](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/mod.rs#L1043-L1047)）。close が戻った後の commit は、出荷済みのとおり受け付ける（close はハンドルを閉じない。[L1157–L1168](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/mod.rs#L1157-L1168)）。R-CONV は、`converge()` が出荷済みの約束を守ることである。close と同じ手順で `X.alopex` に書き、応答済みの commit がすべて `X.alopex` にあって耐久になってから戻り、L をその位置に記録して運転を続ける。R-PRUNE は、close の後に commit があれば、Drop がもう一度収束してから `lsm.wal` を消す。出荷済みの Drop も、commit が付ける印（[mod.rs L1853–L1854](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/mod.rs#L1853-L1854)）を見て収束し直す（D6）。何も変わっていなければ、close は何も書かない（[L1062–L1065](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/mod.rs#L1062-L1065)）。

**4. 結果の分からない取り込み**（1 件、[comment 4975832895](https://github.com/alopex-db/docs/pull/60#discussion_r4975832895)）。r17 の試験の項目は、取り込みが失敗したら表を消すとしていた。commit 記録が全部届いた後で同期だけが失敗すると、回復がその記録を再生し、表がなければ開けない。r18 のモデルは、記録の同期の失敗（`IngestFail`）を持つ。表を消すと、その後の open が開けない反例が出た（`delete_uncertain`、`RecoverOpens`、75 状態）。r18 は R-UNC を足した。結果の分からない取り込みの表は、回復が記録を再生するか、ないと決めるまで消さない。出荷済みの overflow も、結果の分からない参照の後は spool を残して writer を止める（[wal-overflow-format L57–L63](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/wal-overflow-format.md#L57-L63)）。

広げたモデルでは、もう 1 つ穴が見つかった。回復が再生した記録を確定とするのは、その `lsm.wal` が耐久になった後でなければならない。r18 の最初のモデルは open の時点で決めていたので、決めた後の電源断で `lsm.wal` が前に戻り、確定とした取り込みが消えた（`decide_before_sync`、`AckedSurvive`、340 状態）。RocksDB の open も、回復した記録を Flush し（[db_impl_open.cc L1935–L1943](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl_open.cc#L1935-L1943)）、新しい WAL を同期し（[L2838](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl_open.cc#L2838)）、MANIFEST に書いてから（[L2855](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl_open.cc#L2855)）書き込みを受け付ける。r18 の R-UNC は、再生した記録の結果を、`lsm.wal` の名前を耐久にした後で決める。

**5. 記録の形式と自己検査**（4 件、[comment 4975832802](https://github.com/alopex-db/docs/pull/60#discussion_r4975832802)、[comment 4975832809](https://github.com/alopex-db/docs/pull/60#discussion_r4975832809)、[comment 4975832817](https://github.com/alopex-db/docs/pull/60#discussion_r4975832817)、[comment 4975832948](https://github.com/alopex-db/docs/pull/60#discussion_r4975832948)）。どれも記録のバイトの決め方で、モデルは記録を値として持つので、モデルの外で手本に合わせて決めた（§5.1、§5.2、§6.1）。

- **R-REC。** サイドカーの manifest に、版、全体の長さ、中身、全体の CRC32 を持たせ、使う前に版、長さ、CRC を確かめる。版と CRC の検査は出荷済みの `checkpoint.meta`（固定 24 バイトで長さの欄はない。[checkpoint.rs L41–L80](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/checkpoint.rs#L41-L80)）から、長さの欄は出荷済みの WAL の 1 件の枠（[wal.rs L412–L458](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/wal.rs#L412-L458)）から写す。r17 の bincode の manifest は自分の長さも CRC も持たず、キー範囲の 1 バイトが変わっても読めた。
- **R-VER。** サイドカーの `lsm.wal` の版は、v0.8.17 が通常の経路でも overflow の経路でも拒む 4 にする。v0.8.17 は 2 より新しい版を拒み（[wal.rs L278–L283](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/wal.rs#L278-L283)）、overflow の経路は 3 だけを別に認める（v0.8.17 の [overflow.rs L269–L281](https://github.com/alopex-db/alopex/blob/62e890258a775a33f1e7d1fb823a6ac621938a88/crates/alopex-core/src/lsm/wal/overflow.rs#L269-L281)）。close が書く Metadata の `wal_format_version` は 2 のままにする。
- **WAL の版 4 の commit 記録。** §6.1 の commit 記録は、新しい種類の記録（種類 4）にし、欄の並びを §6.1 に書いた。出荷済みの reader は知らない種類を拒む（[wal.rs L102–L120](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/wal.rs#L102-L120)）。種類 3 は overflow の参照がすでに使っている（[wal-overflow-format L50–L55](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/wal-overflow-format.md#L50-L55)）。
- **R-SST。** `X.alopex` の表の Bloom や索引で「キーがない」と答える前に、その表の全体を、そのバイトの外にある期待値で 1 度確かめる。期待値は、選んだ footer の SectionIndex の `SectionEntry.checksum`（[section.rs L68](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/storage/format/section.rs#L68)、[reader.rs L224–L230](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/storage/format/reader.rs#L224-L230)）か、`sst/` の表の全体の CRC（[sstable.rs L886–L900](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/sstable.rs#L886-L900)）で、読んだバイトから期待値を作らない。確かめるのは、プロセスごと、表ごとに 1 度で、その表を初めて枝刈りに使うときである。索引や Bloom にブロックごとの CRC を足すのは形式の変更なので採らない。

費用の指摘（[comment 4975832929](https://github.com/alopex-db/docs/pull/60#discussion_r4975832929)）は、§13.4 の計測の項目に足した。何も変わっていない close が何も書かないことは、出荷済みの D6 のとおりで、モデルの `CloseNoop` で確かめた。

r18 の規則は 19 で、そのうち 15 に外すための定数がある（§5.2。r19 で、成功を返す位置の定数を R-PRUNE と R-CONV に足した）。r17 の 14 から R-A-SYNC1 を外し、R-SEQ、R-ADMIT、R-CONV、R-UNC、R-REC、R-SST を足した。R-REC と R-SST は記録のバイトの規則なので、モデルにない。

### 0.6 r19 で変えた理由

r18 の再レビュー（依頼者が 2026-12-19 に共有。PR には投稿されていない）は、設計書 High 2、Medium 1、Low 1、モデル High 1、Low 1 で、Blocker はなかった。r15 の 22 件のうち 20 件は規則表で手順ごと閉じていると確かめられ、残る 2 件（[comment 4975832817](https://github.com/alopex-db/docs/pull/60#discussion_r4975832817)、[comment 4975832858](https://github.com/alopex-db/docs/pull/60#discussion_r4975832858)）は、規則表では閉じているのに、後段の文が古い指示のままだった。原因は 3 つで、規則と要件（§3.1、§3.2）は変えていない。指摘ごとの対応は §11.6 にある。

1. **規則を変えたときに、後段の文を直していなかった。** §5.7、§16、§17 は WAL の版を「実装の段階で決める」としていたが、R-VER は版 4 に決めている。版 3 を選ぶと、v0.8.17 の overflow の reader がサイドカーを開く。§16 と §18 は、r17 までの「`converge()` は次の close の印」と、r18 で外した R-A-SYNC1 の同期の順を残していた。r19 では、19 の規則を述べる文を本書と台帳の全体で探し、規則表と食い違う文をすべて直した（決定 2 の manifest の形も含む）。
2. **R-REC の手本を写し間違えていた。** 出荷済みの `checkpoint.meta` は固定 24 バイト（版 u32、`checkpoint_lsn` u64、`created_at` u64、CRC32）で、長さの欄はない（[checkpoint.rs L10–L80](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/checkpoint.rs#L10-L80)）。長さの欄を持つのは WAL の 1 件の枠である（[wal.rs L412–L458](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/wal.rs#L412-L458)）。R-REC のバイトの並びは変えず、版と CRC の検査は `checkpoint.meta` から、長さの欄は WAL の枠から写すと書き分けた。
3. **モデルが、設計の約束より早く成功を返していた。** R-PRUNE と §3.3.1 は、close が成功を返すのは `X.alopex` の中身と名前が耐久になった後（書き直しでは rename の後の親ディレクトリの同期の後）とし、R-CONV は、`converge()` が戻る前に manifest の L を新しい末尾にするとしている。r18 のモデルは、書き直しの rename の直後と、`converge()` の L の記録の前に成功を返していた。データが消える手順はなかったが、設計が戻りに課した順序をモデルが検査していなかった。r19 では、不変条件 `ReturnAfterDurable`（成功を返した後は `X.alopex` の名前が耐久で、`converge()` なら耐久な manifest の L が `X.alopex` の末尾を指す）を足し、r18 の順のままで反例を出してから（書き直しの close で 80 状態、`converge()` で 158 状態）、戻る位置を名前の同期の後（`RwSynced`）と manifest の同期の後（`CvRet`）に移した。この順を外す構成 `return_early` も足した。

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
- 旧形式の単一ファイル（`AlopexFileWriter` / `AlopexFileReader`、セクション、footer）。r15 以降はこれがそのまま `X.alopex` の形式で、close はこの形式のセクションと footer を末尾に足す（§5.2）。
- `TableLocation::Embedded` と `open_at`（[`sstable.rs` L840](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/crates/alopex-core/src/lsm/sstable.rs#L840)、[L1117](https://github.com/alopex-db/alopex/blob/77cb4b6b66f521df5ba6b3a518bbf9b12bd4b721/crates/alopex-core/src/lsm/sstable.rs#L1117)）。単一ファイルの中の表を、位置と長さで、その場で読む。§5.6 のリーダーはこの読み方を使う。

## 2. 設計原則

| 原則 | 内容 |
|---|---|
| **確定点は 1 つ** | 論理的な内容（行、カタログ、索引、ジョブ状態、取り込んだファイル）の可視性は L2 の commit 記録だけが決める。L1 の manifest の置き換えと close の追記（§5.2）は、論理内容を変えない物理変更（Flush、Compaction、回収、収束）だけを確定する |
| **物理変更は内容を変えない** | 物理変更は、保持すべきどの時刻で読んでも結果を変えてはならない。変えうる操作は物理変更ではなく、論理的な変更として L2 を通す |
| **事実の持ち主は 1 つ** | ある事実を決める場所はレイヤーごとに 1 か所だけ。他のレイヤーは参照するだけで、推定や補正をしない |
| **保持は契約** | 古い版を回収してよい下限は、保持者の登録から L2 が一か所で計算する。回収する側は数値を受け取るだけで、理由を推定しない |
| **読み手は組で固定する** | 読み手は読み取り時刻・MemTable・版・スキーマを一つの操作でまとめて取得し、最後の利用者まで保持する |
| **失敗はデータ欠落にしない** | 読めない表、書けない記録、状態が不明な同期は、成功扱いで続行せずエラーにする。再試行できる失敗は競合として返す |
| **下位は上位に依存しない** | 依存は上位から下位への一方向。上位から下位へは要求と数値（下限、ヒント）だけを渡す |
| **消すのは持ち主の同意の後** | 表のファイル、WAL、旧版、差分は、「まだ要る」と表明する持ち主がすべて外れたときだけ消す。サイドカーを消すのは、`X.alopex` に収束して同期した後で、出荷済みの順（`lsm.wal` → `checkpoint.meta` → `sst/` → `X.alopex.d/`）だけにする（§3.4、R-PRUNE）。ロックファイルは消さない（single-process-lock の D8） |
| **許可は受け取った証拠で** | 次の処理を許可する層は、前提となる事実（耐久化、適用済みの位置、所有権、回収した境界）を、その事実を持つ層から証拠として受け取って照合する。現在の状態から推定しない（§3.4） |
| **確定は 1 つの記録で** | 1 つの変更が確定する記録は 1 つだけで、部分的に書かれた記録は捨てるか完了させる。前提は記録より前に耐久化し、残りの作業は記録の後に冪等に行う（§3.5） |
| **手本に従う** | L1 は AlopexDB が v0.8.8 で出荷した方式（サイドカーと収束、起動の 1 行ルール、D7、D8、ロック）から出発し、変えるのは D13 (A)(C) の部分だけにする。変えた部分の書き方は、同じ問題を解いた実装（CouchDB、OpenBSD の btree.c、SQLite の WAL、RocksDB）の固定したコミットの手順を写す。写した箇所ごとに出典の行を書き、手本のない規則は作らない（§3.6） |
| **正本は常に 1 つ** | どの時点でも正本は 1 つで、出荷済みの 1 行ルールで決まる。`X.alopex.d/lsm.wal` があればサイドカーが正本で、`X.alopex` はサイドカーが記録した範囲だけが読まれる（D7、R-A-OPEN）。なければ `X.alopex` が正本である。制御された終わり方（close、エラーで止まった後の close）の後は `X.alopex` だけが正本として残る（§3.3）。キャッシュと用途別の写しはサイドカーかメモリに置き、正本にはしない |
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

### 3.3 層の外側の約束：終わり方ごとに何が残るか

DB のパスを `X.alopex` とする。永続化層（L1）が外に約束することを、プロセスの終わり方ごとに決める。約束するのは制御された終わり方だけで、強制終了と電源断では「何が壊れうるか、どう見分けるか、何に戻るか」を書く。依頼者の言葉（2026-12-18）は「それが約束出来ない状況になるなら壊れて当然です。そもそも失敗しない前提のシステムなんてクソです。」である。

#### 3.3.1 制御された終わり方の約束

| 終わり方 | 約束 | 出典 |
|---|---|---|
| close が成功を返す | `X.alopex` は完成していて、中身も `X.alopex` という名前も耐久である。`X.alopex` だけを写せば、応答済みの commit がすべて読め、v0.8.8〜v0.8.17 もその `X.alopex` を読める。close の成功はこの意味だけを持ち、サイドカーがまだあるかどうかには依らない | 出荷済みの収束は、一時ファイルの同期、rename、親ディレクトリの同期の後で成功を返す（[container.rs L313–L385](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/container.rs#L313-L385)）。単一ファイルの意味は [single-file-convergence L16](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/single-file-convergence.md#L16) |
| close の後でハンドルを Drop する（プロセスの正常な終了を含む） | Drop がサイドカーを消す（R-PRUNE）。消し終われば、残る名前は `X.alopex` と、排他状態を持たないロックファイル `X.alopex.lock` だけである。消す途中でファイルシステムが削除や同期を拒めば（I/O エラー）、単一ファイルの約束は守れない（下の 4 行目と同じ種類の失敗である）。Drop はそれを記録して止め、サイドカーが残る。残ったサイドカーは正本で（D7）、close が書いた `X.alopex` と同じ状態を表すので、次の open がそれを開き、次の close が収束する。この失敗は close の戻り値には出ない | Drop はエラーを返せないので記録だけする（[mod.rs L2131–L2174](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/mod.rs#L2131-L2174)、D6）。SQLite の `sqlite3WalClose` も、checkpoint の後の WAL の削除の結果を close の戻り値に含めず、削除の後にディレクトリを同期しない（[wal.c L2595–L2665](https://github.com/sqlite/sqlite/blob/b0bd9841a570a7548fe027cecb06ade67664dafd/src/wal.c#L2595-L2665)）。ロックファイルは [single-process-lock L134–L137](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/single-process-lock.md#L134-L137) と alopex-db/alopex#595 |
| commit や Flush がエラーで止まり（結果が分からない書き込みの後は writer を止める。§6.1）、その後に close する。`X.alopex` には書ける | 上の行と同じ。close は、再オープンと同じ回復（WAL の再生）で確定した状態を決めてから収束する | writer を止める規則は [release/v0.8.17 L210–L211](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/release/v0.8.17.md#L210-L211) と [wal-overflow-format L57–L63](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/wal-overflow-format.md#L57-L63) |
| `X.alopex` 自体に書けない（I/O エラー、容量不足）ので close が失敗する | 単一ファイルの約束は守れない。close はエラーを返し、サイドカーを消さない。サイドカーが正本のまま残り（D7）、次の open が回復し、次の close が収束する。応答済みの commit は失われない | D6（close はエラーを返す正規の経路）と D7（[L65–L66](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/single-file-convergence.md#L65-L66)） |

r16 までは 1 行目と 2 行目を 1 つの約束にしていた。r17 で分けたのは、close が成功を返した後に Drop の削除が失敗したとき、約束が守られたかを呼び出し側が知る方法がなかったからである（[docs#60 comment 4975832870](https://github.com/alopex-db/docs/pull/60#discussion_r4975832870)）。close の戻り値が約束するのは `X.alopex` の完成だけで、モデルでは不変条件 `UnitCopyAfterClose` で確かめる。Drop の削除が終わった状態は `SingleFileAtRest` で確かめる（§5.9）。

ロックファイルを残すのは r15 で新しく決めたことではなく、出荷済みの方針である。single-process-lock の D8 は、削除すると「A が unlink → B が同名の新 inode を作ってロック → C も新 inode をロック」という取り違えが起きるので消さない、と理由も書いている。r13 はこれに反して消すとしていた（§11.2）。

#### 3.3.2 強制終了・電源断・媒体の故障で何が起きるか

約束しない終わり方で起きうることと、その見分け方、戻る先を次の表で決める。表の各行は、§13.6 のモデルの遷移と不変条件に対応する（モデルにない行はそう書く）。

| 起きること | 残る状態 | 見分け方 | 戻る先 | モデル |
|---|---|---|---|---|
| 運転中の強制終了 | `X.alopex` と、正本のサイドカー（`lsm.wal` あり） | `lsm.wal` がある（1 行ルール） | WAL を、`checkpoint.meta` と manifest の `flushed_lsn` の大きい方より後から再生する（R-SEQ）。`X.alopex` は、サイドカーが記録した位置の footer だけを読む。`X.alopex` が記録した書き直し先とちょうど同じならその footer を、そうでなければ長さ L で終わる footer を使い、末尾のバイトは見ない。書き直し先を使ったときは、`X.alopex` とその名前を耐久にしてから L を書き直す（R-A-OPEN）。次の時刻は、応答済みのどの時刻よりも大きい。応答済みの commit はすべて残る | `Kill`、`OpenWal`、`Rerecord`、`AckedSurvive`、`RecoverOpens`、`MonoTs`、`no_init_pos`・`no_rerecord` の反例 |
| Flush の途中での強制終了・電源断 | 表だけ、または表と manifest があり、`checkpoint.meta` は前のまま | manifest と `checkpoint.meta` | manifest の集合を読み、`checkpoint.meta` と manifest の `flushed_lsn` の大きい方より後の WAL を再生する（R-SEQ）。manifest の集合に入った記録は再生しないので、取り込んだ表を集合と Flush 前の表の両方に持つことはない。WAL は最後に回収する（R-FLUSH） | `FlushStart`、`FlushMan`、`FlushCkpt`、`FlushReclaim`、`NoDoubleOwn`、`ckpt_before_manifest`・`reclaim_first`・`no_applied` の反例 |
| close の追記の途中での強制終了・電源断 | 末尾に、途中まで書いたセクションや footer がある。表のバイトが footer の形をしていることもある | `lsm.wal` がある（close の追記は `lsm.wal` を消す前に行う） | 長さ L で終わる footer を使う。末尾のバイトは、footer に見えても使わない（R-A-OPEN）。追記した分は死んだバイトとして残り、次の close がその後ろに追記する | `AppSec`、`AppIdx`、`AppFoot`、`Power`、`RecoverOpens`、`Forge` を入れた構成、`adopt_end_footer` の反例 |
| footer の後の同期（R-PRUNE の 1 回目）の前の電源断 | footer が消える・残る・途中で切れる | 同上 | 同上。`lsm.wal` は、この同期の後でしか消さないので、まだ残っている | `Sync2`、`prune_before_sync` の反例 |
| サイドカーを消す途中での強制終了・電源断 | `lsm.wal` だけが消えて `checkpoint.meta` や `sst/` が残る。電源断では `lsm.wal` の削除が戻ることがある | `lsm.wal` がない、またはある | `lsm.wal` がなければ `X.alopex` だけを読み、残ったサイドカーは死んだサイドカーとして次の open が作り直す（出荷済みの D8 の説明と同じ）。`lsm.wal` が戻ったときは、残りをまだ消していないので（R-PRUNE の 2 段目）、サイドカーはそろった正本で、1 行目と同じく開く | `PruneWal`、`SyncDir`、`PruneRest`、`SingleFileAtRest`、`prune_rest_early` の反例 |
| `converge()` の途中、または戻った後の強制終了・電源断 | 途中なら close の追記の途中と同じ。戻った後は、manifest の L が新しい footer を指し、その後の commit は `lsm.wal` にある | `lsm.wal` がある | 途中なら上の行と同じ。戻った後なら L の footer を使い、その後の commit を WAL から再生する。`X.alopex` に入った表の `sst/` の写しは、L を書いた manifest が耐久になってから消すので、戻った manifest が指す表もある（R-CONV、R-PUB） | `CvBegin`、`Rebase`、`RebaseDel`、`Conv` を入れた構成、`converge_mark_only` の反例 |
| 全体の書き直し（R-A-REWRITE）の途中での強制終了・電源断 | `X.alopex.tmp` が残る。`X.alopex` は前のまま。rename の後、親ディレクトリの同期の前の電源断では、rename が戻り、前の `X.alopex` と `X.alopex.tmp` が残ることがある | `X.alopex.tmp` は正本にしない（ステージングは昇格しない。[wal-overflow-format L452–L477](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/wal-overflow-format.md#L452-L477)） | 前の `X.alopex` とサイドカーから開く（`lsm.wal` は close が成功を返すまで消さない）。open は、ロックを持った後、`X.alopex.tmp` を消す（R-STAGE） | `RwTmp`、`RwRename`、`SyncDir`、`Power`、`no_stage` の反例 |
| rename か unlink の後、親ディレクトリの同期の前の電源断 | manifest、`checkpoint.meta`、`lsm.wal` の名前が、置き換えの前に戻ることがある。どの名前が指すファイルも、置き換えの前か後の完全なファイルである | 名前が指すファイルの中身（manifest と `checkpoint.meta` の CRC、WAL の版） | 戻った名前で開く。戻った状態でも開けるように、置き換えで外したもの（Compaction の入力の表）は、外した manifest の名前が耐久になってから消す。open は、見た名前を耐久にしてから commit を受け付けるので（R-PUB）、開いた後の電源断で、open が頼った名前が戻ることはない | `SyncDir`、`Power`、`CompactDel`、`no_open_dir_sync`・`delete_inputs_early` の反例 |
| 強制終了の後に v0.8.17 が開く | 新しい版のサイドカー | v0.8.17 は WAL の版が自分の上限より新しいので拒む（[wal.rs L278–L283](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/wal.rs#L278-L283)） | v0.8.17 は何も読まずにエラーを返し、何も書かない。新しい版で開けば上の行に戻る | `OldSession`、`OldNeverWrong`、`no_fence` の反例 |
| v0.8.17 の強制終了の後に新しい版が開く | 版 2 の `lsm.wal` と `sst/` | WAL の版が 2 | manifest を読まずに `sst/` の一覧で集合を作って WAL を再生し、Flush し、manifest を書いてから `lsm.wal` を新しい版のものに置き換える（R-MIG） | `OpenV2`、`MigFlushStart`、`MigMan`、`MigWal`、`mig_reads_manifest` の反例 |
| 媒体の故障で、同期済みのセクションのバイトが壊れる | footer は有効で、それが指すセクションの CRC が合わない | セクションの CRC（D4 の 3 層目）、表のブロックごとの CRC | open または読み取りがエラーになる。前の footer に戻ったり、空の DB として開いたりしない（D4） | モデルにない（§13.6） |
| 取り込みの commit 記録の同期が失敗する | 記録が `lsm.wal` に届いたかどうか分からない。表は `sst/` にある | 同期の戻り値 | writer を止め、表を消さない（R-UNC）。次の open が記録を再生すれば取り込みは確定し、再生しなければ表は集合に入らず、Drop の後始末で消える。確定したかどうかは、open が `lsm.wal` の名前を耐久にした後で決める（R-UNC） | `IngestFail`、`StopEnd`、`OpenWal`、`SyncDir`、`delete_uncertain`・`decide_before_sync` の反例 |
| 同期が失敗する、または成功と言って書いていない | 書いたかどうか分からない | 同期の戻り値 | 同期の失敗は writer を止め、再オープンの回復に任せる。名前の同期が失敗したときは、置き換えで外したものも新しいものも消さない（R-PUB）。成功と言って書いていない媒体は対象外 | 同期の失敗は `ErrStop`（止まった書き手は何も消さずに終わり、次の open が回復する）。成功と言って書いていない媒体はモデルにない |

電源断の耐久性は、AlopexDB はまだ主張していない（「Power-loss guarantees must be justified separately from process-crash tests.」[wal-overflow-format L325–L337](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/wal-overflow-format.md#L325-L337)）。上の表の電源断の行は、同期の順序の規則が電源断でも成り立つことをモデルで確かめた範囲を書いたもので、実機の電源断で検証したものではない（§13.1）。

### 3.4 削除の契約

- **サイドカーを消すのは R-PRUNE だけ。** close が `X.alopex` に収束し、footer の後に同期した後（R-A-REWRITE では rename の後に親ディレクトリを同期した後）でだけ、Drop が出荷済みの順（`lsm.wal` → `checkpoint.meta` → `sst/` → `X.alopex.d/`）で消す（D8、[L67](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/single-file-convergence.md#L67)）。`lsm.wal` を消して親ディレクトリを同期した時点が確定点で、それより前に止まればサイドカーが正本、後なら `X.alopex` が正本である。残りは確定点の同期が成功した後でだけ消す（出荷済みの [`prune_sidecar`](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/container.rs#L590-L616)）。
- **運転中は、表のファイルを版が参照しなくなってから消す。** サイドカーの `sst/` の表は、メモリの版、読み手の版、`pending_outputs`（§5.4）、同期済みのサイドカーの manifest（§5.1）のどれも参照しなくなったときだけ消す。`X.alopex` の中のセクションは運転中に消さない。どの版も参照しなくなったセクションは、次の close の footer に載らない死んだバイトになる。Compaction の入力の表は、入力を外した manifest の名前が耐久になってから消す（R-PUB）。
- **死んだバイトは全体の書き直しでだけ回収する（R-A-REWRITE）。** その場で上書きして詰めることはしない。
- **消さないもの。** ロックファイル（single-process-lock の D8）、利用者の名前のファイル、通常のファイルでない `X.alopex.tmp`（R-STAGE は消さずに open を失敗させる）。通常のファイルの `X.alopex.tmp` は、ロックを持った open が消す（R-STAGE）。

### 3.5 原子単位

1 つの変更が確定する記録は 1 つだけである。前提は記録より前に同期し、残りの作業は記録の後に行う。

| 変更 | 前提（記録より前に同期する） | 確定する記録 | 記録の後の作業 | 出典 |
|---|---|---|---|---|
| commit | （取り込みがあれば）表のファイル（§5.3） | `lsm.wal` への commit 記録の追記と同期（出荷済み） | MemTable への適用、`visible_ts` の前進（§6.1） | 出荷済みの WAL |
| Flush、Compaction | 出力の表のファイルとそのディレクトリ | サイドカーの manifest の置き換え（一時ファイル、同期、rename、ディレクトリの同期） | ディレクトリの同期が成功した後で、入力の表のファイルを消してよくなる（R-PUB、§3.4） | 出荷済みの `save_checkpoint_meta`（[checkpoint.rs L85–L102](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/checkpoint.rs#L85-L102)）、RocksDB の MANIFEST |
| close の収束（追記） | なし（r18 で R-A-SYNC1 を外した） | 追記したセクション、Metadata、SectionIndex、footer を書いた後の 1 回の同期（R-A-FOOT、R-PRUNE の 1 回目）。`lsm.wal` がある間は、この footer を記録するまで使わない（R-A-OPEN） | サイドカーを消す（R-PRUNE） | CouchDB `commit_data`、btree.c |
| `converge()` | close の収束と同じ | close の収束の同期の後、manifest の L をその footer に置き換える（R-CONV） | `X.alopex` に入った表の `sst/` の写しを消す（その manifest が耐久になった後） | 出荷済みの `converge()` |
| 全体の書き直し | `X.alopex.tmp` の同期 | rename と親ディレクトリの同期 | サイドカーを消す（R-PRUNE） | 出荷済みの収束 |

**名前で公開するものの 3 つの状態。** manifest、`checkpoint.meta`、`lsm.wal`、R-A-REWRITE の `X.alopex` は、一時ファイルを同期して rename し、親ディレクトリを同期して公開する。`lsm.wal` の削除も、unlink と親ディレクトリの同期である。どれも次の 3 つの状態を通り、その間で止まりうる（[docs#60 comment 4975832863](https://github.com/alopex-db/docs/pull/60#discussion_r4975832863)、[comment 4975832918](https://github.com/alopex-db/docs/pull/60#discussion_r4975832918)）。

| 状態 | 同じ OS から見える名前 | 電源断の後に残る名前 | この状態でしてよいこと |
|---|---|---|---|
| 公開の前（rename の前） | 前のもの | 前のもの | 何も変わっていない。一時ファイルは正本にしない |
| 見えるが耐久でない（rename か unlink の後、ディレクトリの同期の前） | 新しいもの | 前のものか新しいもののどちらか | 新しい名前を前提にした削除も、次の段の公開もしない。ここで同期が失敗したら、どちらが残ったか分からないので、書き手を止め、前のものも新しいものも消さない |
| 耐久（ディレクトリの同期の後） | 新しいもの | 新しいもの | 置き換えで外したものを消してよい。次の段に進んでよい |

open が見た名前は、前のプロセスが耐久にしたかどうか分からない（強制終了は 2 つ目の状態を残す）。そこで open は、見た名前を耐久にしてから commit を受け付ける（R-PUB）。RocksDB の open も、回復した状態を MANIFEST に書き直し、CURRENT を置き換えてから書き込みを受け付ける（[db_impl_open.cc L2855](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl_open.cc#L2855)）。close の成功は、`X.alopex` の中身と名前が 3 つ目の状態になったことである（§3.3.1）。

### 3.6 手本と、追記の方式を選んだ理由

#### 3.6.1 出荷済みの方式から残すもの

| 残すもの | 出典（alopex `f172b390`） |
|---|---|
| サイドカー `X.alopex.d/`（`lsm.wal`、`sst/`、`checkpoint.meta`）が運転中の作業の形 | [single-file-convergence L18–L23](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/single-file-convergence.md#L18-L23) |
| コンテナの形式（FileHeader 64B、SSTable セクションは圧縮せずに `<id>.sst` のバイト列、Metadata は `LsmManifest`、SectionIndex、FileFooter 64B） | [L31–L37](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/single-file-convergence.md#L31-L37)、D1、D3 |
| 起動の 1 行ルール | [L52–L56](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/single-file-convergence.md#L52-L56) |
| D4（4 層の検査。セクションがあるのに manifest が読めなければ空の DB として開かずにエラー） | [L63](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/single-file-convergence.md#L63) |
| D6（close と converge はエラーを返す正規の経路、Drop は握り潰す）、D7（クラッシュ時はサイドカーが正）、D8（サイドカーの削除は Drop だけで、決まった順） | [L65–L67](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/single-file-convergence.md#L65-L67) |
| ロック（コンテナの隣、サイドカーの外、ハンドルの生存中に保持、ファイルは消さない） | [single-process-lock L75–L91、L134–L137](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/single-process-lock.md#L75-L91) |
| 旧版の締め出しは版で行い、バイトを変えない。各停止点が「読める旧状態」か「新しい reader が要るという明示」のどちらかになるように作る | [wal-overflow-format L155–L159](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/wal-overflow-format.md#L155-L159) |

#### 3.6.2 変えるもの（D13 の (A) と (C)）と、変える理由

| # | v0.8.8 の形と #920 の要件の食い違い | 埋め方 | 手本 |
|---|---|---|---|
| 1 | open がコンテナ全体をサイドカーへ展開し、全セクションの CRC を読む（O(N)） | コンテナの SSTable セクションをその場で読む（D13 (A)）。D3 のとおり形式は変えない。表のブロックの CRC は読むときに確かめる | 出荷済みの SSTable はブロックごとの CRC を持つ（[sstable.rs L1284–L1290](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/sstable.rs#L1284-L1290)）。RocksDB は読むたびにブロックの checksum を確かめる（[options.h L2563–L2565](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/include/rocksdb/options.h#L2563-L2565)） |
| 2 | close と flush のたびにコンテナ全体を書き直す（O(N)、ディスク 2 倍） | close は変わった分だけを末尾に追記し、新しい footer を書く（D13 (C)、§3.6.3）。flush は収束しない | §3.6.3 |
| 3 | 生きている表の集合を `sst/` のディレクトリ一覧で決め、読めない表は警告して飛ばす（[mod.rs L2199–L2223](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/mod.rs#L2199-L2223)）。`compact()` は何もしない（[L1204–L1206](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/mod.rs#L1204-L1206)） | 生きている表の集合をサイドカーの manifest に記録し、Flush と Compaction はその置き換えで確定する（§3.5）。記録にある表が読めなければ open は失敗する | RocksDB の MANIFEST（[version_set.cc L6619–L6627](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/version_set.cc#L6619-L6627) が現在の集合を新しい MANIFEST に書き出し、[L6668–L6701](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/version_set.cc#L6668-L6701) が編集の記録を追記して同期し CURRENT を切り替える）、alopex-db/alopex#183 の不変条件、D4 |
| 4 | 範囲走査が表ごとに開き直して全体の CRC を読む（[mod.rs L2090](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/mod.rs#L2090)） | 点検索で出荷済みのキー範囲の枝刈りとリーダーのキャッシュ（D14）を、範囲走査にも使う（§5.6） | D14 |
| 5 | 用途別の配置（列、全文、ベクトル）の置き場 | 運転中はサイドカーかメモリに、正本から作り直せる派生物として置く。`X.alopex` に新しい種類のセクションとして置くなら形式の変更なので、版で旧版を締め出す（§12） | SQLite の wal-index は作り直せる一時のもの（[wal.c L139–L142](https://github.com/sqlite/sqlite/blob/b0bd9841a570a7548fe027cecb06ade67664dafd/src/wal.c#L139-L142)）、[wal-overflow-format L179–L190](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/wal-overflow-format.md#L179-L190)、docs の roadmap「保存形式を変える機能には旧データの読み込み、再起動、失敗時の復旧を要求する」 |

旧データ（v0.8.8〜v0.8.17 のコンテナとサイドカー）は食い違いではない。出荷済みの互換の表（[single-file-convergence §4](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/single-file-convergence.md)）のとおり、そのまま開ける。r15 以降は、旧形式のコンテナがそのまま新しい版のコンテナでもある（§5.7）。

#### 3.6.3 変わった分を `X.alopex` のどこに書くか

前例があるのは次の 2 つの方式である。r15 では、どちらもモデルで同じ不変条件を検査した。r16 は (a) だけを採るので、(b) はモデルから外した（§0.3）。表は r15 で比べた時点のものである。

| | (a) 末尾に追記して新しい footer を書く | (b) 空きブロックに書き、2 つのヘッダーを交互に書く |
|---|---|---|
| 手本 | CouchDB 3.3.3：追記し、同期し、ヘッダーを末尾に書き、同期する（[couch_bt_engine.erl L560–L580](https://github.com/apache/couchdb/blob/40afbcfc7273f8dc47f8ef6d3394f377b9d0b629/src/couch/src/couch_bt_engine.erl#L560-L580)、[couch_file.erl L400–L405](https://github.com/apache/couchdb/blob/40afbcfc7273f8dc47f8ef6d3394f377b9d0b629/src/couch/src/couch_file.erl#L400-L405)）。OpenBSD ldapd の btree.c：`O_APPEND` で開き（[L1088–L1090](https://github.com/openbsd/src/blob/1a16f8d7885b44952ceb5cb4e84b28edb55fa203/usr.sbin/ldapd/btree.c#L1088-L1090)）、同期、メタページを末尾に書き、同期する（[L822–L824](https://github.com/openbsd/src/blob/1a16f8d7885b44952ceb5cb4e84b28edb55fa203/usr.sbin/ldapd/btree.c#L822-L824)）。どちらも空き領域は写して rename する compaction で回収する（[couch_bt_engine.erl L1197–L1208](https://github.com/apache/couchdb/blob/40afbcfc7273f8dc47f8ef6d3394f377b9d0b629/src/couch/src/couch_bt_engine.erl#L1197-L1208)、[btree.c L3058–L3108](https://github.com/openbsd/src/blob/1a16f8d7885b44952ceb5cb4e84b28edb55fa203/usr.sbin/ldapd/btree.c#L3058-L3108)） | DuckDB：変わったブロックを空きに書き、同期し、新しい方でないヘッダーの枠に書き、同期する（[single_file_block_manager.cpp L1458–L1487](https://github.com/duckdb/duckdb/blob/91843abe6b86244aefe63c4820602215a456c309/src/storage/single_file_block_manager.cpp#L1458-L1487)）。開くときは iteration の大きい方を使う（[L730–L731](https://github.com/duckdb/duckdb/blob/91843abe6b86244aefe63c4820602215a456c309/src/storage/single_file_block_manager.cpp#L730-L731)）。解放したブロックは次のヘッダーの同期の後で再利用する（[L1011–L1048](https://github.com/duckdb/duckdb/blob/91843abe6b86244aefe63c4820602215a456c309/src/storage/single_file_block_manager.cpp#L1011-L1048)）。LMDB の 2 つのメタページ（[mdb.c at `ce201088`](https://github.com/LMDB/lmdb/blob/ce201088de95d26fc0da36ba805bf2ddc2ba74ff/libraries/liblmdb/mdb.c)） |
| コンテナの形式 | 変えない。出荷済みの reader は末尾の footer と `section_index_offset` でセクションを探し、セクションが連続しているかやファイルの長さを検査しない（[reader.rs L138–L196](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/storage/format/reader.rs#L138-L196)） | 変える（空きの一覧、2 つのヘッダーの枠）。形式の版を上げる |
| 旧版（v0.8.8〜v0.8.17） | close が終わった後の `X.alopex` を読める（モデルの `OldReadsAtRest`） | close が終わった後も版で拒まれる。旧形式のファイルは 1 回の変換が要る（モデルにない） |
| 要る規則 | R-FENCE、R-A-SYNC1、R-A-OPEN、R-PRUNE（4 つ。r18 では R-A-SYNC1 を外して 3 つ） | R-FENCE、R-B-SYNC1、R-B-HDR、R-B-REUSE、R-PRUNE（5 つ） |
| 空き領域 | 死んだバイトが残り、全体の書き直し（R-A-REWRITE）で回収する。回収の間はディスクを 2 倍使う（v0.8.8 と同じ） | その場で再利用する |

**(a) を採る。** 形式を変えずに済み、旧版が読め、規則が少ない。(b) の利点はその場での再利用で、これは死んだバイトがどれだけ溜まるかによる。その計測は実装の段階で行う（§13.4）。

**開くときに footer をどう選ぶか（R-A-OPEN）。** CouchDB と btree.c は、開くときに末尾から後ろへ有効なヘッダーを探す（[couch_file.erl L682–L712](https://github.com/apache/couchdb/blob/40afbcfc7273f8dc47f8ef6d3394f377b9d0b629/src/couch/src/couch_file.erl#L682-L712)、[btree.c L1001–L1077](https://github.com/openbsd/src/blob/1a16f8d7885b44952ceb5cb4e84b28edb55fa203/usr.sbin/ldapd/btree.c#L1001-L1077)）。この走査は AlopexDB には写せない。CouchDB は 4 KiB のブロックごとの先頭の 1 バイトでヘッダーとデータを見分けるが（[couch_file.erl L814–L821](https://github.com/apache/couchdb/blob/40afbcfc7273f8dc47f8ef6d3394f377b9d0b629/src/couch/src/couch_file.erl#L814-L821)）、AlopexDB のセクションは SSTable の生のバイト列なので、表のバイトが footer に見えることを防げない。目印を足すのは形式の変更である。また、旧形式の footer は揃った位置にないので、揃った位置だけを見る走査では見つからない。

そこで、SQLite の WAL と同じく、回復に使う位置を別の記録が持つ形を写す（r15 から）。SQLite の commit の frame は、その時点の DB の大きさを持ち（[wal.c L1004–L1012](https://github.com/sqlite/sqlite/blob/b0bd9841a570a7548fe027cecb06ade67664dafd/src/wal.c#L1004-L1012)）、回復はその大きさを使う（[L1553–L1556](https://github.com/sqlite/sqlite/blob/b0bd9841a570a7548fe027cecb06ade67664dafd/src/wal.c#L1553-L1556)）。サイドカーを作るときに、そのときの `X.alopex` の長さ L をサイドカーの manifest に記録する。r18 では、`lsm.wal` がある open は、サイドカーが記録した位置の footer だけを使う。L のほかに、R-A-REWRITE が rename の前に manifest に書く書き直し先（長さと footer の 64 バイト）を記録し、`X.alopex` がちょうどその書き直し先なら、その footer を使う。どちらも使えなければ失敗する（D4）。末尾のバイトは、footer に見えても使わない。SQLite も、salt が WAL のヘッダーと合わない frame を使わない（[wal.c L1032–L1047](https://github.com/sqlite/sqlite/blob/b0bd9841a570a7548fe027cecb06ade67664dafd/src/wal.c#L1032-L1047)）。r17 までは末尾の footer が使えればそれを使っていたが、表のバイトが footer に見えることを防げないのは上の走査と同じで、モデルで反例になった（§0.5）。書き直し先を使ったときは、SQLite が checkpoint で WAL から写す前に WAL を同期するのと同じく（[wal.c L2364–L2365](https://github.com/sqlite/sqlite/blob/b0bd9841a570a7548fe027cecb06ade67664dafd/src/wal.c#L2364-L2365)）、`X.alopex` とその名前を耐久にしてから L を書き直す。close が何を `X.alopex` にある表とするかも、この選んだ footer だけで決める（R-A-APPEND）。

### 3.7 §3.1、§3.2、§6〜§10 の言葉と r15 以降の L1 の対応

§3.1、§3.2 は r13 から変えていない。§6〜§10 は、L1 を指す言葉だけを r15 の言葉に直した。r13 までの L1 の言葉は、r15 以降では次のものを指す。

| 本文の言葉 | r15 以降の L1 での実体 |
|---|---|
| ジャーナル、commit 記録の追記と同期（F1、F2） | サイドカーの `lsm.wal` と、出荷済みの WAL の追記と同期 |
| L1 のチェックポイント（§5.2 F6） | サイドカーの manifest と `checkpoint.meta` の置き換え（§3.5）。close の後は `X.alopex` の末尾の footer |
| `X.alopex` の空きのブロック（取り込みの出力） | サイドカーの `sst/` の表のファイル |
| ジャーナルのブロックの再利用 | `lsm.wal` の回収（出荷済みの checkpoint による WAL の切り詰め）と、R-PRUNE によるサイドカーの削除 |
| §5.8 の `FileError::Partial` と `FileError::Durability` | §5.8 の失敗の分類（同じ名前） |
| 再オープンの回復（F8） | 出荷済みの WAL の再生と、R-A-OPEN による `X.alopex` の読み取り |
| close（O8） | §5.2 の close の手順（R-A-APPEND〜R-PRUNE） |

## 4. レイヤーと責務

```text
L7 公開面            SQL / Rust API / alopex-py / HTTP / CLI
L6 ジョブ            行配置の移行ジョブ / 保守ワーカー（どちらも背景で実行し、状態を永続化）
L5 派生インデックス   二次インデックス / FTS / HNSW とその共有キャッシュ
L4 行コーデック       (表, スキーマ世代, 主キー) ↔ 行ハンドル ↔ 物理キー / アクセス計画
L3 スキーマ世代       表ごとの世代 / 物理 ID の割り当て / SchemaSnapshot / 依存の登録
L2 MVCC              commit パイプライン（唯一の論理確定点）/ ReadView / 保持の契約 / 外部時刻
L1 ファイルと版      サイドカーと収束（出荷済み）/ サイドカーの manifest（物理変更の確定点）/ X.alopex の読み方（R-A-OPEN）/ close の追記 / 取り込んだ表 / 開く手順とロック（出荷済み）
```

| レイヤー | 所有する責務 | そのレイヤーだけが保証する不変条件 | 上位へ渡すもの | 主なモジュール（現行） |
|---|---|---|---|---|
| L1 | サイドカー（`lsm.wal`、`sst/`、`checkpoint.meta`、manifest）の読み書きと削除、`X.alopex` のその場での読み取りと close の追記、取り込んだ表、ロック（出荷済み） | 生きている表の集合は、同期済みのサイドカーの manifest（運転中）か、`X.alopex` の選んだ footer（停止中）だけが決める。物理変更は論理内容を変えない。集合にある表が読めなければ open は失敗する。close と Drop が終わった後に残る名前は `X.alopex` と `X.alopex.lock` だけ | 不変の `Version`、`SuperVersion` | `alopex-core/src/lsm/`、`compaction/`、`storage/` |
| L2 | `commit_ts` と `commit_lsn` の採番、可視性の公開、競合検出、保持の下限、論理差分ログ、要求記録 | 論理変更は commit 記録の同期で確定し、適用の後に `visible_ts` を進めて一度に見える。保持者の表明が外れていない版と差分は回収されない | `ReadView`、`gc_safe_point`、論理差分ログ | `alopex-core/src/lsm/snapshot.rs`、`txn/`、`kv/` |
| L3 | 表・インデックス・行配置の定義と、表ごとの世代、物理 ID | 定義は読み取り点で解決する。古い世代で書いた変更は commit できない | `SchemaSnapshot` | `alopex-sql/src/catalog/`、`alopex-embedded/src/catalog*.rs` |
| L4 | 行ハンドルと物理キー・外部 ID の対応、主キー条件のアクセス計画 | 同じ行は、同じ世代ならどの公開面から書いても同じ物理キーになる | `RowCodec`、`KeyAccessPlan` | `CanonicalRowKey`、`alopex-sql/src/storage/key.rs` |
| L5 | 派生インデックスと共有キャッシュ | 共有キャッシュには確定済みの内容だけを置き、利用者の読み取り点に合わないものは返さない | 行ハンドルでの検索結果 | `alopex-sql` の索引、`alopex-embedded/src/hnsw_cache.rs`、FTS |
| L6 | 長い変換と保守の状態、再開点、実行時期 | 移行は世代の commit で段階ごとに確定する。保守の要求は失敗・再起動後も再発見できる | ジョブ状態 | `migrate_row_keys` と同期 `compact_all` を置き換え |
| L7 | 利用者に見せる結果の形 | ID 変換は L4 だけを通す。計測は公開 API だけを使う | API の結果 | `alopex-embedded`、`alopex-server`、alopex-py、alopex-cli |

## 5. L1 ファイルと版

この章の出典は、断りがなければ alopex の `f172b390912e8cbd91ea224da5eb1bbddbf0c51a`（以下 `f172b390`）である。

### 5.1 配置

**`X.alopex`。** 形式は出荷済みのコンテナのまま変えない（[single-file-convergence L31–L37](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/single-file-convergence.md#L31-L37)）。r15 以降の close は、このコンテナの末尾に、変わった表のセクションと、新しい Metadata・SectionIndex・FileFooter を足す（§5.2）。そのため close を重ねた `X.alopex` は次の並びになる。

```text
[FileHeader 64B][SSTable セクション…][Metadata][SectionIndex][FileFooter]   ← v0.8.8〜v0.8.17 が書いた部分、または R-A-REWRITE が書いた部分
[SSTable セクション…][Metadata][SectionIndex][FileFooter]                    ← 1 回目の close が足した部分
[SSTable セクション…][Metadata][SectionIndex][FileFooter]                    ← 2 回目の close が足した部分（末尾）
```

- 読み手が使うのは、選んだ 1 つの footer だけである（§5.2 R-A-OPEN）。その footer の SectionIndex と Metadata（`LsmManifest`。[container.rs L142–L157](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/container.rs#L142-L157)）が、生きている表とそのレベル・キー範囲を列挙する。前の close のセクションのうち、まだ生きているものは、新しい SectionIndex が元の位置のまま指す。SectionIndex の各項目はファイルの中の絶対位置を持つ（[section.rs L52–L66](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/storage/format/section.rs#L52-L66)）。
- どの footer からも指されないバイト（入れ替わった表のセクション、前の Metadata・SectionIndex・footer、途中で止まった追記）は死んだバイトで、R-A-REWRITE だけが回収する。
- 出荷済みの reader は、末尾の footer と `section_index_offset` からセクションを探し、セクションが並んでいるかやファイルの長さを検査しない（[reader.rs L138–L196](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/storage/format/reader.rs#L138-L196)）。このため、close が終わった後の `X.alopex` は v0.8.8〜v0.8.17 でも読める。そのために、close が書く Metadata の `wal_format_version` は出荷済みの値のままにし（R-VER）、取り込んだ表は行を実際の時刻で書き直してから `X.alopex` に入れる（R-MAT）。旧版がこのファイルを拒まず、正しい値を返すことは、モデルの `OldReadsAtRest` と `OldNeverWrong` で確かめた（§5.9）。この性質は、実装の段階で v0.8.17 の公開版のバイナリで確かめる（§13.1）。

**サイドカー `X.alopex.d/`。** 出荷済みのサイドカーに、manifest を 1 つ足す。

| 名前 | 中身 | 書き方 | 出典 |
|---|---|---|---|
| `lsm.wal` | commit 記録。1 件ごとの枠（LSN、長さ、本体、全体の CRC32）は出荷済みの WAL のまま変えず、版を 4 にし（R-VER）、commit 記録の種類 4 を足す（§6.1） | 出荷済みの追記と同期。作るときは、manifest と `checkpoint.meta` を書いた後に、一時ファイル、同期、rename、ディレクトリの同期で現れる（R-FENCE）。版 2 の `lsm.wal` は R-MIG で置き換える | 枠は [wal.rs L412–L458](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/wal.rs#L412-L458)。v0.8.17 は、版 2 の reader が自分より新しい版を拒み（[wal.rs L278–L283](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/wal.rs#L278-L283)）、overflow の reader は版 3 だけを受け付ける（[v0.8.17 overflow.rs L269–L281](https://github.com/alopex-db/alopex/blob/62e890258a775a33f1e7d1fb823a6ac621938a88/crates/alopex-core/src/lsm/wal/overflow.rs#L269-L281)）。未知の種類は拒む（[wal.rs L102–L120](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/wal.rs#L102-L120)） |
| `sst/<id>.sst` | Flush と Compaction と取り込みが書いた表 | 出荷済みの書き手 | 出荷済み |
| `checkpoint.meta` | WAL の checkpoint の位置 | 出荷済みの `save_checkpoint_meta`（一時ファイル、同期、置き換え、ディレクトリの同期） | [checkpoint.rs L85–L102](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/checkpoint.rs#L85-L102) |
| manifest（新規） | 生きている表の集合（表の番号、レベル、キー範囲。取り込んだ表は `ingest_ts`）、`flushed_lsn`（その集合に入った記録の最後の LSN。R-SEQ）、`X.alopex` の長さ L（サイドカーを作ったときの値、または R-A-OPEN、R-CONV が書き直した値）、R-A-REWRITE の書き直し先（書く長さと footer の 64 バイト。なければ 0）。表が `X.alopex` と `sst/` のどちらにあるかは持たない。それは基準の footer が決める（R-A-APPEND）。次の時刻も持たない。それは R-SEQ が `lsm.wal` と `flushed_lsn` から決める | `save_checkpoint_meta` と同じ手順で置き換える。バイトの並びは、版、全体の長さ、本体、全体の CRC32 で、読むときに 3 つとも確かめる（R-REC） | 置き換え方は出荷済みの `save_checkpoint_meta`（[checkpoint.rs L85–L102](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/checkpoint.rs#L85-L102)）、版と CRC の検査は `checkpoint.meta`（[checkpoint.rs L41–L80](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/checkpoint.rs#L41-L80)）、長さの欄は WAL の 1 件の枠（[wal.rs L412–L458](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/wal.rs#L412-L458)）、集合を記録で決めることは RocksDB の MANIFEST（[version_set.cc L6619–L6627](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/version_set.cc#L6619-L6627) が現在の集合を新しい MANIFEST に書き出し、[L6668–L6701](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/version_set.cc#L6668-L6701) が編集の記録を追記して同期し CURRENT を切り替える）、L を持つことは SQLite の WAL（§3.6.3） |

manifest を足すのは、§3.6.2 の 3 番目の食い違い（集合を `sst/` のディレクトリ一覧で決め、読めない表を飛ばす）を埋めるためである。manifest に載った表が読めなければ open は失敗する（D4 と同じ考え方）。`sst/` にあって manifest に載らない表は、書き途中か入れ替わった後の表で、集合に入れない（R-MAN）。集合は manifest だけが決め、表の置き場は基準の footer だけが決める。r15 は置き場も manifest に持たせ、R-A-REWRITE の後に食い違った（§0.3）。r17 までは manifest を `LsmManifest` と同じ bincode で書き、`next_timestamp` を持たせていた。r18 は、版と CRC を出荷済みの `checkpoint.meta` から、長さの欄を出荷済みの WAL の 1 件の枠から写した並びにし（R-REC）、時刻は記録から決める（R-SEQ、§0.5）。

読み手は、不変の版（メモリの `Version`）を参照カウント付きで持つ（alopex の既存の実装のまま）。メモリの版は、同期済みの manifest に、その後の Flush、Compaction、取り込みを加えたものである。

### 5.2 規則

L1 の手順は、出荷済みの手順と、次の 19 の規則で決まる。TLA+ のモデル FM-STORAGE-003 は、そのうち 17 の規則を同じ名前で持つ。R-REC と R-SST は記録のバイトの規則なので、モデルにない（§5.9）。モデルにある規則のうち、R-A-FOOT と R-A-REWRITE は遷移そのものなので、残りの 15 の規則にだけ外すための定数がある。r18 で R-SEQ、R-ADMIT、R-CONV、R-UNC、R-REC、R-SST を足し、R-A-SYNC1 を外した（§0.5）。r17 で R-PUB と R-STAGE を足し、R-PRUNE に 2 段目を足した（§0.4）。r15 で比べた方式 (b) の規則（R-B-SYNC1、R-B-HDR、R-B-REUSE）は r16 のモデルから外した（§3.6.3）。

| 規則 | 内容 | 手本 |
|---|---|---|
| R-FENCE | `lsm.wal` がない open（出荷済みの 1 行ルールで「有効な `X.alopex` を読む」場合）は、`X.alopex` をその場で開き（展開しない）、最初の commit を受け付ける前に、サイドカーを作る。**先に** manifest（`X.alopex` の footer が列挙する表、そのときの `X.alopex` の長さ L、`flushed_lsn`）と `checkpoint.meta` を、置き換えの手順で書く（位置は R-SEQ）。**その後に**版 4 の空の `lsm.wal` を一時ファイルに書いて同期し、rename し、`X.alopex.d/` を同期する。`lsm.wal` の名前が現れる rename が公開の点で、`lsm.wal` があって manifest がないサイドカーは作らない。commit を受け付けるのは両方の後である。前のサイドカーの残り（`sst/` の表、古い manifest）は集合に入れない | 版で旧版を締め出し、バイトを変えない（[wal-overflow-format L155–L159](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/wal-overflow-format.md#L155-L159)）。一時ファイル、同期、置き換え、ディレクトリの同期は出荷済みの `save_checkpoint_meta`（[checkpoint.rs L85–L102](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/checkpoint.rs#L85-L102)） |
| R-SEQ | 採番と所有の位置。(1) R-FENCE は、`checkpoint.meta` と manifest の `flushed_lsn` を、footer の `wal_sequence_number`（収束した LSN）にする。(2) Flush は、集合と、その集合に入った記録の最後の LSN（`flushed_lsn`）を、同じ 1 回の manifest の置き換えで書く。(3) open は、`checkpoint.meta` と `flushed_lsn` の大きい方より後の記録だけを再生し、次の LSN を、その位置と再生した最後の LSN の大きい方の次にする。単一ノードの commit の時刻は LSN と同じなので（§6.1）、時刻は open を重ねても戻らず、1 つの記録を表と再生の両方が持つこともない | 出荷済みの回復は、`checkpoint.meta` の位置より後だけを再生し、次の LSN を、再生した最後と checkpoint の位置の大きい方の次にする（[mod.rs L665–L712](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/mod.rs#L665-L712)）。出荷済みの rehydrate は `checkpoint.meta` を収束した LSN にし、WAL をその次から始める（D5、[container.rs L552–L574](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/container.rs#L552-L574)）。RocksDB は Flush の MANIFEST の記録に残す WAL の番号を持たせ（[db_impl_files.cc L975–L1000](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl_files.cc#L975-L1000)）、回復はその番号より前の WAL を再生せず（[db_impl_open.cc L1285–L1290](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl_open.cc#L1285-L1290)、[L1379–L1385](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl_open.cc#L1379-L1385)）、最後の番号を MANIFEST の値と再生した値の大きい方にする（[L1843–L1848](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl_open.cc#L1843-L1848)） |
| R-MIG | 版 2 の `lsm.wal`（v0.8.8〜v0.8.17 が強制終了で残したサイドカー）がある open は、サイドカーに manifest があっても読まない。集合は出荷済みのとおり `sst/` の一覧で決め（読めない表は飛ばさずに失敗する）、WAL を再生し、R-FLUSH の順で Flush し、manifest を書き、`lsm.wal` を版 4 の空の WAL に一時ファイル、同期、rename、ディレクトリの同期で置き換える。commit を受け付けるのはその後である。この DB の次の close は R-A-REWRITE を使う | 出荷済みの回復（`sst/` の一覧と WAL の再生）。WAL の版を上げる手順は #682 の WAL v2 → v3（[wal-overflow-format L171–L177](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/wal-overflow-format.md#L171-L177)）の WAL の部分 |
| R-MAN | 生きている表の集合は manifest である。Flush、Compaction、取り込んだ表を集合に入れることは、manifest を 1 回の置き換えで変える（RocksDB は編集の記録を追記するが、本書は全量を一時ファイル、同期、rename で置き換える。出荷済みの `checkpoint.meta` と同じ置き換え方で、Alopex の選択である）。manifest にない `sst/` の表は読まない。manifest に載った表が読めなければ open は失敗する | RocksDB の MANIFEST（[version_set.cc L6619–L6627](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/version_set.cc#L6619-L6627) が現在の集合を新しい MANIFEST に書き出し、[L6668–L6701](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/version_set.cc#L6668-L6701) が編集の記録を追記して同期し CURRENT を切り替える）。読めなければ失敗するのは D4（[single-file-convergence L63](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/single-file-convergence.md#L63)） |
| R-REC | manifest のバイトの並びは、先頭に版（u32）と全体の長さ（u64）、次に本体、最後にそれより前の全体の CRC32 を置き、整数は小さい桁から並べる。本体は `flushed_lsn`、L、書き直し先の長さと footer の 64 バイト、表の数と各表（番号、レベル、長さ付きの最小キーと最大キー、`ingest_ts`。取り込んだ表でなければ 0）の順である。読むときは、版が知っている値であること、全体の長さがファイルの長さとちょうど同じこと、CRC が合うことを、本体を使う前に確かめ、どれかが合わなければ open を失敗させる（D4）。`checkpoint.meta` は出荷済みの版 1 のまま変えない | 版と CRC の検査は出荷済みの `checkpoint.meta`：固定 24 バイト（版 u32、`checkpoint_lsn` u64、`created_at` u64、CRC32）で、長さの欄はなく、版を確かめてから CRC を確かめる（[checkpoint.rs L41–L80](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/checkpoint.rs#L41-L80)）。長さの欄は出荷済みの WAL の 1 件の枠：LSN、長さ（u32）、本体、それより前の全体の CRC32（[wal.rs L412–L458](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/wal.rs#L412-L458)）。manifest は可変長なので、長さを WAL の枠から写す |
| R-FLUSH | Flush は、表を `sst/` に書いて同期し `sst/` を同期する → manifest を置き換える（集合と `flushed_lsn` を同時に。R-SEQ）→ `checkpoint.meta` を置き換える → WAL を回収する、の順に行う | 出荷済みの checkpoint の順（[mod.rs L985–L1023](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/mod.rs#L985-L1023)：表の永続化とディレクトリの同期 [L1294](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/mod.rs#L1294)、`save_checkpoint_meta`、`advance_start`）に manifest の段を足したもの。RocksDB は Flush の manifest の記録に残す WAL の番号を持たせ（[db_impl_files.cc L975–L1000](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl_files.cc#L975-L1000)）、WAL を消すのはその番号に従う（[L343](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl_files.cc#L343)）。出荷済みの `converge()` も「Truncating before the container is durable would turn converge into a data-loss device.」（[mod.rs L1105–L1106](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/mod.rs#L1105-L1106)） |
| R-ADMIT | commit は、commit のロックを持ってから、WAL の追記と同期と反映を行う。close と `converge()` は、収束の始めから戻るまで、このロックを持つ。close が戻った後に来た commit は、Drop がもう一度収束して `X.alopex` に入れる（R-PRUNE） | 出荷済みの `converge()` は、スナップショットの書き手の門と commit のロックを持って収束する（[mod.rs L1043–L1047](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/mod.rs#L1043-L1047)）。出荷済みの close は `closed` を切り替えてから収束し、失敗したら戻す（[L1157–L1168](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/mod.rs#L1157-L1168)） |
| R-A-APPEND | close は、R-A-OPEN か R-FENCE が選んだ footer（基準の footer）が列挙する表を `X.alopex` にある表とし、生きている表のうちそれ以外（`sst/` にある表）だけを、今の末尾の後ろに出荷済みの形式のセクションとして足す。新しい SectionIndex は、基準の footer の項目のうちまだ生きているものと、足したセクションからなり、どの表も 1 回だけ現れる。表がどちらにあるかを manifest からは決めない。基準の footer がない（新しい DB、R-MIG の後）ときは R-A-REWRITE を使う | CouchDB、btree.c の追記（§3.6.3）。セクションの形は D1、D3 |
| R-A-FOOT | 足したセクションの後ろに、Metadata（`LsmManifest`、ちょうど 1 つ）、SectionIndex（生きているセクションだけ）、FileFooter（`file_size` = 新しい末尾、`wal_sequence_number` = 収束した LSN）を足す | 出荷済みの writer の後半。CouchDB、btree.c の末尾のヘッダー |
| R-A-OPEN | 版 4 の `lsm.wal` がある open は、サイドカーが記録した位置の footer だけを使う。manifest に書き直し先があり、`X.alopex` の長さがその長さとちょうど同じで、末尾の 64 バイトが記録した footer と同じなら、その footer を使う。そうでなければ、長さ L で終わる footer を使う。`X.alopex` がなく L が 0 のとき（R-FENCE の前に `X.alopex` のなかった DB で、最初の close の前）は footer を使わず、manifest の集合と WAL の再生だけで開く。それ以外で使える footer がなければ失敗する（D4）。末尾のバイトは、footer の形をしていても使わない。書き直し先を使ったときは、最初の commit の前に、`X.alopex` とその名前を耐久にしてから（R-PUB）、manifest の L をその長さに書き直し、書き直し先を消す | SQLite は、salt が WAL のヘッダーと合わない frame を使わない（[wal.c L1032–L1047](https://github.com/sqlite/sqlite/blob/b0bd9841a570a7548fe027cecb06ade67664dafd/src/wal.c#L1032-L1047)）。DB の大きさは commit の frame が記録した値で決める（[L1543–L1556](https://github.com/sqlite/sqlite/blob/b0bd9841a570a7548fe027cecb06ade67664dafd/src/wal.c#L1543-L1556)）。記録する前に同期するのは、SQLite の checkpoint が WAL から写す前に WAL を同期するのと同じ（[L2364–L2365](https://github.com/sqlite/sqlite/blob/b0bd9841a570a7548fe027cecb06ade67664dafd/src/wal.c#L2364-L2365)） |
| R-A-REWRITE | 死んだバイトの回収は、出荷済みの全体の収束（`X.alopex.tmp` に全部を書き、同期し、rename し、親ディレクトリを同期する）で行う。`X.alopex.tmp` を rename する前に、書き直し先（書く長さと footer の 64 バイト）を manifest に書いて耐久にする。close と `converge()` が R-A-APPEND〜R-A-FOOT の代わりに行う | 出荷済みの収束（D11）。CouchDB の compaction と btree.c の `btree_compact` も写して rename する。rename の前に記録するのは、R-A-OPEN が記録した位置しか使わないためで、SQLite の commit の frame が DB の大きさを持つのと同じ |
| R-CONV | `converge()` は close と同じ手順（Flush、R-A-APPEND〜R-A-FOOT か R-A-REWRITE、R-PRUNE の 1 回目の同期）で `X.alopex` を書き、応答済みのすべての commit が `X.alopex` に入って耐久になってから戻る。戻る前に manifest の L を新しい末尾にする（manifest の置き換えは、出荷済みの置き換えと同じく親ディレクトリの同期で終わる。R-PUB）。サイドカーは消さずに運転を続ける。`X.alopex` に入った表の `sst/` の写しは、その manifest の名前が耐久になってから消す（R-PUB）。前の収束から何も変わっていなければ何も書かない | 出荷済みの `converge()` の約束「収束後の `.alopex` は単体でコピーしても完全に復元できる」（[mod.rs L1034–L1047](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/mod.rs#L1034-L1047)）。変更がなければ書かない（[L1062–L1065](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/mod.rs#L1062-L1065)）。commit が変更の印を付ける（[L1850–L1854](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/mod.rs#L1850-L1854)） |
| R-PRUNE | footer の後に `X.alopex` を 1 回同期する（R-A-REWRITE では rename の後に親ディレクトリを同期する）。close はここで成功を返す（§3.3.1）。その後、Drop は、`X.alopex` がまだ最新か（close の後に commit がないか）を見て、最新でなければ出荷済みのとおりもう一度収束する。最新のときだけ `lsm.wal` を消して `X.alopex.d/` を同期する（確定点）。残り（`checkpoint.meta`、`sst/`、`X.alopex.d/`）は、確定点の同期が成功した後でだけ出荷済みの順で消し、最後に親ディレクトリを同期する。途中で失敗したら、Drop は記録して止め、残ったサイドカーを正本のままにする | 出荷済みの Drop は収束してから、`X.alopex` が最新のときだけサイドカーを消す（[mod.rs L2142–L2175](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/mod.rs#L2142-L2175)）。D8（[L67](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/single-file-convergence.md#L67)）と [`prune_sidecar`](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/container.rs#L590-L616)（`lsm.wal` を消して親ディレクトリを同期し、その後に残りを消して、最後に親ディレクトリを同期する）。CouchDB、btree.c の 2 回目の同期 |
| R-PUB | 名前で公開したもの（manifest、`checkpoint.meta`、`lsm.wal`、R-A-REWRITE の `X.alopex`）は、親ディレクトリを同期するまで耐久でない（§3.5 の 3 つの状態）。(1) open は、見た manifest、`checkpoint.meta`、`lsm.wal`、`X.alopex` の名前を、それぞれの親ディレクトリを同期して耐久にしてから commit を受け付ける。(2) 置き換えで外したもの（Compaction の入力の表、R-CONV の後の `sst/` の写し）は、外した manifest の名前が耐久になってから消す。(3) 名前の同期が失敗したら、書き手を止め（§5.8）、外したものも新しいものも消さない | RocksDB の open は、回復した状態を新しい MANIFEST に書いて CURRENT を置き換えてから書き込みを受け付ける（[db_impl_open.cc L2855](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl_open.cc#L2855)）。回復で作った表を公開する前に、そのディレクトリを同期する（[L2296–L2310](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl_open.cc#L2296-L2310)）。MANIFEST か CURRENT の書き込みが失敗したら、前の MANIFEST と失敗した編集の表を隔離して消さない（[version_set.cc L6696–L6709](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/version_set.cc#L6696-L6709)、[L6750–L6760](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/version_set.cc#L6750-L6760)）。出荷済みの `save_checkpoint_meta` は rename の後に親ディレクトリを同期してから戻る（[checkpoint.rs L85–L102](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/checkpoint.rs#L85-L102)） |
| R-UNC | 取り込みの commit 記録の同期が失敗したら（結果が分からない）、writer を止め、その取り込みの表を `sst/` から消さない。次の open は、その記録を再生したときだけ取り込みを確定とし、再生しなかった表は集合に入れない（Drop の後始末か次の Flush の後で消える）。確定とするのは、open が `lsm.wal` の名前を耐久にした後である | 出荷済みの overflow は、結果が分からない参照の I/O の後、spool を残して writer を止める（[wal-overflow-format L57–L63](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/wal-overflow-format.md#L57-L63)）。RocksDB の open は、回復した記録を Flush し（[db_impl_open.cc L1935–L1943](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl_open.cc#L1935-L1943)）、新しい WAL を同期し（[L2838](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl_open.cc#L2838)）、MANIFEST に書いてから（[L2855](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl_open.cc#L2855)）書き込みを受け付ける |
| R-STAGE | open は、ロックを持った後、commit を受け付ける前に、`X.alopex.tmp` があれば調べる。通常のファイルで、`X.alopex` と同じファイル（ハードリンクを含む）でなければ、消して親ディレクトリを同期する。それ以外（ディレクトリ、シンボリックリンク、`X.alopex` の別名）は消さずに open を失敗させる。`X.alopex.tmp` の中身を正本にすることはない | `X.alopex.tmp` は出荷済みのコンテナの writer が自分のステージングに使う名前で（D11、[L70](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/single-file-convergence.md#L70)）、writer は開くときに切り詰める（[writer.rs L40–L44](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/storage/format/writer.rs#L40-L44)）。出荷済みのステージングの照合も、ロックを持った open が自分のステージングを消し、別名や通常でないファイルは消さずに拒み、ステージングを昇格しない（[wal-overflow-format L454–L477](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/wal-overflow-format.md#L454-L477)）。RocksDB も、自分の一時ファイル（`*.dbtmp`）を、書いている途中のもの以外は消す（[db_impl_files.cc L792–L804](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl_files.cc#L792-L804)、[filename.cc L30](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/file/filename.cc#L30)）。名前の分からないファイルは消さない（[L726–L732](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl_files.cc#L726-L732)） |
| R-VER | close（R-A-FOOT、R-A-REWRITE）が書く Metadata の `wal_format_version` は 2（`WAL_FORMAT_VERSION`）にする。サイドカーの `lsm.wal` の版は 4 にする。v0.8.17 は、版 2 の reader が 2 より新しい版を拒み、overflow の reader は版 3 だけを受け付けるので、版 4 はどちらにも拒まれる。版 3 と記録の種類 3 は #682 の overflow が使っているので使わない。commit 記録は新しい種類 4 として足し、出荷済みの種類（Put 0、Delete 1、Batch 2）は変えない。overflow を有効にした DB は #682 の規則に従う | 出荷済みの収束が書く値（[container.rs L313–L321](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/container.rs#L313-L321)）。v0.8.17 の rehydrate はこの値が自分の上限より大きいと拒む（[L425–L470](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/container.rs#L425-L470)）。WAL の版の締め出しは [wal.rs L278–L283](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/wal.rs#L278-L283) と [v0.8.17 overflow.rs L269–L281](https://github.com/alopex-db/alopex/blob/62e890258a775a33f1e7d1fb823a6ac621938a88/crates/alopex-core/src/lsm/wal/overflow.rs#L269-L281)、未知の種類の拒否は [wal.rs L102–L120](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/wal.rs#L102-L120)、版 3 と種類 3 は [wal-overflow-format L50–L55](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/wal-overflow-format.md#L50-L55) |
| R-MAT | close が `X.alopex` に書く取り込みの表（§5.3）は、`sst/` のバイトを写さず、行を実際の時刻（`ingest_ts`）で書き直したセクションにする。旧版の reader は `ingest_ts` を知らない | RocksDB は、取り込んだファイルの行を読むときに global seqno で時刻を置き換える（[block.h L742–L758](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/table/block_based/block.h#L742-L758)）。その行を書き直した出力には実際の値が入る |
| R-SST | open は表を全体の CRC で読まない（§5.6）。その代わり、プロセスごと表ごとに 1 回、その表を初めて検索に使う前に（索引と Bloom で候補から外す判定にも使う前に）、表のバイトを、選んだ footer の SectionIndex の `checksum`（`X.alopex` のセクション）か、表の footer の全体の CRC（`sst/` の表）と照らす。期待値は、そのとき読んだバイトから作らない。合わなければ、その表を使う読みをエラーにし、空として返さない。索引と Bloom のブロックごとの CRC は足さない（形式の変更になる） | 出荷済みのコンテナの reader はセクションを読むときに SectionIndex の `checksum` を確かめる（[reader.rs L224–L230](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/storage/format/reader.rs#L224-L230)、[section.rs L68](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/storage/format/section.rs#L68)）。出荷済みの表の open は全体の CRC を footer の値と照らす（[sstable.rs L886–L900](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/sstable.rs#L886-L900)）。Bloom と範囲で外す判定は、ブロックの CRC を読む前に返る（[L1212–L1228](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/sstable.rs#L1212-L1228)、ブロックの CRC は [L1278–L1295](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/sstable.rs#L1278-L1295)） |

**運転中の手順。**

- **open（`lsm.wal` なし）。** ロック（出荷済み）→ R-STAGE → 末尾の footer を D4 の 4 層で検査 → セクションを展開せずにその場で開く（§5.6）→ R-PUB（`X.alopex` の名前を同期する）→ R-FENCE（manifest と `checkpoint.meta` を収束した LSN で、その後に `lsm.wal`。R-SEQ）→ commit を受け付ける。読むのは footer、SectionIndex、Metadata と、§5.6 の表ごとの索引だけで、データ量に比例しない。
- **open（版 4 の `lsm.wal`）。** ロック → R-STAGE → R-A-OPEN で記録した位置の footer を選ぶ → manifest を R-REC で確かめ、その集合（R-MAN）の表を開く。基準の footer が列挙する表は `X.alopex` のセクション、それ以外は `sst/` の表（R-A-APPEND）→ `checkpoint.meta` と `flushed_lsn` の大きい方より後の WAL を再生する（R-SEQ。`FileIngest` は §5.3）→ R-PUB（見た名前を同期する）→ 結果の分からなかった取り込みを決める（R-UNC）→ 書き直し先を使ったなら L を書き直す（R-A-OPEN）→ commit を受け付ける。
- **open（版 2 の `lsm.wal`）。** ロック → R-STAGE → R-MIG。
- **commit。** commit のロックを持って（R-ADMIT）、出荷済みの WAL の追記と同期をする（§6.1）。
- **Flush。** R-FLUSH。manifest を `checkpoint.meta` より先にし、同じ置き換えで `flushed_lsn` を書くので、間で止まっても、次の open は集合に入った記録を再生しない（R-SEQ）。r17 は同じ記録を表と再生の両方から読んでも結果は同じとしていたが、取り込んだ表は 2 か所に持たれることになり、モデルで反例になった（§0.5）。WAL の回収を最後にするのは、回収した記録が表と manifest の両方にあると決まってからにするためである。**Flush は `X.alopex` を書かない**（出荷済みの flush は収束していた。[single-file-convergence L41–L48](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/single-file-convergence.md#L41-L48)）。
- **Compaction。** 入力は `X.alopex` のセクションでも `sst/` の表でもよい。出力を `sst/` に書いて同期し、manifest を 1 回で置き換えて、入力を集合から外す（R-MAN）。入力の `sst/` の表を消すのは、その manifest の名前が耐久になった後である（R-PUB）。`X.alopex` のセクションは書き換えない。
- **close。** commit のロックを持つ（R-ADMIT）→ 進行中の Flush・Compaction を待つ → 前の収束から何も変わっていなければ何も書かずに成功を返す（R-CONV と同じ）→ MemTable を Flush する → 基準の footer があれば R-A-APPEND（取り込みの表は R-MAT）→ Metadata（R-VER）と SectionIndex → footer（R-A-FOOT）→ R-PRUNE の 1 回目の同期 → close が成功を返す。基準の footer がなければ、R-A-APPEND から R-A-FOOT の代わりに R-A-REWRITE を行い、rename の後の親ディレクトリの同期の後で成功を返す。Drop が R-PRUNE の残りを行う（最新でなければもう一度収束し、最新なら `lsm.wal` の削除とディレクトリの同期、その後の残りの削除）。close が失敗したら、Drop はサイドカーを消さない（D6、D7）。
- **エラーで止まった後の close。** writer が止まっている（結果が分からない書き込みの後。§6.1、R-UNC）ときは、close は再オープンと同じ回復（WAL の再生）で確定した状態を決めてから、上の close を行う。`X.alopex` に書ければ、残るのは `X.alopex` と `X.alopex.lock` だけである（§3.3.1）。
- **converge()。** R-CONV。出荷済みの約束（戻った時点の `X.alopex` は単体で完全）を変えない。r16 と r17 は、`converge()` を次の close で書き直す印を付けるだけにしていたが、これは出荷済みの約束を破り、モデルで反例になった（§0.5）。手順は close と同じで、R-PRUNE の 1 回目の同期（書き直しでは rename の後の親ディレクトリの同期）の後、manifest の L を新しい末尾にし、その置き換えが親ディレクトリの同期まで終わってから戻る。戻った後は、新しい末尾の footer を基準にして運転を続ける。いつ自動で R-A-REWRITE を選ぶか（死んだバイトの割合など）は、実装の段階で計測して決める（§13.4）。

**なぜこの 19 で足りるか。** 確定点は 2 つある。論理変更は `lsm.wal` の commit 記録の同期、`X.alopex` への物理変更は R-PRUNE の `lsm.wal` の削除とディレクトリの同期である。

- `lsm.wal` がある限り、出荷済みの 1 行ルールでサイドカーが正本で（D7）、`X.alopex` は、サイドカーが記録した位置の footer までしか使わない（R-A-OPEN）。どの表を読むかは manifest だけが決め（R-MAN、R-REC）、manifest と `checkpoint.meta` と WAL は、どこで止まっても記録がちょうど 1 か所に残る順で進む（R-FLUSH、R-SEQ）。次の時刻は記録から決まり、戻らない（R-SEQ）。
- 旧版との境は 4 つの規則で閉じる。R-FENCE は、新しい版のサイドカーを v0.8.17 が開けないようにし、その `lsm.wal` を manifest の後でしか公開しない。R-MIG は、v0.8.17 が書いたかもしれないサイドカーで、新しい版が書いた manifest を信用しない。R-VER と R-MAT は、close の後の `X.alopex` を v0.8.17 が正しく読めるようにする。
- close と `converge()` の追記は 5 つの規則で閉じる。R-ADMIT は、収束の途中に commit が入らないようにする。R-A-APPEND は、基準の footer にある表を二度書かない。R-A-OPEN は、記録した位置しか使わないので、途中で止まった追記や footer の形をした表のバイトを使わない。このため、footer の前に何かを先に同期する規則（r17 の R-A-SYNC1）はいらない。R-PRUNE の 1 回目の同期は、`lsm.wal` を消す時点と L を進める時点で新しい footer が耐久であることを保証し、Drop は最新でない `X.alopex` を残してサイドカーを消さない。R-CONV は、`converge()` が戻った時点の `X.alopex` を単体で完全にする。
- 名前の公開は 3 つの規則で閉じる。R-PUB は、open が頼る名前と、外したものを消す前提の名前を、先に耐久にする。R-PRUNE の 2 段目は、`lsm.wal` の削除が戻ったときに、サイドカーの残りがそろっているようにする。R-STAGE は、中断した書き直しの一時ファイルを、次の open が消す。
- 結果の分からない取り込みは R-UNC で閉じる。表を残し、確定は再生と `lsm.wal` の耐久で決める。
- R-REC と R-SST は、記録と表のバイトが壊れていたら、それを使う前に気づいて失敗する（空として開かない）ための規則で、モデルにない（§5.9）。

**規則を 1 つ外すと何が起きるか。** 外すための定数がある 15 の規則の 24 の定数を 1 つずつ外した 24 の構成は、どれも反例になった（§13.6 の表。状態の数は r20 のモデルのもの）。たとえば、R-FENCE の順を逆にすると、`lsm.wal` を置いた直後の強制終了で manifest のないサイドカーが残り、開けない。R-SEQ で R-FENCE が位置を収束した LSN にしないと、サイドカーを作った直後の強制終了の後の open が、`X.alopex` にある版より小さい時刻を出す（`no_init_pos`、44 状態）。R-SEQ で Flush が `flushed_lsn` を書かないと、manifest を置き換えた直後の強制終了の後の open が、集合に入った記録を再生し、同じ記録を 2 か所が持つ（`no_applied`、294 状態）。R-MIG で manifest を読むと、置き換えの途中の強制終了の後に v0.8.17 がそのサイドカーに書き、新しい版が古い manifest で開いて、その書き込みが見えない。R-MAN がなく `sst/` の一覧で集合を決めると、Compaction が入力を 1 つずつ消す途中の強制終了で、消した値が戻る。R-ADMIT がないと、close の追記の途中に応答した commit が、close の成功の後の `X.alopex` にない（`no_commit_lock`、668 状態）。R-A-APPEND が表の置き場を manifest で決めると、R-A-REWRITE の後に開き直した close が、すでに `X.alopex` にある表をもう一度足し、footer に同じ表が 2 回載る。R-A-OPEN が末尾の footer を使うと、close がセクションを足した直後の強制終了で、表のバイトが footer に見え、open がそれを使って開けない（`adopt_end_footer`、2,395 状態）。R-A-OPEN が書き直し先を L に書き直さないと、次の追記の後の強制終了で、書き直し先は末尾と合わなくなり、古い L は書き直した `X.alopex` の途中を指すので、使える footer がない（`no_rerecord`、45,504 状態）。R-CONV が印を付けるだけだと、`converge()` が戻った後の `X.alopex` に応答済みの commit がない（`converge_mark_only`、27 状態）。書き直しの rename の直後に成功を返すと、名前がまだ耐久でない（`return_early`、103 状態）。R-PRUNE で Drop が最新かどうかを見ないと、close の後の commit が `lsm.wal` ごと消える（`drop_not_current`、164 状態）。R-PUB がなく、open が見た名前を同期せずに commit を受け付けると、その後の電源断で open が頼った名前が前に戻る。Compaction が manifest の名前の同期の前に入力を消すと、電源断で戻った前の manifest が、消した表を指す。R-UNC で結果の分からない取り込みの表を消すと、次の open が記録を再生して表がなく、開けない（`delete_uncertain`、75 状態）。open が `lsm.wal` を耐久にする前に取り込みを確定とすると、その後の電源断で記録が消え、応答済みとした取り込みが消える（`decide_before_sync`、340 状態）。R-PRUNE の 2 段目がないと、電源断で `lsm.wal` だけが戻り、manifest のないサイドカーになる。R-STAGE がないと、中断した書き直しの `X.alopex.tmp` が、close の後も `X.alopex` と並んで残る。

### 5.3 取り込み（論理変更に属する表）

一括投入（CSV / Parquet の整列済み SST）、列セグメント、大きなトランザクションの overflow は、論理変更の一部として L2 が確定する。原子単位は commit 記録で（§3.5）、表の同期はその前提、表を版に入れるのはその完了作業である。表は `sst/` のファイルに書く。

1. **予約。** L1 が `sst/` の新しい表の名前を取り、書き込み中のトランザクションの `pending_outputs` に登録する。
2. **内容の同期。** 各表を書いて同期し、`sst/` を同期する。同期の失敗は取り込みの失敗である。版にないので読み手からは見えない。表の中の行の時刻は仮の値（0）で、実際の時刻は確定時に決まり、版の記録の `ingest_ts` に持つ。表のバイト列は書き換えない。
3. **入口の検証と証拠。** L1 は全表について、同期が成功したこと、大きさと CRC、**削除マーカーと範囲削除を含まないこと**を確かめ、`IngestReady { tables: [(table_id, kind, key_range, size, crc)] }` を L2 に渡す。1 つでも欠ければ証拠を出さず、トランザクションは失敗する。
4. **確定。** L2 は commit パイプラインの中で `IngestReady` を確かめ、取り込むキー範囲の全体を**範囲の読み取り**として読み取り集合に入れて競合を検証する（§6.1）。`commit_ts` と `commit_lsn` を採番し、`FileIngest`（`IngestReady` の内容）を含む commit 記録を `lsm.wal` に書いて同期する。**ここで確定する。**
5. **版に入れる（完了作業）。** 同じパイプラインの中で、L1 の版の書き手が、表をメモリの版の「取り込み済みで Flush 前の表」に `ingest_ts = commit_ts` で加え、`pending_outputs` から外す。読み手は MemTable と同じ扱いでこれを読む。公開時刻を進めるのはこの後なので（§6.1）、それより前に始まった読み手からは見えない。
6. **集合に入れる。** 次の Flush が、MemTable と一緒に、これらの表を manifest の集合（L0）に入れ、`ingest_ts` を manifest に持ち、同じ置き換えで `flushed_lsn` を進める（R-SEQ）。`checkpoint.meta` が進むのはその後で（§5.2 の Flush の順）、取り込みの commit 記録はそれまで WAL に残る。
7. **`X.alopex` に書く。** close が取り込みの表を `X.alopex` に足すときは、`sst/` のバイトを写さず、行を `ingest_ts` で書き直したセクションにする（R-MAT）。close の後の `X.alopex` を読む v0.8.17 は `ingest_ts` を知らず、行の時刻 0 をそのまま使うからである。書き直しの分だけ、close の時間は取り込んだ表の大きさに比例して延びる。

- 止まった後の扱いは、回復が再生した記録だけで決まる。
  - **再生した記録に `FileIngest` がある。** 回復は表を、行を写さずに、記録の `commit_ts` で「Flush 前の表」に戻す。表が `sst/` になければ、または大きさや CRC が合わなければ、破損（`IngestMissing`）として open を失敗させる。
  - **記録が再生されない**（`checkpoint.meta` か `flushed_lsn` より前、または書く前に止まった）。前者なら表は manifest の集合にある。後者なら表は manifest にない書き途中の表で、集合に入らない。
  - **記録の同期が失敗した**（記録が `lsm.wal` に届いたかどうか分からない）。writer を止め、表を `sst/` から消さない（R-UNC）。次の open が記録を再生すれば、上の 1 つ目と同じく確定し、再生しなければ表は集合に入らない。確定とするのは、open が `lsm.wal` の名前を耐久にした後である。
- `sst/` の表を消してよいのは、メモリの版、読み手の版、`pending_outputs`、同期済みの manifest、再生されうる WAL の `FileIngest` のどれも参照しないときだけである（§3.4）。

取り込みの記録だけを先に manifest の集合に入れない理由は、r12 で確かめた commit の順である。commit 記録が同期されていても、それより前の lsn の commit 記録の再生がその手前で止まれば、前の commit がなく取り込みだけがある状態になる。

**費用。** 通常の commit は変わらない。`FileIngest` を含む commit だけは、手順 4 から手順 5 が終わるまで commit パイプラインを占める。手順 5 はメモリの版の変更だけで、Flush もファイルの書き込みも待たない。RocksDB の取り込みは、取り込む範囲と重なる MemTable を先に Flush する（[`db_impl.cc` L9159–L9210](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl.cc#L9159-L9210)）。本書は取り込んだ表を MemTable より新しいものとして並べるので、この Flush はいらない。

索引への登録（L5）、カタログの更新（L3）、論理差分（§6.5）も同じトランザクションに含める。表だけが見えて索引がない、という途中状態は存在しない。

**モデル。** r16 で取り込みを FM-STORAGE-003 に入れた（`IngestCommit`）。モデルの取り込みは、表の同期と `FileIngest` を含む commit 記録の同期を 1 つの遷移で行う。表の行は時刻 0 で、実際の時刻は WAL の記録と manifest が持つ。R-MAT を外すと、close の後に v0.8.17 が時刻 0 の行を読み、取り込みより前の値を返す反例が出る（`no_materialize`、§13.6）。r18 で、記録の同期が失敗する遷移（`IngestFail`）と、止まった書き手が終わる遷移（`StopEnd`）を足した。R-UNC を外すと反例が出る（`delete_uncertain`、`decide_before_sync`、§13.6）。手順 1〜3 の間の割り込み（表は `sst/` にあり、記録も manifest もない状態）は、R-MAN で集合に入らないことだけをモデルが持ち、割り込みそのものは §13.1 で試す。

### 5.4 版の書き手と物理変更

版を変える操作（Flush、Compaction、Reclaim、取り込んだ表を版に入れること）は、1 つの書き手が 1 つずつ、直前の版に対して前提を検証してから反映する（Pebble の `logLock`、RocksDB の `LogAndApply` の書き手の列と同じ）。ロック順は「commit の直列化区間 → 版の書き手」の 1 つだけである。

1. 計画を、その時点の版（`base_version`）に対して立てる。出力の表を `pending_outputs` に登録する。
2. 出力を `sst/` に書いて同期する。版の書き手は、自分より前に反映されたすべての変更の結果に対して次を検証してから、メモリの版に反映する。
   - 入力の表がすべて今の版に残っている（並行した Compaction に取られていない）。
   - 削除マーカーや旧版を**実際に除去した** Compaction では、次の 3 つを**すべて**満たす表 f が版にあれば、反映を拒否する（§5.5）。(1) f は計画の後に版へ加わった。(2) f のキー範囲が、**入力の表のキー範囲の和**と重なる。(3) f の `smallest_ts` が、除去した版の最大の時刻以下である。
   - 変更の `requires_lsn` が今の版の `flushed_lsn` 以下である。満たさなければ反映せず、Flush を求めてから並び直す。
   - Flush では、それより古い immutable MemTable がすべて反映済みである（§5.5 条件 4）。新しい版の `flushed_lsn` は L2 から受け取った `applied_lsn` 以下である。L2 が停止状態なら反映しない。
   - 検証に失敗したら反映せず、出力を `pending_outputs` から外す。出力の表は、どの版も参照しないので消してよい。
3. 反映と同時に manifest を置き換え（§5.2 の Flush の順）、`pending_outputs` から外す。物理変更が強制終了の後にも残るのは、manifest の置き換えが終わったときである。それまでに止まれば、前の manifest の状態に戻り、WAL の再生で同じ論理内容になる。物理変更は論理内容を変えないので、どちらに戻っても読める内容は同じである。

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
- 取り込んだ表は commit 時に `ingest_ts` を受け取り、その commit は版に入れるまで次の commit を通さない。Flush 前の取り込みの表は MemTable と同じく Flush で表の一覧に移る。取り込んだ表は削除マーカーと範囲削除を含まない（§5.3 手順 3 で拒否する）ので、古い版を残したまま削除マーカーだけが先に表へ入る経路は Flush だけで、それは FIFO で順序づけられる。WAL の再生は回復の中で、保守ワーカーの開始より前に終わる（§5.2 の open）。`X.alopex` の footer から作る版は最初の版である（§5.7）。
- 移行のバックフィルや再送された要求も通常の commit なので、新しい時刻を受け取る。過去の時刻で版を書く経路はない。

既存の方式設計 [alopex-db-design-spec.md §3.1.2](../concepts/alopex-db-design-spec.md) にある「最下層では削除マーカーを即時除去する」は、この 4 条件を満たすときだけに改める（§16）。

### 5.6 リーダー資源

```rust
/// 開いている表の上限付きキャッシュ。起動時も運転中も同じ上限に従う
pub struct TableCache {
    capacity: usize,
    readers: Mutex<LruCache<TableId, Arc<TableReader>>>,
}

/// 表の置き場。どちらも同じ SSTable の形式で読む
pub enum TableLocation {
    /// `X.alopex` の中のセクション（D3 によりセクションの位置が SSTable の先頭）
    Container { offset: u64, len: u64 },
    /// サイドカーの `sst/<id>.sst`
    Sidecar { id: u64 },
}

impl TableCache {
    /// 必要時に開き、上限を超えたら使われていないリーダーから閉じる
    pub fn get(&self, table: &TableMeta) -> Result<Arc<TableReader>>;
}
```

- `X.alopex` のセクションは、展開せずに位置と長さで読む（D13 (A)）。出荷済みの `SSTableReader` はパスで開くだけなので（[sstable.rs L1127](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/sstable.rs#L1127)）、位置と長さで開く入口を足す。D3 はこれを見越してセクションの位置を SSTable の先頭にしている（[single-file-convergence L62](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/single-file-convergence.md#L62)）。#920 の未公開ブランチの `open_at`（§1）が同じ形である。
- open は、表ごとに footer・索引ブロック・メタデータだけを読み、表全体の CRC は読まない。データブロックの CRC は、読むたびに確かめる（§3.6.2 の 1 番目）。索引と Bloom にはブロックごとの CRC がなく、候補から外す判定はデータブロックの CRC を読む前に返るので、表のバイトの自己検査は、プロセスごと表ごとに 1 回、その表を初めて検索に使う前に行う（R-SST）。期待値は、選んだ footer の SectionIndex の `checksum` か、表の footer の全体の CRC で、そのとき読んだバイトからは作らない。open の時間はデータ量に比例しないまま、索引と Bloom の破損は、判定に使う前にエラーになる。検査の費用は、その表を初めて使う検索が払う（§13.4 で測る）。
- リーダーは `X.alopex` の 1 つの記述子を共有し、位置指定で読む（`pread`）。上限に達して開けない場合は、使われていないリーダーを閉じて再試行し、それでも開けなければエラーを返す。
- 範囲走査も、点検索と同じく、出荷済みのキー範囲の枝刈りとこのキャッシュを使う（D14。[single-file-convergence L72](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/single-file-convergence.md#L72)）。表ごとに開き直して全体の CRC を読むこと（[mod.rs L2090](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/mod.rs#L2090)）はしない。

### 5.7 旧形式

r15 以降は新しい保存形式を作らないので、旧形式の扱いは出荷済みの互換表（[single-file-convergence §4、L76–L84](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/single-file-convergence.md#L76-L84)）を引き継ぐ。変えるのは、コンテナを展開せずにその場で読むことだけである。

| 既存の形 | 見分け方（1 行ルール） | r16 の open |
|---|---|---|
| `X.alopex` だけ（v0.8.8〜v0.8.17 が close した DB、配布物） | `lsm.wal` がなく、`X.alopex` が有効 | その場で開き、R-FENCE。close は R-A-APPEND で末尾に足す。close の後も v0.8.8〜v0.8.17 が読める |
| v0.8.8〜v0.8.17 が強制終了で残したサイドカー（版 2 の `lsm.wal`） | `lsm.wal` がある | R-MIG。出荷済みの回復（`sst/` の表と WAL の再生）で、集合は出荷済みの規則（`sst/` の一覧）で決まる。サイドカーに manifest が残っていても読まない。読めない表は飛ばさずに open を失敗させる（§3.6.2 の 3 番目）。最初の commit の前に、再生した分を R-FLUSH の順で Flush し、manifest を書き、`lsm.wal` を v0.8.17 が拒む版に置き換える（一時ファイル、同期、rename、ディレクトリの同期）。基準の footer を持たないので、次の close は R-A-REWRITE で書く |
| `X.alopex.d/` と 0 バイトの `X.alopex`（v0.8.6）、`X.alopex.d/` だけ | `X.alopex` が `HEADER_SIZE + FOOTER_SIZE` 未満で印と判定 | 上の行と同じ。最初の close で `X.alopex` を作る（R-A-REWRITE と同じ書き方で、出荷済みの「最初のクリーン close で本物のコンテナに昇格する」と同じ） |
| v0.8.7 以前のディレクトリの DB、素のディレクトリ | 出荷済みの `ConvergePolicy::SidecarOnly` | 対象にしない（§17） |

- v0.8.x のサイドカーの `lsm.wal` を置き換える手順は、#682 が WAL v2 を v3 に上げる手順（[wal-overflow-format L171–L177](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/wal-overflow-format.md#L171-L177)）のうち WAL の部分と同じで、コンテナの版は上げない。置き換えの前に止まれば v0.8.17 がそのサイドカーを開ける状態のまま、後なら新しい版だけが開ける。どちらでも応答済みの commit は WAL か `sst/` にある。r16 では、この行をモデルに入れた（始まりの状態 `v2`、v0.8.17 の書き込みの遷移 `OldSession`）。manifest を読むと、置き換えの途中の強制終了の後に v0.8.17 がそのサイドカーに書いた値が、新しい版で見えなくなる（`mig_reads_manifest` の反例、§13.6）。
- R-FENCE が作るサイドカーの `lsm.wal` の版は 4 で、close が書く Metadata の `wal_format_version` は 2、コンテナの版は上げない（R-VER）。版 4 は、v0.8.17 の通常の reader（2 より新しい版を拒む）と overflow の reader（ちょうど 3 のときだけ受け付ける）のどちらにも拒まれる。#682 の overflow の版 3 は使わない。版 3 を使うと overflow の reader がサイドカーを開く。overflow を有効にした DB は、#682 の規則（有効にするときにコンテナのヘッダーを 0.2.0 にする。[wal-overflow-format L171–L175](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/wal-overflow-format.md#L171-L175)）に従い、close の後も v0.8.17 では読めない。
- `#920` の未公開ブランチ（`perf/920-read-opt`）が書いた表プロパティ `int_pk` / `int_pk_migrating` は公開版の形式ではないため、互換の対象にしない（§14 決定 8）。

### 5.8 失敗の扱い

失敗の分類は、`X.alopex` への書き込みとサイドカーへの書き込みで共通にする。本番とテストで同じコードを通すため、L1 の中の書き込みはすべて 1 つの入口（`StorageFile`）を通し、テストではそこに故障を注入する。

```rust
pub enum FileError {
    /// 何も変えていないことが分かっている失敗
    NotApplied(io::Error),
    /// 書いた範囲のどこまで届いたかが分からない失敗
    Partial(io::Error),
    /// 同期の失敗。何が耐久化されたかが分からない
    Durability(io::Error),
}
```

| 失敗 | 扱い（出典） |
|---|---|
| `lsm.wal` の書き込みの `Partial`、同期の `Durability` | writer を止め、以後 WAL に書かない（結果が分からない書き込みの後は止める。[release/v0.8.17 L210–L211](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/release/v0.8.17.md#L210-L211)、§6.1）。再オープンかエラーの後の close の回復が、WAL の CRC の合う最後の記録までを使う |
| 取り込みの commit 記録の同期の `Durability` | 上の行と同じく writer を止め、取り込みの表を `sst/` から消さない（R-UNC）。次の open が記録を再生したときだけ取り込みは確定し、確定は `lsm.wal` の名前を耐久にした後に決める（[wal-overflow-format L57–L63](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/wal-overflow-format.md#L57-L63)） |
| `sst/` の表、manifest、`checkpoint.meta` の書き込みか同期の失敗 | 版の書き手を止める。再試行しない。前の manifest と `checkpoint.meta` はそのまま残っている（一時ファイルからの置き換え）ので、再オープンはそこから続ける |
| close の追記（R-A-APPEND〜R-A-FOOT、R-PRUNE の 1 回目の同期）の失敗 | close はエラーを返し、サイドカーを消さない（D6、D7）。末尾に途中まで書いたバイトは死んだバイトとして残る。次の open は R-A-OPEN で、記録した L の footer を使い、末尾のバイトは、有効な footer に見えても使わない。L の footer が指す表は manifest の集合にあり、commit はすべて `lsm.wal` にある。`X.alopex` に書けない限り、単一ファイルの約束は守れないことを利用者に返す（§3.3.1 の 3 行目） |
| R-A-REWRITE の失敗 | 出荷済みのとおり、`X.alopex.tmp` を正本にせず、前の `X.alopex` とサイドカーが残る。`X.alopex.tmp` は次の open が消す（R-STAGE） |
| 名前の公開の後のディレクトリの同期の失敗（manifest、`checkpoint.meta`、`lsm.wal`、`X.alopex` の rename の後） | `Durability` として扱う。書き手を止め、置き換えで外したもの（前の manifest が指す表など）も新しいものも消さない。どちらの名前が残ったかは、次の open が見た名前で決まり、その open が R-PUB で耐久にする（RocksDB の隔離。[version_set.cc L6750–L6760](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/version_set.cc#L6750-L6760)） |
| Drop がサイドカーを消す途中の失敗 | 記録して止め、残ったサイドカーを正本のままにする。close の戻り値は変わらない（§3.3.1） |
| R-FENCE の失敗 | open を失敗させる。`lsm.wal` を書く前なら何も変わっていない。書いた後なら、次の open は `lsm.wal` を見つけてその manifest と R-A-OPEN で開く |
| 読み取りの CRC の不一致（セクション、表のブロック、manifest、footer）、manifest の版か長さの不一致（R-REC）、表のバイトの自己検査の不一致（R-SST） | open または読み取りをエラーにする。前の footer に戻ったり、表を飛ばしたり、空の DB として開いたり、空の結果を返したりしない（D4） |

同期の失敗の後に再試行して成功を返すことはしない。止まった部品は、再オープンか、エラーの後の close の回復でだけ元に戻る。

### 5.9 障害モデルと規則の検証

設計の正しさは、TLA+ のモデル FM-STORAGE-003 で確かめた（alopex の `formal/tla/storage/SidecarConvergence.tla`、§13.6）。モデルは、§5.2 の規則と、出荷済みの v0.8.17 の open と書き込みを遷移として持ち、強制終了と電源断の下で、到達した状態で不変条件が成り立つかを TLC で調べる。到達できる状態を調べ終えた構成と、時間で打ち切った構成は §13.6 に分けて書いた。

**障害モデル。**

| 記号 | モデル | 停止後に残るもの | モデルでの扱い |
|---|---|---|---|
| K | プロセスの強制終了 | 完了したシステムコールの結果はすべてページキャッシュに残る | `Kill`。メモリの状態だけを失う。回数の上限は `MaxKill` |
| P | 電源断・OS の停止 | 同期済みの記録は残る。`X.alopex` の同期していない末尾は、先頭からいくつかの記録が残り、残った記録のそれぞれは無傷か途中で切れる（CRC が合わない）かのどちらかになる。サイドカーのファイル（`lsm.wal`、`sst/`、manifest、`checkpoint.meta`）の中身は、同期の後でしか頼らない。名前（rename と unlink）は、親ディレクトリを同期するまで、電源断で前に戻りうる（r17）。`X.alopex` の rename（R-A-REWRITE）が戻ると前の `X.alopex` に戻り、`X.alopex.tmp` が残りうる | `Power`。回数の上限は `MaxPower`。K と別に数える。名前ごとに見える値と媒体の値を持ち、`SyncDir` が媒体の値をそろえ、`Power` が見える値を媒体の値に戻す |
| W | 書き戻しの失敗 | 同期が失敗を返し、何が耐久化されたかが分からない | `ErrStop`（r17）。名前の同期と `X.alopex` の同期で I/O エラーを起こし、§5.8 により書き手を止める。止まった書き手は何も消さずに終わり（`StopEnd`）、次の open が回復する。回数の上限は `MaxErr` |
| M | 媒体の故障 | 同期済みのバイトが後から壊れる | モデルにない。§3.3.2 のとおり CRC で検出してエラーにする |

検査する構成は、K だけ（`MaxKill` 2、`MaxPower` 0）、P だけ（0 と 2）、K と P を 1 回ずつ（どちらの順でも）の 3 通りで、どれも W を 1 回まで含む（`MaxErr` 1。§13.6）。K と P を 1 回ずつの構成は、始まりを v0.8.17 の `X.alopex`、v0.8.17 が残した版 2 のサイドカー、新しい DB の 3 通りにし、`converge()` を入れた構成（`Conv`）と、close が足した表のバイトが footer の形をしている構成（`Forge`）を、それぞれ別に持つ。両方を入れて上限を小さくした構成（`Tiny`）は、時間を区切って調べた。定数 `RSync1` は r15〜r17 の同期の位置と比べるために残したもので、規則ではない。r18 の構成はすべて `none`（footer の前に同期しない）である。

**不変条件。**

| 不変条件 | 意味 |
|---|---|
| `AckedSurvive` | 新しい版が開いている間、読める内容が応答済みの commit と一致する |
| `RecoverOpens` | 強制終了・電源断の後、新しい版の open は必ず成功する |
| `OldNeverWrong` | v0.8.17 は、版で拒むか、応答済みの commit とちょうど同じ内容を読むかのどちらかで、それ以外の内容を読まない |
| `NewReadsAtRest` | `lsm.wal` がないとき、新しい版は `X.alopex` だけから応答済みの commit を読む |
| `SingleFileAtRest` | Drop の削除が終わった後、サイドカーも `X.alopex.tmp` もなく、`X.alopex` だけが残る |
| `UnitCopyAfterClose` | close か `converge()` が成功を返した後は、サイドカーがどうなっていても、媒体にある `X.alopex` だけで、戻ったときに応答済みだった commit がちょうど読める（r17） |
| `OldReadsAtRest` | close が終わった後、v0.8.17 が `X.alopex` から応答済みの commit をすべて読める |
| `UniqueRest` | 末尾の footer は、どの表も 1 回しか列挙しない |
| `MonoTs` | 新しい版が開いている間、次の時刻は応答済みのどの commit の時刻よりも大きい（r18） |
| `NoDoubleOwn` | 1 つの表を manifest の集合と再生した `FileIngest` の両方が持つことはなく、1 つの行を MemTable と表の両方が持つこともない（r18） |
| `ReturnAfterDurable` | close か `converge()` が成功を返した後は、`X.alopex` の名前が耐久で、`converge()` なら耐久な manifest の L が `X.alopex` の末尾を指す（r19） |

**規則とモデルの対応。** 各規則を 1 つ外した構成（`formal/tla/storage/unsafe/`）で TLC を走らせると、下の不変条件の反例が出る。反例の手順は §13.6 にある。

| 規則 | モデルの遷移と定数 | 外したときに破れる不変条件 | 外した構成 |
|---|---|---|---|
| R-FENCE（版） | `FenceWal`、`OldRead`。`RFence` | `OldNeverWrong` | `no_fence` |
| R-FENCE（manifest が先） | `FenceMan`、`FenceWal`。`RFenceOrder` | `RecoverOpens` | `fence_wal_first` |
| R-SEQ（収束した LSN から始める） | `OpenNoWal`、`FenceMan`。`RInitPos` | `MonoTs` | `no_init_pos` |
| R-SEQ（`flushed_lsn` を集合と同時に書く） | `FlushMan`、`OpenWal`（`Start`）。`RApplied` | `NoDoubleOwn` | `no_applied` |
| R-MIG | `OpenV2`、`MigFlushStart`、`MigMan`、`MigWal`。`RMigIgnoreMan` | `AckedSurvive` | `mig_reads_manifest` |
| R-MAN | `OpenWal`、`FlushMan`、`CompactPublish`。`RManifest` | `NoDoubleOwn` | `no_manifest` |
| R-FLUSH（manifest が `checkpoint.meta` より先） | `FlushMan`、`FlushCkpt`。`RFlushOrder` | `AckedSurvive` | `ckpt_before_manifest` |
| R-FLUSH（WAL の回収が最後） | `FlushReclaim`。`RReclaimLast` | `AckedSurvive` | `reclaim_first` |
| R-ADMIT | `Admit`、`Write`、`IngestCommit`、`CloseBegin`、`CvBegin`。`RCommitLock` | `UnitCopyAfterClose` | `no_commit_lock` |
| R-A-APPEND | `AppSec`、`NewLive`、`OpenWal`。`RLocByFooter` | `UniqueRest` | `loc_by_manifest` |
| R-A-FOOT | `AppIdx`、`AppFoot` | （遷移そのもので、外した構成はない） |  |
| R-A-OPEN（記録した位置だけを使う） | `FooterPos`。`RAtL` | `RecoverOpens` | `adopt_end_footer` |
| R-A-OPEN（書き直し先を L に書き直す） | `OpenWal`、`Rerecord`。`RRerecord` | `RecoverOpens` | `no_rerecord` |
| R-A-REWRITE | `RwTmp`、`RwRename` | （遷移そのもの） |  |
| R-CONV | `CvBegin`、`Rebase`、`CvRet`、`RebaseDel`、何も変わっていないときの `CloseNoop`（manifest も書かずに戻る）。`RConverge` | `UnitCopyAfterClose` | `converge_mark_only` |
| R-PRUNE の 1 回目と R-CONV（成功を返す位置） | `Sync2`、`RwSynced`、`CvRet`。`RReturnDurable` | `ReturnAfterDurable` | `return_early` |
| R-PRUNE（footer の後に同期してから `lsm.wal` を消す） | `Sync2`、`PruneWal`。`RSyncBeforePrune` | `NewReadsAtRest` | `prune_before_sync` |
| R-PRUNE（`lsm.wal` の削除を同期してから残りを消す） | `PruneWal`、`SyncDir`、`PruneRest`。`RPruneOrder` | `RecoverOpens` | `prune_rest_early` |
| R-PRUNE（最新のときだけ消す） | `DropReconverge`、`PruneWal`。`RDropCurrent` | `OldNeverWrong` | `drop_not_current` |
| R-PUB（open が見た名前を同期する） | `OpenNoWal`、`OpenWal`、`OpenV2`、`SyncDir`。`ROpenDirSync` | `OldNeverWrong` | `no_open_dir_sync` |
| R-PUB（外したものは manifest の名前が耐久になってから消す） | `CompactPublish`、`CompactDel`、`RebaseDel`。`RKeepInputs` | `RecoverOpens` | `delete_inputs_early` |
| R-UNC（表を残す） | `IngestFail`、`StopEnd`。`RKeepUnc` | `RecoverOpens` | `delete_uncertain` |
| R-UNC（`lsm.wal` が耐久になってから決める） | `OpenWal`、`SyncDir`。`RDecideDurable` | `AckedSurvive` | `decide_before_sync` |
| R-STAGE | `OpenNoWal`、`OpenWal`、`OpenV2`、`RwTmp`。`RStage` | `SingleFileAtRest` | `no_stage` |
| R-VER | `AppFoot`、`RwRename`、`AtRest`。`RWalFmtOld` | `OldReadsAtRest` | `wal_format_new` |
| R-MAT | `AppSec`、`RwRename`、`Rows`。`RMaterialize` | `UnitCopyAfterClose` | `no_materialize` |
| R-REC、R-SST | （モデルにない。バイトの検査で、§13.1 で試す） |  |  |

モデルにないことは §13.6 にまとめる。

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
    2. commit_lsn を採番する。単一ノードでは commit_ts = commit_lsn とする
       （外部時刻が与えられていればそれを検証して使う、§6.4）
    3. commit 記録（WAL の記録の種類 4。R-VER）を `lsm.wal` に書いて同期する（出荷済みの WAL の枠）   ← ここで確定
       { commit_lsn, commit_ts, TxnKind, 書き込み集合（論理差分ログ §6.5 と要求記録を含む）,
         FileIngest[], 適用位置[] }
    4. MemTable に適用し、FileIngest があれば L1 の版の書き手が取り込んだ表をメモリの版に入れる（§5.3）
    5. applied_lsn を commit_lsn に進め、公開時刻 visible_ts を commit_ts に進める
  直列化区間を出て、応答する   ← 取り込みも導入の後に応答する（§5.3）
```

**commit 記録のバイト。** 1 件の枠は出荷済みの WAL のまま（LSN u64、本体の長さ u32、本体、全体の CRC32。[wal.rs L412–L458](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/wal.rs#L412-L458)）で、`commit_lsn` は枠の LSN である。本体は、種類（u8 の 4）の後に、出荷済みの `Batch` と同じ可変長整数の書き方で、`commit_ts`、`TxnKind`（u8）、書き込みの数とそれぞれ（`Batch` の 1 件と同じ形）、`FileIngest` の数とそれぞれ（表の番号、種類 u8、長さ付きの最小キーと最大キー、大きさ、CRC32 u32）、適用位置の数とそれぞれ（`range_id`、`epoch`、`applied_index`）の順に並べる。単一ノードでは適用位置の数は 0 で、`commit_ts` には `commit_lsn` と同じ値を書く。出荷済みの再生も LSN を時刻に使っている（[mod.rs L2243–L2257](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/mod.rs#L2243-L2257)）。出荷済みの種類（Put 0、Delete 1、Batch 2）は変えない。種類 3 は #682 の overflow の参照が使っているので使わない（[wal-overflow-format L50–L55](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/wal-overflow-format.md#L50-L55)）。v0.8.17 は版 4 の WAL を開く前に拒み（R-VER）、知らない種類の記録も拒む（[wal.rs L102–L120](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/wal.rs#L102-L120)）。

- **可視条件は `commit_ts <= read_ts` である。** 新しい読み手の `read_ts` は `visible_ts` 以下から取る。`visible_ts` は手順 4 がすべて終わってから進むので、適用途中の状態はどの読み手にも見えない。
- 手順 3 より前に失敗した場合、何も見えず、何も確定していない。
- **手順 3 の追記が部分的に書かれて失敗した場合、全部届いたかが分からない失敗の場合、同期が失敗した場合、または手順 4 が失敗した場合**、その commit は確定している可能性がある（§5.8 の `FileError::Partial` と `FileError::Durability`）。L2 は停止状態になり、`visible_ts` を進めず、以降の commit を受け付けない（読み取りは `visible_ts` 以下で続けられる）。再試行で成功扱いにはしない（[release/v0.8.17 L210–L211](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/release/v0.8.17.md#L210-L211)）。再オープンか、エラーの後の close の回復が `lsm.wal` を再生して状態を揃える（§5.2）。呼び出し元には「結果不明」を返し、要求記録（§6.4）で後から結果を確かめられるようにする。**停止状態の間は `lsm.wal` に書かない。** 壊れた記録の後ろに次の commit を書いて応答すると、再起動時に壊れた記録で再生が止まるので、応答済みの commit が消える。末尾を確立し直すのは回復だけで、回復は壊れた記録の前までを再生し、その位置に WAL の末尾を戻してから commit を受け付ける（出荷済みの [`truncate_tail_to`、wal.rs L1613–L1619](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/wal.rs#L1613-L1619)）。
- 二次インデックス、FTS、HNSW の確定済みの内容、カタログ、ジョブ状態、再開点、論理差分、要求記録はすべて書き込み集合に含まれる。L5 の索引登録が失敗したら commit 自体を失敗させ、表だけが見える状態は作らない。
- **範囲の読み取り。** 読み取り集合のキー範囲は、読んだ時点にあったキーだけでなく、その範囲に後から確定したすべての書き込みと競合する（phantom を防ぐ）。取り込みは取り込むキー範囲の全体を範囲の読み取りとして入れるので、並行した INSERT との順序が必ず決まる。
- **`applied_lsn`。** L2 は、手順 4 まで終わった commit の連続した最後の位置を `applied_lsn` として L1 に渡す。Flush の版は `flushed_lsn <= applied_lsn` でなければ反映しない（§5.4）。手順 3 が終わって手順 4 が終わっていない commit を、Flush が「反映済み」として扱うことはない。
- **停止状態での物理変更。** 停止状態の間は、Flush、Compaction、取り込んだ表を版に入れること、manifest と `checkpoint.meta` の置き換え、WAL の回収をすべて行わない。適用が途中の commit を含む MemTable を表に書くことも、その commit の記録がある WAL を回収することもない。close は、再オープンと同じ回復（WAL の再生）で確定した状態を決めてから `X.alopex` に書く（§3.3.1、§5.2 のエラーで止まった後の close）。状態を揃えるのは回復だけである。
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
| 外部時刻 | `begin_at(read_ts, …)` と `commit_at(commit_ts)`。時刻の供給元（Chirps の HLC / TSO）は L2 の外にあり、L2 は単調性と `gc_safe_point` 以上であることだけを検証する。単一ノードでは `commit_ts` は `commit_lsn` と同じ値で（§6.1）、回復の後も R-SEQ により戻らない。外部時刻を使う領域で、回復の後に単調性の起点をどの記録から決めるかは #187 で決める | #187、#274 |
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

Changefeed（[#507](https://github.com/alopex-db/alopex/issues/507) / #508 / #441）が再生する差分は、`lsm.wal` から後で作るのではなく、**commit と同じ確定点で論理差分ログに書く**。`lsm.wal` は状態の再生のためのもので、差分の履歴の保持には使わない。

| 責務 | 層 |
|---|---|
| 1 トランザクションの差分の内容を作る（論理表、行の論理 ID、before / after、DDL） | L4（実行器の書き込みバッファから、commit 要求の時に作る） |
| 差分を commit と原子的に永続化し、commit 順に並べ、保持と回収を行う | L2（中身は解釈しない） |
| どこまで読んだかを持ち、保持を宣言する | Changefeed の所有者（§3.2） |

- **差分の正規形。** L4 は、トランザクションの中で同じ行に起きた変更を 1 件にまとめる。before は、そのトランザクションが読み取り集合に入れて読んだ確定版で、§6.1 の競合検証により commit 直前の確定版と一致する。after は最終状態である。INSERT → UPDATE → DELETE のように before も after も「なし」になる行は出さない。DDL は文の順に、行の差分とは別の種類として出す。
- **書き込み先。** L2 は差分を `__changelog__/<commit_ts>` に、commit 記録の書き込み集合の一部として書く。1 トランザクションは 1 エントリで、エントリの境界がトランザクションの境界になる。位置は `commit_ts`（とエントリ内の順序）で、commit 順に並ぶ。
- **取り込み。** 一括投入のトランザクションは、取り込むキー範囲にある既存の行を読み取り集合に入れる。L4 はその before と、取り込むファイルの行を after として差分を作る。既存の行がない範囲なら INSERT だけになる。ファイル番号とキー範囲だけから差分を推定することはしない。
- **出さないもの。** `TxnKind::Reorganization`（移行のバックフィル、旧物理 ID の回収）は差分を出さない。移行中の二重書きでは、L4 が論理行として 1 件だけ出す。Flush、Compaction、close は commit 記録を作らないので差分に現れない。
- **保持。** 差分ログは KV のデータなので、Flush・Compaction を通って `X.alopex` の表に入る。`lsm.wal` を回収しても、close しても、`changelog_floor` より新しい差分は残る。L2 は `changelog_floor` より古いエントリだけを、`changelog_gc_floor` の更新と同じ commit で削除する（§6.3）。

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
- Compaction の失敗はワーカーが記録して再試行する。表のファイルとサイドカーの manifest、`checkpoint.meta` の書き込み・同期の失敗（§5.8）だけは再試行せず、停止状態にする。

### 10.3 同期 API との関係

- 移行ジョブと保守ワーカーは背景のワーカーで実行し、`flush` / `close` などの同期 API の中でバッチを実行しない。同期 API に時間枠を与えて「残り時間で次のバッチを始めるか」を判断する方式は、1 回の同期で枠を超えうるため採らない。
- `flush` は自分の MemTable の耐久化（Flush の版の永続化）だけを待つ。
- `close` は実行中のバッチを中止（トランザクションの abort）して待ち、Flush の後に §5.2 の close（R-A-APPEND〜R-PRUNE）を行ってロックを外す。中止したバッチは次の open で再開点から続く。`close` の所要時間は、MemTable の Flush と abort と、前の close からの変更の量で決まり、DB の大きさにも移行の残量にも依存しない（R-A-REWRITE を選んだ close だけは DB の大きさに比例する）。

## 11. レビュー指摘との対応

§11.1 の記号（B、M など）は、#920 の実装レビューのものである。r1〜r13 の各版のレビュー指摘と直し方の表は、それぞれの版のコミットの本書 §11 にある（r13 は [`40a7818`](https://github.com/alopex-db/docs/blob/40a7818/design/storage-layer-boundaries-design.md)）。r15 は L1 の方式を出荷済みの方式に戻したので（§0.2）、それらの表の L1 の規則（ブロック、チェックポイントの枠、ジャーナル、MR0 と MR1、開く手順の O1〜O10、F1〜F8）は本書から外した。 r13 から r15 への変更は §11.2、r15 から r16 への変更は §11.3 にある。

### 11.1 #920 の実装レビュー（[issuecomment-7719794003](https://github.com/alopex-db/alopex/issues/920#issuecomment-7719794003)）

| ID | 再現された事象 | 起こり得なくする規則 |
|---|---|---|
| B1 | 廃棄記録の書き込み失敗後、削除した値が再オープンで戻る | §5.1 サイドカーの manifest だけが有効集合を決める、§5.4 版の書き手が計画時と確定時の版を検証する、§5.5 削除マーカーは入力以外の全ファイルと `gc_safe_point` で判断する、§5.7 どちらが正本かは出荷済みの 1 行ルールで決める |
| B2 | 移行前に始めたトランザクションで行が 1 → 0 件、UPDATE / DELETE が 0 件で成功 | §7.2 SchemaSnapshot と依存の登録、§7.3 世代キーを競合検出に含める、§8.1 新旧は別の物理 ID、§10.1 段階は世代 |
| B3 | ファイル記述子の上限が低いと open が成功し、キーが欠ける | §5.2、§5.8 manifest にある表が読めなければ open 失敗（表を飛ばさない）、§5.6 起動時も TableCache の上限に従う |
| B4 | 移行前に検索した HNSW が移行後に誤った主キーを返す | §9.2 共有キャッシュは確定済みの内容と `content_ts` で識別、§9.3 新しい配置は新しい物理インデックス ID |
| B5 | 同じトランザクション内で作った HNSW に別のキーが混ざる | §8.2 RowCodec は SchemaSnapshot（未確定 DDL を含む）を必須とする |
| High | 最後の `compact_all` が最大 542 ms、失敗しても再試行されない | §10.2 保守は版から再発見する背景ワーカー、§10.3 同期 API でバッチを実行しない |
| M1 | 破損検出テストが 5/5 で失敗 | 原因は未確定（仮説: 破損位置と走査範囲の対応が偶然に依存）。§13.3 の適合試験で原因を切り分ける |
| M2 | ベンチが旧版にない API を呼ぶ、5 ms 未満の flush で終了判定、200 文中の最後だけ照合 | §13.4 計測は公開 API だけ、旧版データの生成を分離、ジョブ状態で完了判定、全文の値と件数を照合 |
| Low | clippy `chunks_exact_to_as_chunks` 2 件 | §13.5 品質ゲート |

### 11.2 r13 から r15 への変更

r14 は書きかけで止め、出していない。r15 は、依頼者の 3 つの指摘（§0.2）を受けて、L1 を出荷済みの方式（サイドカーと収束。[single-file-convergence](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/single-file-convergence.md)）に戻し、出荷済みの文書が後回しにした 2 つ（D13 の (A) と (C)）だけを、参考実装の方式で埋めた版である。

| r13 | r15 | 理由 |
|---|---|---|
| 運転中も `X.alopex` 1 つ。表もジャーナルも `X.alopex` の中のブロック | 運転中は出荷済みのサイドカー（`lsm.wal`、`sst/`、`checkpoint.meta`）と、新しく manifest。プロセスの終了後は `X.alopex` だけ | 出荷済みの方式。依頼者の要件は「プロセス終了後に単一ファイル」で、運転中の一時ファイルは認めている（2026-12-16） |
| 2 つの枠のチェックポイント、ジャーナルのブロック、ブロックの再利用（F1〜F8） | `lsm.wal`、`checkpoint.meta`、manifest の置き換え（出荷済みの手順）と、close の追記（R-A-APPEND〜R-PRUNE） | 自分で組み立てた手順をやめ、出荷済みの手順と、CouchDB と btree.c の追記を写す（§3.6.3） |
| 開く手順 O1〜O10、MR0 と MR1、確かめ直し | 出荷済みの 1 行ルールと R-FENCE、R-A-OPEN | 旧版の締め出しは、出荷済みの方針（版で締め出し、バイトを変えない）で足りる |
| 外への約束 P1〜P3（どう終わっても `X.alopex` だけ） | §3.3.1 は制御された終わり方（close、エラーで止まった後の close）だけを約束し、§3.3.2 は強制終了・電源断・媒体の故障で何が壊れうるか、どう検出し、どこまで戻るかを書く | 依頼者の指摘（2026-12-18）「そもそも失敗しない前提のシステムなんてクソです」 |
| ロックファイルを消す | 消さない（[single-process-lock D8 L134–L137](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/single-process-lock.md#L134-L137)） | 出荷済みの方針。#595 も「終了後に `x.alopex` と `x.alopex.lock` だけが残る（方針どおり）」と書く |
| 旧形式を採る open（O4）と、表を Compaction で書き直すこと | 旧形式はそのまま新しい形式。展開せずにその場で開く（§5.6、§5.7） | 新しい保存形式を作らない（[single-file-convergence L60](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/single-file-convergence.md#L60)） |
| モデル FM-STORAGE-001、FM-STORAGE-002 | FM-STORAGE-003（`SidecarConvergence.tla`） | 規則が変わったので作り直した。古いモデルは alopex の履歴（`c24928f2`）にある |

L2 より上（§6〜§10）の規則は変えていない。§3.1、§3.2 は r13 とバイト単位で同じである。§6〜§10 は、L1 を指す言葉（ジャーナル、チェックポイント、F8 など）だけを r15 の言葉に直した（§3.7）。

### 11.3 r15 から r16 への変更（alopex-db/alopex#1021 のレビュー）

[review 6408307276](https://github.com/alopex-db/alopex/pull/1021#pullrequestreview-6408307276) の 8 件と、r16 での直し方である。原因の分け方は §0.2 の後の §0.3 にある。

| 指摘 | 重さ | 原因（§0.3） | r16 の規則 | モデルでの確かめ方（§13.6） |
|---|---|---|---|---|
| 同じ表が `X.alopex` に 2 回載る（[comment 4975778124](https://github.com/alopex-db/alopex/pull/1021#discussion_r4975778124)） | Blocker | 1 | R-A-APPEND（置き場は選んだ footer で決め、載っていない表だけを足す。新しい SectionIndex は表を 1 回だけ持つ） | 不変条件 `UniqueRest`、外した構成 `loc_by_manifest` |
| 古い表から値が戻る（[comment 4975778137](https://github.com/alopex-db/alopex/pull/1021#discussion_r4975778137)） | High | 1 | R-MAN（集合は manifest だけ。Compaction は 1 回の置き換えで公開する）、R-FENCE（前のサイドカーの残りを集合に入れない） | 外した構成 `no_manifest`。Compaction と削除をモデルに足した |
| 強制終了で残った footer を L にした後の電源断（[comment 4975778161](https://github.com/alopex-db/alopex/pull/1021#discussion_r4975778161)） | High | 2 | R-A-OPEN（同期してから L を記録する） | 外した構成 `no_open_sync` |
| Flush が WAL を回収しない（[comment 4975778142](https://github.com/alopex-db/alopex/pull/1021#discussion_r4975778142)） | Blocker | 2 | R-FLUSH（表、manifest、`checkpoint.meta`、WAL の回収の 4 段） | 外した構成 `ckpt_before_manifest`、`reclaim_first` |
| 旧版が読む版と取り込みの時刻（[comment 4975778169](https://github.com/alopex-db/alopex/pull/1021#discussion_r4975778169)） | High | 3 | R-VER、R-MAT | 不変条件 `OldReadsAtRest`、`OldNeverWrong`、外した構成 `wal_format_new`、`no_materialize`。取り込みをモデルに足した |
| R-FENCE の公開がモデルで 1 遷移（[comment 4975778149](https://github.com/alopex-db/alopex/pull/1021#discussion_r4975778149)） | High | 2 | R-FENCE（manifest が先、`lsm.wal` は rename で最後）、R-MIG | 外した構成 `fence_wal_first`、`mig_reads_manifest`。始まりの状態 `v2`、`fresh` と v0.8.17 の書き込みを足した |
| SectionIndex と footer が電源断で 1 単位（[comment 4975778155](https://github.com/alopex-db/alopex/pull/1021#discussion_r4975778155)） | High | 2 | R-A-SYNC1（Metadata と SectionIndex の後、footer の前に同期） | SectionIndex を footer と別の記録にした。外した構成 `sync_before_index`（r15 の位置） |
| 証跡の言葉、反例の手順、調べていないものの一覧（[comment 4975778175](https://github.com/alopex-db/alopex/pull/1021#discussion_r4975778175)） | Medium | — | — | 強制終了と電源断を別に数え、構成ごとに書き分けた。反例の手順は TLC の出力から写し、調べていないものは §13.6 に列挙した |

### 11.4 r16 から r17 への変更（docs#60 の r15 レビュー）

[review 6408376897](https://github.com/alopex-db/docs/pull/60#pullrequestreview-6408376897) の 22 件のうち、6 件は r16 で閉じた（§11.3 と同じ原因）。残る 16 件を 6 つの原因に分けた。r17 で直したのは、名前で公開する途中の状態と、残るファイルの扱い（原因 A）の 4 件である。4 件とも、直す前に r16 のモデルに名前の耐久化と `X.alopex.tmp` を足して反例として再現した（§0.4）。

| 指摘 | 重さ | r17 の規則 | モデルでの確かめ方（§13.6） |
|---|---|---|---|
| rename の後の同期の失敗で、前の名前が残るとは限らない（[comment 4975832863](https://github.com/alopex-db/docs/pull/60#discussion_r4975832863)） | High | R-PUB。名前は 3 つの状態（公開前、公開したが耐久か分からない、耐久）を持ち、open は見た名前を耐久にしてから commit を受け付け、外したものは名前が耐久になってから消し、同期が失敗したら止めてどちらも消さない（§3.5）。footer の後の同期の失敗では、末尾の footer が見えればそれを使う（§5.8。r18 では、`lsm.wal` がある間は末尾の footer を使わず、記録した L の footer を使う。§11.5） | 名前ごとに見える値と媒体の値を持ち、電源断で戻す。同期の失敗を `ErrStop` に足した。外した構成 `no_open_dir_sync`、`delete_inputs_early` |
| Drop の削除の成功を close の契約に含めていた（[comment 4975832870](https://github.com/alopex-db/docs/pull/60#discussion_r4975832870)） | High | close の契約を 2 つに分けた。close の成功は「`X.alopex` だけで読める」までで、サイドカーの削除は Drop の後始末として成否を close に返さない（§3.3.1。SQLite の `sqlite3WalClose` と同じ） | 不変条件 `UnitCopyAfterClose`（close の成功の後、`X.alopex` だけで応答済みの commit がちょうど読める）。`SingleFileAtRest` は Drop の削除が終わった後だけを見る |
| 中断した全体の書き直しの `X.alopex.tmp` が、次の追記の close では片付かない（[comment 4975832878](https://github.com/alopex-db/docs/pull/60#discussion_r4975832878)） | High | R-STAGE。ロックを持った open が、別名でない通常のファイルなら消して親ディレクトリを同期する。別名と通常でないファイルは消さずに open を失敗させる。昇格しない（出荷済みのステージングの照合と同じ） | `X.alopex.tmp` を状態に足した。`SingleFileAtRest` は `X.alopex.tmp` がないことも見る。外した構成 `no_stage` |
| `X.alopex` の完成と、元のパスの正本の切り替えを、同じ確定点にしていた（[comment 4975832918](https://github.com/alopex-db/docs/pull/60#discussion_r4975832918)） | Medium | 3 つを別の事後条件にした。`X.alopex` の完成（close の成功）、元のパスの正本の切り替え（`lsm.wal` の削除が見えたとき）、切り替えの耐久化（削除の後の親ディレクトリの同期）。残りの削除は耐久化の後（R-PRUNE の 2 段目） | `PruneWal`、`SyncDir`、`PruneRest` を別の遷移にした。外した構成 `prune_rest_early` |

残る 12 件の扱いは §11.5 にある。

### 11.5 r17 から r18 への変更（docs#60 の r15 レビューの残り）

残る 12 件を、原因ごとに手本を先に探して直した（原因の説明は §0.5）。モデルで確かめられる指摘は、直す前に r17 の規則に戻したモデルで反例として再現した。下の表の状態の数は、§13.6 の外した構成の数（現在のモデル）である。r18 のモデルで出した数は §0.5 にある。

| 指摘 | 重さ | 原因（§0.5） | r18 の規則（§5.2） | モデルでの確かめ方（§13.6） |
|---|---|---|---|---|
| [comment 4975832790](https://github.com/alopex-db/docs/pull/60#discussion_r4975832790) | Blocker | 1 footer の位置 | R-A-OPEN（記録した位置の footer だけを使う）、R-A-REWRITE（書き直し先を rename の前に manifest に書く）、書き直し先を使ったら耐久にしてから L を書き直す | `no_rerecord`（`RecoverOpens`、45,504 状態）、`loc_by_manifest`（`UniqueRest`、37,147 状態） |
| [comment 4975832850](https://github.com/alopex-db/docs/pull/60#discussion_r4975832850) | High | 1 footer の位置 | R-A-OPEN（`lsm.wal` がある間は末尾の 64 バイトを見ない） | 表のバイトが footer に見える場合（`Forge`）。`adopt_end_footer`（`RecoverOpens`、2,395 状態） |
| [comment 4975832825](https://github.com/alopex-db/docs/pull/60#discussion_r4975832825) | High | 2 採番と所有 | R-SEQ（Flush は集合と `flushed_lsn` を 1 回の manifest の置き換えで書き、回復はそれより後だけを再生する） | `no_applied`（`NoDoubleOwn`、294 状態） |
| [comment 4975832885](https://github.com/alopex-db/docs/pull/60#discussion_r4975832885) | High | 2 採番と所有 | R-SEQ（R-FENCE が `checkpoint.meta` と `flushed_lsn` を footer の `wal_sequence_number` にし、次の位置をその次から始める。出荷済みの D5 と同じ） | `no_init_pos`（`MonoTs`、44 状態） |
| [comment 4975832858](https://github.com/alopex-db/docs/pull/60#discussion_r4975832858) | High | 3 commit の受付 | R-CONV（`converge()` は `X.alopex` に応答済みの commit をすべて入れて耐久にしてから戻る。出荷済みの約束のまま） | `converge_mark_only`（`UnitCopyAfterClose`、27 状態） |
| [comment 4975832910](https://github.com/alopex-db/docs/pull/60#discussion_r4975832910) | High | 3 commit の受付 | R-ADMIT（close と `converge()` は始まりから戻るまで commit のロックを持つ）、R-PRUNE（close の後に commit があれば Drop が収束し直してから `lsm.wal` を消す） | `no_commit_lock`（`UnitCopyAfterClose`、668 状態）、`drop_not_current`（`OldNeverWrong`、164 状態） |
| [comment 4975832895](https://github.com/alopex-db/docs/pull/60#discussion_r4975832895) | High | 4 結果の分からない取り込み | R-UNC（表を消さず writer を止め、回復が記録を再生して `lsm.wal` を耐久にしてから確定を決める） | `delete_uncertain`（`RecoverOpens`、75 状態）、`decide_before_sync`（`AckedSurvive`、340 状態） |
| [comment 4975832802](https://github.com/alopex-db/docs/pull/60#discussion_r4975832802) | Blocker | 5 記録の形式 | R-SST（表を初めて枝刈りに使う前に、バイトの外の期待値で 1 度確かめる） | モデルにない（記録を値として持つため）。§13.1 の試験で確かめる |
| [comment 4975832809](https://github.com/alopex-db/docs/pull/60#discussion_r4975832809) | Blocker | 5 記録の形式 | R-VER（`lsm.wal` の版 4、commit 記録は種類 4。欄の並びは §6.1） | `wal_format_new`（`OldReadsAtRest`、407 状態）は版の締め出しだけを見る。欄の並びは §13.1 の試験 |
| [comment 4975832817](https://github.com/alopex-db/docs/pull/60#discussion_r4975832817) | High | 5 記録の形式 | R-VER（サイドカーの `lsm.wal` は版 4、`X.alopex` の Metadata の `wal_format_version` は 2 のまま） | `wal_format_new`（`OldReadsAtRest`、407 状態） |
| [comment 4975832948](https://github.com/alopex-db/docs/pull/60#discussion_r4975832948) | High | 5 記録の形式 | R-REC（manifest は版、長さ、CRC32 を持ち、使う前に確かめる。版と CRC の検査は `checkpoint.meta`、長さは WAL の 1 件の枠から写す） | モデルにない。§13.1 の試験で確かめる |
| [comment 4975832929](https://github.com/alopex-db/docs/pull/60#discussion_r4975832929) | Medium | 計測 | 規則は変えない。何も変わっていない close は何も書かない（D6、`CloseNoop`） | §13.4 の計測の項目に足した |

r16 で閉じた 2 件は、r18 で扱いを変えた。

- [comment 4975832832](https://github.com/alopex-db/docs/pull/60#discussion_r4975832832)（footer の前の同期の後に、footer が参照する Metadata と SectionIndex を書いていた）。r16 と r17 は R-A-SYNC1 で答えた。r18 は、`lsm.wal` がある間は末尾の footer を使わない。`lsm.wal` がない open が使う末尾の footer は、`X.alopex` 全体を同期した後のものだけである（R-PRUNE）。そのため、footer とそれが参照する索引の残り方の組は、使う footer に現れない。R-A-SYNC1 は外した。
- [comment 4975832840](https://github.com/alopex-db/docs/pull/60#discussion_r4975832840)（強制終了の後に見えた末尾へ L を進めると、前の footer へ戻れなくなる）。r18 の open は、見えた末尾へ L を進めない。書き直し先を使ったときだけ、`X.alopex` とその名前を耐久にしてから L を書き直す（`Rerecord`）。`no_rerecord` は、この順を外すと 2 回の強制終了で開けなくなる反例である。


### 11.6 r18 から r19 への変更（r18 の再レビュー）

依頼者が 2026-12-19 に共有した r18 の再レビュー（PR には投稿されていない）の 6 件。規則と要件は変えていない（§0.6）。

| 指摘 | 重さ | 原因（§0.6） | r19 の直し方 | 確かめ方 |
|---|---|---|---|---|
| 設計書：WAL の版を規則表は 4 に固定し、§5.7 と §16 は未決のまま（[comment 4975832817](https://github.com/alopex-db/docs/pull/60#discussion_r4975832817) の後段） | High | 1 | §5.7、§16、§17 を R-VER と同じ「サイドカーは 4、Metadata の `wal_format_version` は 2、コンテナの版は上げない」にした | 版 4 を v0.8.17 の両方の reader が拒むことは §13.1 の公開版のバイナリの試験。モデルは Metadata の版だけを見る（`wal_format_new`） |
| 設計書：§16 と §18 が、戻した `converge()` と外した R-A-SYNC1 を古い指示のまま（[comment 4975832858](https://github.com/alopex-db/docs/pull/60#discussion_r4975832858) の後段） | High | 1 | §16 の `converge()` を R-CONV の約束に、file-format-comparison の更新文を 1 回の同期に、§18 の実装順 1 を r18 の規則の一覧にした。決定 2 の manifest の形も R-REC に直した | `converge_mark_only`（`UnitCopyAfterClose`） |
| 設計書：R-REC が `checkpoint.meta` に全体の長さがあると書いている | Medium | 2 | 版と CRC は `checkpoint.meta`（固定 24 バイト）、長さは WAL の 1 件の枠、と §0.5、§5.1、§5.2、§14、§15 と台帳で書き分けた | 出荷済みのコード（checkpoint.rs L10–L80、wal.rs L412–L458）を開いて確かめた。モデルの外 |
| 設計書：§11.5 が、書き直し先の記録順を R-REC に付けている | Low | 2 | §11.5 のその欄を R-A-REWRITE にした | モデルでは `RwTmp` が manifest に書いてから `RwRename` する |
| モデル：close と `converge()` の戻りが、L の更新と、書き直しのディレクトリの同期より前にある | High | 3 | 不変条件 `ReturnAfterDurable` を足し、戻る位置を `RwSynced`（名前の同期の後）と `CvRet`（L を書いた manifest の同期の後）に移した。`UnitCopyAfterClose` は戻った後の窓を変数 `ret` で見る | r18 の順で反例（80 状態と 158 状態）。外す構成 `return_early`（`ReturnAfterDurable`、r19 のモデルで 100 状態。r20 のモデルでは 103 状態、§13.6） |
| モデル：先頭のコメントが外した同期の順を残している | Low | 1 | 先頭のコメントを、footer の後に 1 回の同期、書き直しは rename の後のディレクトリの同期、`converge()` は L の記録の後に戻る、に直した | コメントだけの変更 |

### 11.7 r19 から r20 への変更（r19 の再レビュー）

依頼者が 2026-12-19 に共有した r19 の再レビュー（両 PR とも可、PR には投稿されていない）の Low 4 件。規則と要件は変えていない。

| 指摘 | 重さ | r20 の直し方 | 確かめ方 |
|---|---|---|---|
| 設計書：§15 の左列が、外した「ヘッダーの前と後の同期」を本書の要素のままにしている | Low | 左列を「末尾にヘッダーを書き、その後に 1 回同期する」にした。前と後の同期は、右列の CouchDB と btree.c の説明だけに残した | §3.5 と R-A-FOOT（footer の後の 1 回）と同じ |
| 設計書：末尾の参照一覧が r16 のモデル（`840b61f1`、構成 4 と 9、r16 の証跡）のまま。§11.5 の状態の数が §13.6 と違う | Low | 参照一覧を §13.6 と同じコミット、8 と 24 の構成、r20 の証跡にした。§11.5 の数を §13.6 の数にし、§0.5 の数は r18 のモデルの数だと書いた | §13.6 の表と突き合わせた |
| モデル：台帳の先例の文が、外した同期の順（追記、同期、ヘッダー、同期）を遷移が写すものとして書いている。シナリオの R-A-FOOT の行が r19 の構成を書いていない | Low | 台帳を「CouchDB と btree.c はヘッダーの前と後で同期する。このモデルの追記は footer の後の 1 回だけで、規則を入れた構成の `RSync1` は `"none"`」にした。シナリオに、r19 と r20 の 8 構成も `"none"` と書いた | 規則を入れた 8 構成の `RSync1` を確かめた |
| モデル：何も変わっていない `converge()` が `Rebase` に入り、manifest を置き換える。R-CONV は「何も書かない」 | Low | `CloseNoop` で、耐久な manifest がすでに今の末尾を L として記録し、書き直しの途中でなければ（`CvSettled`）、`Rebase` に入らずにその場で成功を返すようにした。ファイルを書く close の `CloseNoop` は変えていない | この遷移に届くことを 9 状態の行動で確かめた。`converge()` を含む規則を入れた構成と、関係する外した構成を回し直した（§13.6） |

## 12. 用途別最適化の配置

| 用途 | 置くレイヤー | 守る契約 |
|---|---|---|
| 点検索・小口更新（主キー配置、Bloom フィルター、ブロックキャッシュ） | L4、L1 | 同じ世代の同じ行は同じ物理キー。キャッシュは `Version` に従属 |
| 範囲走査・全件走査・降順 LIMIT | L4（`KeyAccessPlan`）、L1（マージイテレータ） | 範囲の境界計算と押し込みの可否は L4 だけが決める |
| 列検索・集計 | L1（`sst/` の表として取り込む。§5.3）、L5 | 列セグメントは取り込みとして commit 記録で確定し、版に載る |
| 全文検索 | L5 | 行ハンドルで記録、確定済みの内容だけを共有キャッシュに置く |
| ベクトル検索（グラフ領域と連続ベクトル領域の展開） | L5、L1（`sst/` の表として取り込む） | 同上。表に属さない HNSW は `ExternalRowId::Raw` |
| 大きなトランザクション | L1（`sst/` の表として取り込む）、L2 | overflow は取り込みとして commit 記録で確定する |
| CSV・Parquet の一括投入 | L1（整列済みの表の取り込み）、L5 | 取り込みと索引の登録を同じ commit で確定する |

列セグメントやベクトル領域を、出荷済みの SSTable とは違う中身のセクションとして `X.alopex` に置くことは、保存形式の変更である。その場合は、[wal-overflow-format L155–L159](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/wal-overflow-format.md#L155-L159) の方針どおり、コンテナの版で旧版を締め出し、各クラッシュ点が「読める旧状態」か「明示的な新しい版の要求」になる設計を別に行う。r15 はそれをしない。

運転中の一時ファイル・経路別に再配置した写し・キャッシュは、各レイヤーの内側で自由に使ってよい。置く場所はメモリかサイドカーの中で、close の R-PRUNE がサイドカーと一緒に消す。強制終了の後にサイドカーの中に残ったものは、次の open が使わずに消す（manifest にも commit 記録にも載らないので、読み手から見えない）。

## 13. 共通適合試験（実装時の受け入れゲート）

### 13.1 障害注入

§13.6 のモデルが確かめるのは規則の組み合わせである。実装がその規則どおりに動くことは、次の試験で確かめる。各試験は、モデルのどの遷移と不変条件に対応するかを alopex の `formal/scenarios/FM-STORAGE-003.md` の「Implementation evidence」の列に書く。故障は `StorageFile`（§5.8）に注入する。

- **R-FENCE の 2 段。** manifest の置き換えの後・`lsm.wal` の rename の前で止め、新しい版が `X.alopex` から開き直し、v0.8.17 も `X.alopex` を読めること。`lsm.wal` の rename の後に止めれば、v0.8.17 が WAL の版で拒むこと。
- **Flush と Compaction の各段階。** 表の同期、manifest の置き換え、`checkpoint.meta` の置き換え、WAL の回収のそれぞれの前後で止め、応答済みの commit がすべて見えること（R-FLUSH、`AckedSurvive`）。Compaction が入力の `sst/` の表を消す途中で止めても、消した値が戻らないこと（R-MAN）。
- **close の各段階での強制終了と電源断。** R-A-APPEND（セクションの途中）、Metadata と SectionIndex の途中、SectionIndex の後・footer の前、R-A-FOOT（footer の途中）、R-PRUNE の 1 回目の同期の前後、`lsm.wal` の削除とディレクトリの同期の前後、残りの削除の途中のそれぞれで止める。電源断では、同期していないセクション、Metadata、SectionIndex、footer を、それぞれ独立に残す・消す・途中で切るの組み合わせで残す。どの場合も、次の open が manifest の L の footer か記録した書き直し先の footer を選んで成功し、応答済みの commit がすべて見えること（`AckedSurvive`、`RecoverOpens`）。
- **末尾の切れた追記と、footer に見えるバイト。** 追記の途中で止めた `X.alopex` を開き、R-A-OPEN が manifest の L で終わる footer を選ぶこと。footer まで書いて止めた `X.alopex` でも、`lsm.wal` がある間は末尾の footer を使わず L の footer を使うこと。追記した表の値に、追記の絶対位置に合わせて footer と同じ 64 バイト（`XPLA`、正しい CRC、合う `file_size` と `section_index_offset`）を置き、そこで止めても、open がそれを使わないこと（`adopt_end_footer` の反例の手順）。L の footer が指す SectionIndex かセクションの CRC が合わなければ、ほかの footer を探さずに失敗すること（D4）。`lsm.wal` を消した後の open だけが末尾の footer を使い、それは R-PRUNE の全体の同期の後のものであること。
- **R-A-REWRITE の後の L。** 全体の書き直しの rename の後、`lsm.wal` を消す前に止め、開いて、open が書き直し先を使ったときは `X.alopex` とその名前を耐久にしてから L を書き直すこと、その前後と次の close の追記の途中で止め、もう一度開けること（`no_rerecord` の反例の手順）。書き直し先を manifest に書く前に止めれば、前の `X.alopex` の L の footer で開くこと。その後の close が `X.alopex` にある表をもう一度足さず、footer がどの表も 1 回だけ列挙すること（`UniqueRest`、`loc_by_manifest` の反例の手順）。
- **旧版との行き来。** r18 の close が終わった `X.alopex`（R-A-APPEND と R-A-REWRITE の両方、取り込んだ表を含むもの）を v0.8.8 と v0.8.17 の公開版のバイナリで開き、Metadata の WAL の版で拒まれず（R-VER）、応答済みの commit をすべて正しい値で読めること（`OldReadsAtRest`、`OldNeverWrong`、R-MAT）。r18 が強制終了で残したサイドカーを v0.8.17 で開くと、通常の経路でも overflow の経路でも WAL の版 4 のエラーになり、ファイルを変えないこと（R-FENCE）。期待値は v0.8.17 のバイナリで fixture を読んだ結果として、r18 の手順とは独立に作る。モデルの `OldReadsAtRest` は表の項目から値を戻すところまでを理想化したもので、バイトの互換はこの試験で確かめる。
- **v0.8.x が残したサイドカー。** v0.8.8〜v0.8.17 が強制終了で残したサイドカー（版 2 の `lsm.wal`）を r18 で開き、回復し、R-MIG の各段階（Flush、manifest、`lsm.wal` の一時ファイル、rename、ディレクトリの同期）で止めても、v0.8.17 か r18 のどちらかが応答済みの commit をすべて読めること。途中で止めた後に v0.8.17 が書いた値も、次に r18 で開いたときに見えること（`mig_reads_manifest` の反例の手順）。`sst/` の表が 1 つ読めなければ open が失敗すること。
- **v0.8.6 の印と `X.alopex.d/` だけの DB。** 最初の close で `X.alopex` ができ、`X.alopex.d/` がなくなること。
- **同期の失敗（W）。** すべての `sync` に失敗を注入し、(1) 同じ処理が再試行せず writer が止まり、成功を返さないこと（release/v0.8.17 L210–L211）、(2) その後の close が回復で確定した状態を決めてから `X.alopex` に書くか、書けなければエラーを返してサイドカーを残すこと（§3.3.1）、(3) 止まった後に開き直して電源断を入れても、応答済みの集合が成り立つこと。
- **採番と所有の位置（R-SEQ）。** `wal_sequence_number`=100 の `X.alopex` だけから開き、`checkpoint.meta` と `flushed_lsn` が 100、最初の commit の LSN が 101 であること。R-FENCE の各段階の直後に止めて開き直しても、次の commit の時刻が応答済みの時刻より大きいこと（`no_init_pos` の反例の手順）。取り込みを含む Flush の manifest の置き換えの後、`checkpoint.meta` の前で止めて開き、その取り込みの表が集合に 1 回だけあり、Flush 前の表として二重に持たないこと（`no_applied` の反例の手順）。
- **commit の受付と close、`converge()`（R-ADMIT、R-CONV）。** 別のスレッドから commit を続けながら close と `converge()` を呼び、各段階（Flush、セクション、索引、footer、同期）の間に commit を割り込ませる。close と `converge()` が成功を返したときに、それまでに応答した commit がすべて、その時点の `X.alopex` の単体のコピーにあること（`no_commit_lock`、`converge_mark_only` の反例の手順）。close の後に commit した値が、Drop の後の `X.alopex` にあること（`drop_not_current` の反例の手順）。何も変えずに close したとき、`X.alopex` のバイトと長さが変わらないこと。何も変えずに `converge()` を呼んだとき、`X.alopex` も manifest も書かないこと（どちらも `CloseNoop`）。書き直しの close が、rename の後の親ディレクトリの同期より前に成功を返さないこと、`converge()` が、L を新しい末尾にした manifest の置き換えが終わる前に戻らないこと（`return_early` の反例の手順。同期と置き換えに遅延を注入して、戻りの時刻と比べる）。
- **結果の分からない取り込み（R-UNC）。** 取り込みの commit 記録を全部書いた後で同期だけを失敗させ、writer が止まり、表が `sst/` に残ること（`delete_uncertain` の反例の手順）。開き直して記録が残っていれば取り込みが全件見え、残っていなければ見えないこと。開き直した直後、`lsm.wal` の名前を耐久にする前に電源断を入れても、応答済みと扱った取り込みが消えないこと（`decide_before_sync` の反例の手順）。
- **記録のバイト（R-REC、R-VER）。** manifest の版、長さ、本体の 1 バイト（キー範囲の境界の 1 バイトを含む）、CRC を 1 つずつ変え、どれでも open が失敗すること。manifest の長さをファイルの長さより短く、長くしても失敗すること。版 4 の `lsm.wal` の commit 記録（種類 4）を §6.1 の欄の並びで書き、読み戻して同じ値になること。v0.8.17 の通常の reader と overflow の reader が、版 4 の `lsm.wal` を書き換えずに拒むこと。
- **表の遅延検査（R-SST）。** `X.alopex` の表と `sst/` の表のそれぞれで、Bloom のビット 1 つ、索引の境界キーの 1 バイト、データブロックの 1 バイトを変え、その表を初めて使う読み（その表を候補から外す読みを含む）がエラーになり、「キーなし」を返さないこと。同じプロセスで 2 回目以降の読みは検査を繰り返さないこと。
- **WAL の部分書き込み。** commit の記録の書き込みを短い書き込みの後にエラーにし、次の要求がエラーになること、再オープン後の要求記録（§6.4）と応答済みの集合が一致すること。
- **CRC の破損。** セクション、`sst/` の表、manifest、`checkpoint.meta`、footer のそれぞれのバイトを壊し、open か読み取りがエラーになり、空の DB として開かないこと（D4）。
- **プロセス終了後のファイル。** close の後と、エラーで止まった後の close の後に、DB の名前の場所に `X.alopex` と `X.alopex.lock` だけが残ること（§3.3.1。`SingleFileAtRest`）。強制終了と電源断の後は、サイドカーが残ってよく、次の open がそれを正本にすること（§3.3.2）。
- **取り込み。** `IngestReady` の後・commit 記録の前、記録の同期の後・メモリの版に入れる前、版に入れた後・次の Flush の前、Flush の manifest の置き換えの前後、`checkpoint.meta` の置き換えの前後で止め、取り込みが全件かゼロであること（§5.3）。モデルは取り込みを 1 つの遷移として持つので（§13.6）、手順の間の割り込みはこの試験で確かめる。close の後の `X.alopex` で、取り込んだ行が `ingest_ts` で書かれていること（R-MAT）。
- **前提の試験。** 対応する各ファイルシステムで、ファイルの末尾への追記を途中で止めても、それより前のバイトが変わらないこと、rename が電源断の後に古い名前か新しい名前のどちらか一方になること、親ディレクトリの同期で名前の変更が耐久化されること。確かめられない環境は §17 の対象外とする。
- **削除マーカー。** 保持と実際の除去を別の試験にする。出力が 0 件になる場合と、除去したキーが出力の範囲の外にある場合に、計画後・確定前に古い版を含む表が加わる順序を注入し、確定が拒否されること（§5.4）。
- 永続的な保持者を持つ DB を強制終了し、再オープン時に保持者の復元より前に回収が始まらないこと。`gc_safe_point` より古い `hold` と `begin_at` が拒否されること。
- Changefeed の有効なカーソルを保持したまま、変更 → Flush → close → 単体コピー → 再開を行い、カーソル以降の差分が順序とトランザクション境界を保って得られること。差分の回収後に、回収済みの位置からの保持が `ChangelogTruncated` になること。
- **判定の分離。** 次の 3 つを独立に判定する。(1) 応答済みの commit の集合がすべて残る。(2) 結果不明の commit は、全部見えるか全く見えないかのどちらか（取り込みの表と行が食い違わない）。(3) manifest が列挙する表とセクションがすべて読める。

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
- **close の並行。** close が、進行中の Flush・Compaction・Reclaim の終わりを待ってから Flush と §5.2 の close を行い、その後の commit を `Closed` で断ること。ReadView とイテレーターが残っている間は、それらの版の表を消さないこと（§3.4）。
- **取り込みの終わり方。** 取り込みを、commit 記録を `lsm.wal` に書き始める前の競合・中止・失敗（記録が届いていないと分かる場合）で終わらせ、それぞれで `pending_outputs` から外れて出力の表が消してよいものになること。記録を書き始めた後の書き込みや同期の失敗は結果が分からないので、表を消さないこと（R-UNC、上の「結果の分からない取り込み」の試験）。取り込みの応答が版に入れた後にだけ返ること（§5.3）。
- **順序の領域（r6）。** 時刻が逆順に届く 2 つの Range を 1 つの L2 に適用し、後の適用が `OutOfOrderApply` で拒否され、MemTable にも論理差分ログにも入らないこと（§6.4）。
- **依存の位置。** `requires_lsn > flushed_lsn` の Reclaim と GC Compaction の VersionEdit を版の書き手に渡すと、反映せずに Flush を求めること（§5.4）。

### 13.3 破損検出（M1）

M1 の失敗原因は仮説の段階なので、検査の時点が違う 2 つの試験と対照を分ける。`TableMeta.crc` は表のフッター・メタデータ・索引ブロックの CRC で、open（§5.6）と再オープン（§5.2 の open）で検査する。データブロックはブロックごとの CRC を持ち、読むときに検査する。正常な対照で読んだブロックがキャッシュに残ると、破損させた後もディスクを読まずに正常な結果を返せるので、対照と各試験は**独立したコピーを別のプロセスで、ブロックキャッシュを共有せずに**行う。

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
| 表の取り込み（§5.3） | 取り込み 1 回の時間（表の数 1、10、100 と版の大きさを変える）、manifest の置き換え 1 回の書き込みバイト数と同期の回数、同時に走る小さな commit の p99 の遅延 | 大きいほど悪い | 取り込みは 1（1 run 1 回）、小さな commit は 10,000 回 |
| 最初の open（§5.7） | `lsm.wal` のない最初の書き込み用の open の時間と、読むバイト数（footer、SectionIndex、Metadata、表ごとの索引）を分けて記録する（DB の大きさ 10 GB、100 GB、1 TB と表の数を変える。時間と読むバイト数が表の数で決まり、大きさによらないこと） | 大きいほど悪い | 1（1 run 1 回） |
| 旧形式の表の読み取り | `X.alopex` のセクションを読む場合と、Compaction の後の `sst/` の表を読む場合の、点検索と範囲走査（上の行と同じ指標）。セクションの読み取りは、データブロックの CRC32 を読むたびに確かめる費用を含む。R-SST の表ごとの最初の検査の費用は、プロセスの最初の読みと 2 回目以降の読みを分けて記録する（表の大きさと表の数を変える） | 上の行と同じ | 上の行と同じ |
| close と open | close の時間と書くバイト数を、足したセクションの分と、Metadata と SectionIndex の分に分けて記録する（前の close からの変更の量を変える場合と、変更 1 件のまま生きている表の数と表の境界キーの長さを変える場合。セクションの分が変更の量で決まり、Metadata と SectionIndex の分が表の数とキーの長さで決まり、どちらも DB の大きさによらないこと。[comment 4975832929](https://github.com/alopex-db/docs/pull/60#discussion_r4975832929)）、R-A-REWRITE の時間、強制終了の後の open の時間（WAL の長さを変える） | 大きいほど悪い | 1（1 run 1 回） |
| 何も変えない close と `converge()` | 何も変えずに close したときと `converge()` を呼んだときの時間と書くバイト数（0 であること。D6）、変更の後の `converge()` の時間と書くバイト数（close と同じ費用であること） | 大きいほど悪い | 1（1 run 1 回） |
| サイドカーの記録 | manifest の大きさと置き換え 1 回の時間（表の数 10、1,000、100,000）、R-SEQ と R-UNC で増える open の時間（`lsm.wal` の名前の同期 1 回を含む） | 大きいほど悪い | 1（1 run 1 回） |
| 死んだバイト | close を繰り返したときの `X.alopex` の大きさと、生きているセクションの合計の比 | 大きいほど悪い（R-A-REWRITE を自動で選ぶ割合を決める根拠） | 1（1 run 1 回） |

- 状態を分けて測る: 新規作成、移行中、移行後 / cold、warm / 単独、並行負荷あり、長い読み取りの保持あり。
- **反復と集計。** 10 回の run は互いに独立したプロセスで、準備 3 回の後に行う。分位点（p50 / p99）は各 run の中の観測から求め、10 run の値の中央値と、ブートストラップによる 95% 信頼区間を報告する。1 run の観測数が 1,000 未満の用途では p99 を判定に使わない（保留とする）。1 run 1 回の用途は 10 run の中央値と最小・最大だけを報告する。
- **許容幅。** 退行の向きに対して、再実装の中央値が #920 の中央値から 5% 以内、判定に使える p99 は 10% 以内であり、どちらも v0.8.17 より悪くないこと。信頼区間が許容幅の境界をまたぐ場合は合格にも不合格にもせず保留とし、run を増やして測り直す。許容幅を超える用途があれば、その用途の配置（§12）を直すまで #920 をマージしない。

### 13.5 品質ゲート

- 該当モジュールを含むすべての機能構成で、MSRV と最新の安定版 Rust の両方で `cargo clippy -- -D warnings` を通す。

### 13.6 TLA+ による規則の検査

§5.2 の 19 の規則のうち 17 は、設計の段階で TLA+ のモデル FM-STORAGE-003 に書き、TLC で調べた。残る 2 つ（R-REC と R-SST）は記録と表のバイトの検査で、モデルは記録を値として持つので、§13.1 の試験で確かめる。AlopexDB の他のモデルと同じく、alopex リポジトリの `formal/` に置く（[alopex-db/alopex#1021](https://github.com/alopex-db/alopex/pull/1021)、[alopex-db/alopex@27800069](https://github.com/alopex-db/alopex/commit/27800069b37cb34aa4446561ab7ae2b7f8db7d87)）。モデルの遷移と定数には、本書の規則と同じ名前を付けている（§5.9 の表）。

| 台帳 | モデル | 確かめる性質（不変条件） |
|---|---|---|
| [`formal/inventory/FM-STORAGE-003.md`](https://github.com/alopex-db/alopex/blob/27800069b37cb34aa4446561ab7ae2b7f8db7d87/formal/inventory/FM-STORAGE-003.md) | [`formal/tla/storage/SidecarConvergence.tla`](https://github.com/alopex-db/alopex/blob/27800069b37cb34aa4446561ab7ae2b7f8db7d87/formal/tla/storage/SidecarConvergence.tla) | `AckedSurvive`、`RecoverOpens`、`OldNeverWrong`、`NewReadsAtRest`、`UnitCopyAfterClose`、`SingleFileAtRest`、`OldReadsAtRest`、`UniqueRest`、`MonoTs`、`NoDoubleOwn`、`ReturnAfterDurable`（意味は §5.9） |

**モデルが持つもの。**

- 新しい版のプロセス：3 種類の open（`lsm.wal` なし、新しい版の `lsm.wal`、版 2 の `lsm.wal`）、R-FENCE の 2 段、R-MIG の Flush・manifest・`lsm.wal` の置き換え、書き込み（値と削除）、取り込み（表の行は時刻 0、実際の時刻は WAL の記録と manifest）、Flush の 4 段（表、manifest、`checkpoint.meta`、WAL の回収）、Compaction（2 つの表を合わせ、削除はほかに古い値を持ちうる源がないときだけ捨てる。入力の削除は別の遷移）、close の各段（セクション、Metadata と SectionIndex、footer、同期、Drop の収束し直し、`lsm.wal` の削除、親ディレクトリの同期、残りの削除）と R-A-REWRITE の 2 段（書き直し先を manifest に書いてから `X.alopex.tmp` を書いて同期、rename）。
- 採番と所有（r18）：時刻の採番、`checkpoint.meta` と manifest の `flushed_lsn`、各行をどの表か MemTable が持つか。
- commit の受付（r18）：close と `converge()` の各段の間に commit が入る遷移、close の後の commit、何も変わっていない close（`CloseNoop`）。`converge()`（`Conv`）は L を新しい末尾にして運転を続ける（`Rebase`）。何も変わっていない `converge()` は、耐久な manifest がすでに今の末尾を L として記録していれば、`Rebase` に入らず manifest を書かずに戻る（r20、`CloseNoop`）。
- 成功を返す位置（r19）：close は追記なら footer の後の同期（`Sync2`）、書き直しなら rename の後の親ディレクトリの同期（`RwSynced`）の後に、`converge()` は L を書いた manifest の同期の後（`CvRet`）に成功を返す。戻った後の窓を変数 `ret` で持ち、`UnitCopyAfterClose` と `ReturnAfterDurable` がその間を見る。
- 開くときの footer（r18）：サイドカーが記録した L と書き直し先、表のバイトが footer に見える場合（`Forge`）、書き直し先を使った後の L の書き直し（`Rerecord`）。
- 名前（r17）：サイドカーの manifest、`checkpoint.meta`、`lsm.wal` と `X.alopex` の名前について、同じ OS から見える値と媒体の値を別に持つ。rename と unlink は親ディレクトリの同期（`SyncDir`）が成功して耐久になる。電源断は名前を媒体の値に戻し、`X.alopex` の rename が耐久でなければ前の inode と `X.alopex.tmp` が戻りうる。
- 同期の失敗：同期の位置で I/O エラーが起き、書き手が止まる（`ErrStop`、出荷済みの poison）。取り込みの記録の同期の失敗（`IngestFail`、r18）。止まった書き手は何も消さずに終わる（`StopEnd`）。
- v0.8.17：読むこと（出荷済みの 1 行ルールで、WAL の版で拒むか、`sst/` の一覧と WAL を読むか、`X.alopex` を読む）と、版 2 のサイドカーに書いて checkpoint して止まること。
- 始まりの状態 3 つ：v0.8.17 が close した `X.alopex`（`x`）、v0.8.17 が強制終了で残した版 2 のサイドカー（`v2`）、何もない（`fresh`）。
- 強制終了（`MaxKill`）と電源断（`MaxPower`）を別々に数える。電源断は、`X.alopex` の同期していない末尾について、セクション、Metadata と SectionIndex、footer のそれぞれが残るか、途中で切れるか、消えるかのすべての組み合わせを作る。

r17 の定数 `RSync1`（footer の前の同期）は、比べるために残してある。r18、r19、r20 の構成はどれも `"none"`（同期しない）にしている。

**結果。** 固定版の TLC（alopex の CI と同じ v1.7.4、`tla2tools.jar` の SHA-1 `bee4a54f3ee3d4afc347c3240ec2d9e93b075104`）で、`-workers 4` で調べた。どの構成も、時刻 3 まで（始まりの状態の書き込みを含む）、表 4 つ、新しい版の open 3 回まで、v0.8.17 の書き込み 1 回まで、同期の失敗 1 回までで、取り込みと Compaction を含む（`Tiny` は時刻 2、表 3）。`converge()` と、表のバイトが footer に見える場合は、状態が増えるので、キー 1 つの構成に分けた。

| 構成 | 始まり | 障害 | 範囲 | 状態（異なる状態） | 深さ | 時間 | 結果 |
|---|---|---|---|---|---|---|---|
| `SidecarConvergenceKill.cfg` | `x` | 強制終了 2 回 | キー 2 つ | 39,104,699（30,448,080） | 79 | 7 分 17 秒 | 反例なし（全探索） |
| `SidecarConvergencePower.cfg` | `x` | 電源断 2 回 | キー 2 つ | 145,899,565（45,476,004） | — | 15 分 1 秒 | 反例なし（15 分 1 秒で打ち切り。全探索ではない） |
| `SidecarConvergenceKillPower.cfg` | `x` | 強制終了 1 回と電源断 1 回 | キー 2 つ | 144,858,047（50,312,345） | — | 15 分 | 反例なし（15 分で打ち切り。全探索ではない） |
| `SidecarConvergenceV2KillPower.cfg` | `v2` | 強制終了 1 回と電源断 1 回 | キー 2 つ | 143,550,069（50,979,812） | — | 15 分 1 秒 | 反例なし（15 分 1 秒で打ち切り。全探索ではない） |
| `SidecarConvergenceFreshKillPower.cfg` | `fresh` | 強制終了 1 回と電源断 1 回 | キー 2 つ | 120,977,697（58,692,903） | — | 15 分 | 反例なし（15 分で打ち切り。全探索ではない） |
| `SidecarConvergenceConvKillPower.cfg` | `x` | 強制終了 1 回と電源断 1 回 | キー 1 つ、`converge()` あり | 134,404,900（40,078,791） | — | 15 分 1 秒 | 反例なし（15 分 1 秒で打ち切り。全探索ではない） |
| `SidecarConvergenceForgeKillPower.cfg` | `x` | 強制終了 1 回と電源断 1 回 | キー 1 つ、表が footer に見える | 175,758,873（33,685,233） | — | 15 分 | 反例なし（15 分で打ち切り。全探索ではない） |
| `SidecarConvergenceTiny.cfg` | `x` | 強制終了 1 回と電源断 1 回 | キー 1 つ、時刻 2、表 3、`converge()` と footer に見える表の両方 | 114,007,969（43,619,416） | — | 15 分 1 秒 | 反例なし（15 分 1 秒で打ち切り。全探索ではない） |

時間は、この設計の作業環境（4 コア、4 ワーカー）で測った値で、環境によって変わる。8 つの構成のうち、到達できるすべての状態を調べ終えたのは `Kill` だけで、残りの 7 つは 15 分で打ち切った。打ち切った構成が示すのは、調べた範囲に反例がないことだけである。r20 でモデルを変えたのは `converge()` の遷移だけなので、`converge()` を含む `ConvKillPower` と `Tiny` を r20 のモデルで調べ直した。ほかの 6 つは `converge()` を含まず（`Conv` が偽）、r20 で変えた分岐に入らないので、状態の空間は r19 と同じであり、数は r19 のモデルで調べたものである。r17 より状態が大きく増えたのは、r18 で採番、所有、commit の割り込み、記録した footer を足したためである。

規則を 1 つずつ外した構成（`formal/tla/storage/unsafe/SidecarConvergence_<名前>.cfg`、24 個）は、すべてで反例が出た。反例を短くするため、キー 1 つで、反例が出るのに要る障害と機能だけを有効にしている（同期の失敗はどれも 1 回まで。`no_open_dir_sync`、`no_stage`、`prune_rest_early` は時刻 2、表 3）。数は 1 ワーカー（`-workers 1`）で走らせたもので、何度走らせても同じになる。手順の中の「ディレクトリの同期」は `SyncDir` である。

| 外した構成 | 外した規則 | 始まりと障害 | 破れる不変条件 | 異なる状態 | 反例の手順 |
|---|---|---|---|---|---|
| `no_fence` | R-FENCE（版） | `x`、K 1 | `OldNeverWrong` | 28 | open、manifest、`lsm.wal`、強制終了。v0.8.17 がサイドカーだけを読み、v0.8.17 が書いた値が見えない |
| `fence_wal_first` | R-FENCE（manifest が先） | `x`、K 1 | `RecoverOpens` | 21 | open、`lsm.wal` を先に置く、強制終了、open が manifest のないサイドカーを見る |
| `no_init_pos` | R-SEQ（始まりの位置） | `x`、K 1 | `MonoTs` | 44 | open、manifest、`lsm.wal`、強制終了、open：次の時刻が `X.alopex` の応答済みの時刻より前から始まる |
| `no_applied` | R-SEQ（Flush 済みの位置） | `x`、K 1、取り込み | `NoDoubleOwn` | 294 | 書き込み、Flush が manifest を置き換える、`checkpoint.meta` の前に強制終了、open が同じ記録を再生し、同じ行を manifest の表と MemTable の両方に持つ |
| `mig_reads_manifest` | R-MIG | `v2`、K 1 | `AckedSurvive` | 74 | 版 2 の open、manifest、強制終了、v0.8.17 が書いて checkpoint する、open が古い manifest で集合を決め、v0.8.17 の書き込みが見えない |
| `no_manifest` | R-MAN | `fresh`、K 1、Compaction | `NoDoubleOwn` | 130 | 書き込み、Flush が表を書く、強制終了、open が `sst/` の一覧で集合を決め、同じ行を表と WAL の再生の両方に持つ |
| `ckpt_before_manifest` | R-FLUSH（manifest が先） | `x`、K 1 | `AckedSurvive` | 197 | 書き込み、Flush が `checkpoint.meta` を先に進める、強制終了、表は集合になく、WAL も再生されない |
| `reclaim_first` | R-FLUSH（回収が最後） | `x`、K 1 | `AckedSurvive` | 192 | 書き込み、Flush が WAL を先に回収する、強制終了、記録がどこにもない |
| `no_commit_lock` | R-ADMIT | `x`、K 1 | `UnitCopyAfterClose` | 668 | close の索引の途中で書き込みを応答する、footer、同期で close が成功を返す。`X.alopex` にその書き込みがない |
| `loc_by_manifest` | R-A-APPEND | `x`、K 1 | `UniqueRest` | 37,147 | 書き込み、Flush、close が R-A-REWRITE、rename の後に強制終了、open、close が `X.alopex` にある表をもう一度足し、footer が同じ表を 2 回列挙する |
| `adopt_end_footer` | R-A-OPEN（記録した位置だけ） | `x`、K 1、表が footer に見える | `RecoverOpens` | 2,395 | 書き込み、Flush、close が表を足したところで強制終了、open が表のバイトを footer として使い、開けない |
| `no_rerecord` | R-A-OPEN（耐久にしてから L を書き直す） | `x`、K 2 | `RecoverOpens` | 45,504 | 書き込み、Flush、close が R-A-REWRITE、rename の後に強制終了、open が L を書き直さない、close が索引まで書いて強制終了、open：L の footer が書き直した後のファイルにない |
| `converge_mark_only` | R-CONV | `x`、障害なし、`converge()` | `UnitCopyAfterClose` | 27 | 書き込み、`converge()` が印だけを付けて戻る。`X.alopex` に応答済みの書き込みがない |
| `return_early` | R-PRUNE の 1 回目と R-CONV（成功を返す位置） | `x`、障害なし、`converge()` | `ReturnAfterDurable` | 103 | close が R-A-REWRITE で `X.alopex.tmp` を書いて rename し、親ディレクトリの同期の前に成功を返す。`X.alopex` の名前がまだ耐久でない（r18 のモデルの順） |
| `prune_before_sync` | R-PRUNE（同期してから `lsm.wal` を消す） | `x`、P 1 | `NewReadsAtRest` | 1,313 | close が footer の後の同期を待たずに `lsm.wal` を消し、ディレクトリを同期する、電源断で footer が消え、新しい版が `X.alopex` だけでは開けない |
| `prune_rest_early` | R-PRUNE（`lsm.wal` の削除が耐久になってから残りを消す） | `x`、P 1 | `RecoverOpens` | 232 | close（何も変わっていない）、`lsm.wal` を消す、同期の前に残りを消す、電源断で `lsm.wal` の削除だけが戻る、open が manifest のない `lsm.wal` を見る |
| `drop_not_current` | R-PRUNE（最新のときだけ消す） | `x`、障害なし | `OldNeverWrong` | 164 | close（何も変わっていない）、書き込みを応答、Drop が収束し直さずにサイドカーを消す。v0.8.17 が `X.alopex` を読み、応答済みの書き込みが見えない |
| `no_open_dir_sync` | R-PUB（open が見た名前を耐久にする） | `x`、K 1、P 1 | `OldNeverWrong` | 143 | open、manifest（ディレクトリの同期）、`lsm.wal`（同期せず）、強制終了、open（同期せず）、書き込みを応答、電源断で `lsm.wal` の名前が消える。v0.8.17 が `X.alopex` を読み、応答済みの書き込みが見えない |
| `delete_inputs_early` | R-PUB（入力は manifest が耐久になってから消す） | `x`、P 1、Compaction | `RecoverOpens` | 3,717 | 書き込み、Flush、Compaction が manifest を置き換え、同期の前に入力を消す、電源断で前の manifest に戻る、open：前の manifest が消えた表を指す |
| `delete_uncertain` | R-UNC（表を残す） | `x`、障害なし、取り込み | `RecoverOpens` | 75 | 取り込みの記録の同期が失敗して止まり、表を消す、open が記録を再生し、表がなくて開けない |
| `decide_before_sync` | R-UNC（`lsm.wal` が耐久になってから決める） | `x`、P 1、取り込み | `AckedSurvive` | 340 | 取り込みの記録の同期が失敗して止まる、open が記録を再生して確定とする、`lsm.wal` の名前の同期の前に電源断、open：確定とした取り込みがない |
| `no_stage` | R-STAGE | `x`、K 1 | `SingleFileAtRest` | 1,092 | close が `X.alopex.tmp` を書く、強制終了、open、close（何も変わっていない）、Drop がサイドカーを消す。`X.alopex.tmp` が残る |
| `wal_format_new` | R-VER | `x`、障害なし | `OldReadsAtRest` | 407 | open、close が追記の Metadata に新しい WAL の版を書き、Drop がサイドカーを消す、v0.8.17 が `X.alopex` を拒む |
| `no_materialize` | R-MAT | `x`、障害なし、取り込み | `UnitCopyAfterClose` | 1,928 | 取り込み、Flush、close が R-A-REWRITE で取り込みの表のバイトを写し、名前の同期の後に成功を返す。`X.alopex` だけを読むと行の時刻が 0 で、応答済みの時刻と合わない |

**r20 で直したこと。** r19 のモデルでは、何も変わっていない `converge()` が `Rebase` に入り、L が同じでも manifest を置き換えていた。データの欠落にはならないが、R-CONV の「何も書かない」と違う。r20 では、`CloseNoop` で、耐久な manifest がすでに今の末尾を L として記録し、書き直しの途中でなければ（`CvSettled`）、`Rebase` に入らずその場で成功を返す。この遷移に届くことは、9 状態の行動（open、R-FENCE、`CvBegin`、`CloseNoop`）で確かめた。モデルは書いたバイト数を持たないので、0 バイトであることは §13.4 で測る。

**r18 のモデルで再現したこと（r19）。** r18 の再レビューのモデルの High（成功を返す位置）は、直す前に r18 のモデルに `ReturnAfterDurable` を足して反例を出した。書き直しの close が rename の直後に成功を返す手順（80 状態：open、R-FENCE、close、`RwTmp`、`SyncDir`、`RwRename`）と、`converge()` が L を記録する前に戻る手順（158 状態：open、R-FENCE、`CvBegin`、追記、`Sync2`）である。直した後の構成では反例が出ず、r18 の順に戻す構成 `return_early` が反例を出す（上の表）。どちらの手順でも、反例の状態までほかの不変条件（`AckedSurvive`、`UnitCopyAfterClose` ほか）は成り立っていた。欠けていたのは、設計が成功を返す前に課した順序である。

**r17 の規則で再現したこと（r18）。** r15 のレビューの残り 12 件のうちモデルで確かめられる 7 件（§11.5）は、規則を直す前に、採番、所有、commit の割り込み、表が footer に見える場合、取り込みの同期の失敗を足したモデルで、r18 で足した規則を外した（r17 の規則のままの）構成として反例を出した。`adopt_end_footer` が末尾の footer の採用（comment 4975832850）、`no_rerecord` と `loc_by_manifest` が書き直しの後の位置（comment 4975832790）、`no_init_pos` と `no_applied` が採番と所有（comment 4975832885、4975832825）、`converge_mark_only`、`no_commit_lock`、`drop_not_current` が commit の受付（comment 4975832858、4975832910）、`delete_uncertain` が結果の分からない取り込み（comment 4975832895）である。広げたモデルでは、r18 の最初の規則にも穴が見つかった（`decide_before_sync`、§0.5）。規則を入れた構成では反例が出ない（上の結果の表）。r17 で使った `sync_before_index`、`no_sync_before_footer`（R-A-SYNC1）、`no_base_fallback`、`no_open_sync`（末尾の footer を使ってから L に戻る、使った footer を同期してから L にする）は、r18 が末尾の footer を使わないので外した。

**r16 の規則で再現したこと（r17）。** r15 のレビューの原因 A の 4 件（§11.4）は、規則を直す前に、名前の耐久化、同期の失敗、`X.alopex.tmp` を足したモデルで、r17 で足した規則を外した（r16 の規則のままの）構成として反例を出した。`no_open_dir_sync` と `delete_inputs_early`（comment 4975832863）、`prune_before_sync`（comment 4975832870）、`no_stage`（comment 4975832878）、`prune_rest_early`（comment 4975832918）である。

**r15 のモデルで再現したこと（r16）。** r16 の規則を決める前に、r15 のモデル（alopex の `840b61f1`）で、(1) R-A-REWRITE の後に開き直した close が同じ表を 2 回列挙する反例（9,752 状態）、(2) 強制終了で残った末尾の footer を同期せずに L として記録し、電源断で開けない反例（方式 (a) で 649 状態、方式 (b) で 4,425 状態）、(3) セクションの後だけ同期すると電源断で SectionIndex が切れる反例（232 状態）を出した。(1) は r18 でも `loc_by_manifest` が確かめる。(2) と (3) は、r18 が `lsm.wal` のある間に末尾の footer を使わないので、起きる場所がなくなった。

**モデルにないもの。** 次はモデルの外で、§13.1 の試験か、実装の段階のモデルの拡張で扱う。

- R-REC と R-SST。モデルは manifest と表を値として持ち、バイトの破損を持たない。
- 表の番号の再利用。モデルは番号を使い回さない。前のサイドカーの `sst/` に残った表と同じ番号を新しい表に付けないことは、実装で確かめる（§13.1）。
- 取り込みの中の割り込み。モデルの取り込みは、表の同期と commit 記録の同期を 1 つの遷移で行う。§5.3 の手順 1〜5 の間の割り込みは §13.1 で試す。
- 並行する Flush と commit。モデルの Flush は、始めてから終わるまで commit を受け付けない。
- ディレクトリの中の細かさ。`sst/` の表の作成と削除は書いた遷移で耐久になるものとし、`sst/` 自身のディレクトリの同期は持たない。名前の公開はまとめて 1 回の `SyncDir` で耐久になり、その一部だけが残る場合は持たない。
- 2 回以上の同期の失敗、失敗の後に書き手を続けること（出荷済みの poison は続けない）。
- `X.alopex.tmp` が別名や通常でないファイルである場合。R-STAGE はそれを消さずに open を失敗させる（§3.5）。
- 削除と `NoResurrection` を別の性質として持つこと。削除は書き込みに含み、`AckedSurvive` が戻った値を見つける。
- WAL の大きさで早めに収束する引き金。
- 記録の中のバイトの切れ方と、footer の位置の揃え方。表のバイトが footer に見えることは `Forge` として持つ。
- 媒体の故障、成功を返して耐久化しない同期。
- 運転中のキャッシュと用途別の配置。
- ロック（変えない。[single-process-lock](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/single-process-lock.md)）、複数の書き手、活性。
- v0.8.6 の印と、v0.8.7 以前の DB。
- 範囲の小ささ。キー 2 つ（`converge()` と footer に見える表はキー 1 つ）、時刻 3 まで、表 4 つ、open 3 回、強制終了と電源断は合わせて 2 回まで、同期の失敗は 1 回まで。

**実行。** alopex の `formal/tla/storage` で、各構成について `java -XX:+UseParallelGC -cp tla2tools.jar tlc2.TLC -workers 4 -config <cfg> SidecarConvergence.tla` を実行する（台帳の Verification の行）。外した構成は `-workers 1` で実行する。結果の記録は [`formal/evidence/FM-STORAGE-003_20261219_r20_summary.md`](https://github.com/alopex-db/alopex/blob/27800069b37cb34aa4446561ab7ae2b7f8db7d87/formal/evidence/FM-STORAGE-003_20261219_r20_summary.md) にある。

### 13.7 論理層と版の書き手の最悪の割り込み手順

r9 までの §13.6 のうち、r15 以降も同じ規則で成り立つものを、番号を変えずに残す（番号はレビューのスレッドが参照している）。ファイルの中の手順と開く手順の割り込み（W1、W2、W11〜W34）は、r15 で L1 を出荷済みの手順に戻したので削除した。L1 の強制終了と電源断の割り込みは §13.6 のモデルが調べる。

**W3 削除マーカー（High）**

(a) 保持:

1. MemTable M1 に `k@30`、M2 に削除マーカー `k@50` がある（M1 が古い）。
2. 作られた順の導入の規則で、M1 の Flush（表 U）が導入されるまで、M2 の Flush（表 T）は導入されない（§5.4 手順 2）。
3. Compaction の計画（基準の版 20）は入力 {T}。入力以外の U が `k` を含むので、削除マーカーは残す（§5.5 条件 2）。
4. 並行して U を含む Compaction が V を出力し、版 21 として導入する。
5. 手順 3 の Compaction はマーカーを残し、何も除去していないので、§5.4 手順 2 の 3 条件の検査を行わずに確定する。V が `k@30` を持っていても、マーカー `k@50` が出力に残るので `k` は復活しない。試験の判定条件は「削除済みの値が、保持すべきどの read_ts でも見えないこと」とする。

(b) 実際の除去:

1. 最下層の Compaction の入力が {T, U}。`gc_safe_point = 60 > 50`。
2. 古い版の源を列挙する。版の他の表に `k` を含み `smallest_ts <= 50` のものはない。MemTable は作られた順に M1 が先に導入済み。取り込んだ表は削除マーカーを含まず、`ingest_ts` はそれを確定した commit の時刻なので、`k@50` より前に確定した取り込みは版に入っていて入力の重なり検査の対象になる。WAL の再生は `commit_lsn(k@30) < commit_lsn(k@50) <= flushed_lsn` なので `k@30` を戻さない。
3. したがってマーカーと `k@30` を除去してよい。反映の前の再検査（§5.4 手順 2）は、この列挙が漏れた場合の安全装置で、正常なら拒否しない。

(c) 取り込みの削除マーカー: 削除マーカーを含む表の取り込みは §5.3 手順 3 の `IngestReady` で拒否されるので、取り込みが「古い版より先にマーカーを置く」源になることはない。

**W4 Changefeed の再開と回収後の保持（High）**

1. カーソルが 100 で、保持者として 100 を宣言している（永続）。
2. B（110）と C（120）の差分が commit と同じ確定点で `__changelog__/` に書かれる。
3. Flush・WAL の回収・close の後、`X.alopex` を別の場所に写して開く。保持者を復元してから回収が始まるので、100 より新しい差分は残る。カーソル 100 から B と C が得られる。
4. 保持者が 150 まで進み、`authorize_changelog_gc` が 150 未満の差分を削除し、同じ commit で `changelog_gc_floor = 150` にする。
5. 別の Changefeed が `hold(Changefeed, 100)` を呼ぶ。比較と登録は手順 4 と同じロックで直列化されているので、`ChangelogTruncated { available_from: 150 }` を返す。所有者は 100〜150 を gap として購読者に明示する。手順 4 の前に登録できていれば、回収は 100 で止まる。

**W5 保持の解除と回復の順序（High / Medium）**

1. 分散 txn D が prepare 済みで、時刻 200 を保持している。保持の上限を超えても、D は期限では外れない。
2. 調停者が abort を永続化した後にだけ `release(D, TxnResolved)` が通る。
3. 強制終了して再オープンする。回復（§5.2 の open）で WAL を再生した後に、D の保持者と `gc_safe_point` を KV から復元してから、回収を始める。`sst/` の表を消すかどうか（§3.4）は物理の版だけで決まり、論理の保持とは関係しない。順序はこの 1 か所にしか書かれていない。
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

1. commit 100 が `lsm.wal` に同期され、MemTable への適用の途中で失敗する。`applied_lsn` は 99 のまま。L2 は停止状態になり、`visible_ts` も進まないので、読み手は commit 100 の一部を見ない（`commit_ts <= read_ts` が偽）。
2. 並行して古い immutable MemTable の Flush が反映（§5.4 手順 2）に達する。版の書き手は L2 が停止状態なので版を変えない。停止状態の前に反映を終えていた Flush は `flushed_lsn <= 99` である。
3. close は停止状態を見て、再オープンと同じ回復（WAL の再生）で commit 100 を完全に適用してから、`X.alopex` に書く（§5.2 のエラーで止まった後の close）。
4. close の前に強制終了すれば、再オープンが `lsm.wal` の 99 より後を再生し、commit 100 を完全に適用する（§5.2 の open）。

## 14. 決定事項

| # | 論点 | 決定 | 理由 |
|---|---|---|---|
| 1 | 確定点 | 論理変更は `lsm.wal` の commit 記録の同期（出荷済み）。`X.alopex` への物理変更は R-PRUNE の `lsm.wal` の削除とディレクトリの同期。物理変更は論理内容を変えない | 出荷済みの 1 行ルールがそのまま確定点を決める（D7）。r1 は両方が可視性を決めており、取り込みや索引の途中状態が見えた |
| 2 | 版の永続化 | 運転中はサイドカーの manifest（R-REC の並び、一時ファイルから置き換え）と `checkpoint.meta`。close の後は `X.alopex` の Metadata セクション（出荷済み） | 置き換え方は出荷済みの `checkpoint.meta`（`save_checkpoint_meta`）と同じ。RocksDB の MANIFEST と同じく、生きている表の集合をディレクトリの一覧ではなく記録で決める（B1、B3） |
| 3 | 単一ファイルと運転中の形 | プロセスの終了後（close、エラーで止まった後の close）は `X.alopex` と `X.alopex.lock` だけ。運転中と強制終了・電源断の後はサイドカーがあってよく、それが正本 | 依頼者の要件（2026-12-16）と出荷済みの方式（[single-file-convergence L16](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/single-file-convergence.md#L16)）。r13 の「どう終わっても `X.alopex` だけ」は依頼者の指摘（2026-12-18）で取り下げた |
| 4 | 行配置の移行方式 | 新しい物理 ID + 段階をスキーマ世代として commit + バックフィル + `gc_safe_point` 後の回収 | TiDB の物理 ID と DDL reorg、F1 の中間状態と同じ。同じ物理キー空間での付け替えは旧世代の読み手と衝突する |
| 5 | スキーマ世代の検証 | 表ごとの世代キーを、依存した表について読み取り集合に入れる | 検証と commit が同じ直列化区間になり、0 件更新も検証できる。別の検証フックを持たずに済む |
| 6 | 保持 | `RetentionRegistry` に保持者を登録し、L2 が保持の対象ごとの下限（`mvcc_floor`、`changelog_floor`）と `gc_safe_point` を一か所で計算する | v0.9 の Changefeed、分散トランザクション、Range 複製が同じ仕組みに載る。読み手がいないときに下限が現在時刻まで進んで履歴を失うことがない |
| 7 | 書き込みの入口 | L1 の書き込みはすべて `StorageFile` を通す（§5.8） | 本番と故障注入で同じコードを通せる。RocksDB の FaultInjectionTestFS、Pebble の errorfs と同じ |
| 8 | 互換の対象 | 公開版（v0.8.17 以前）の形式だけ。#920 の未公開ブランチが書いた `int_pk` / `int_pk_migrating` は対象外 | 互換の約束は公開版で保存したデータに対するもの。未公開ブランチの形式を残すと、旧配置と同じ物理キー空間での付け替えが再び必要になる |
| 9 | カタログ解決のコスト | 世代をキーにした共有キャッシュ + `SchemaSnapshot` は表ごとに初回だけ解決 | キャッシュに当たれば追加コストは世代の比較 1 回、という見込みは仮説で、§13.4 の三者比較で確認する |
| 10 | 同期 API と移行 | 移行と保守は背景ワーカー。同期 API は時間枠でバッチを実行しない | 1 回の同期 I/O で枠を超えうるため、枠では最大時間を保証できない |
| 11 | 消してよい時 | `sst/` の表は、メモリの版、読み手の版、`pending_outputs`、同期済みの manifest、再生されうる WAL の `FileIngest` のどれも参照しないときだけ消す。`X.alopex` の中の死んだセクションは消さず、R-A-REWRITE で回収する | 生きているものを消さない（§3.4）。`X.alopex` の中を書き換えないので、旧版も新しい版も前の footer を読める |
| 12 | 開く手順 | 出荷済みの 1 行ルールとロック。`lsm.wal` がなければ R-FENCE、あれば R-A-OPEN | 開く手順を自分で組み立てない。r13 の O1〜O10 は取り下げた |
| 13 | 差分の履歴 | 論理差分ログを commit と同じ確定点で KV に書き、Changefeed の保持者で回収を止める | `lsm.wal` に依存すると、WAL の回収で再開に必要な履歴が失われる。KV にあれば表に入り、close で `X.alopex` に入る |
| 14 | 保持の解除 | 保持者の種別ごとに解除できる者と証拠を決め、`gc_safe_point` は永続化して単調にする | Changefeed の gap と、分散 txn の解決は意味が違う。下限が過去に戻ると回収済みの版を読もうとする |
| 15 | 可視性の公開 | `commit_ts <= read_ts`、`visible_ts` は適用の後に進め、結果不明なら停止して再生で揃える | 同期後の適用失敗で部分状態を見せないため |
| 16 | 規則の数 | L1 は出荷済みの手順に 19 の規則（§5.2）を足すだけで決める。各規則に手本を書く。r15 の 7 つに足した 5 つ（R-MIG、R-MAN、R-FLUSH、R-VER、R-MAT）、r17 で足した R-PUB と R-STAGE、r18 で足した R-SEQ、R-ADMIT、R-CONV、R-UNC、R-REC、R-SST は、どれも出荷済みのコードか固定したコミットの参考実装の手順である。r18 で R-A-SYNC1 を外した | r1〜r14 の指摘は、自分で組み立てた手順から出ていた。手本のない規則を作らない（design-grounded-in-reality） |
| 17 | 単体で渡せる境界 | 単体で渡せるのは、どのプロセスも開いていない間の `X.alopex` だけ。書き込み用に開いている間に写したものは対応しない | 出荷済みと同じ。開いている間は正本がサイドカーにある |
| 18 | 死んだバイトの回収 | close の追記は前のセクションを書き換えないので、死んだバイトが `X.alopex` に溜まる。回収は R-A-REWRITE（出荷済みの全体の収束）で、`converge()` か、実装の段階で決める割合の引き金で選ぶ | CouchDB の compaction、btree.c の `btree_compact` と同じ。いつ選ぶかは計測で決める（§13.4） |
| 19 | 版の書き手（§5.4） | 版を変える操作は 1 つの書き手が 1 つずつ、直前の版に対して前提を検証してから反映する。ロック順は「commit の直列化区間 → 版の書き手」だけ | Pebble の `logLock`、RocksDB の `LogAndApply` の書き手の列と同じ。r6 までの入場券と収束の順序は、手順ごと削除した |
| 20 | 依存の前の耐久化 | 記録を根拠に別の永続状態を変える前に、その記録を耐久化する。`lsm.wal` を消す前に `X.alopex` 全体を同期する（R-PRUNE）。書き直し先を manifest に書いて耐久にしてから rename し、書き直し先を使った open は `X.alopex` とその名前を耐久にしてから L を書き直す（R-A-REWRITE、R-A-OPEN）。Flush は表、manifest（集合と `flushed_lsn`）、`checkpoint.meta`、WAL の回収の順（R-FLUSH、R-SEQ）。サイドカーを作るときは manifest、その後に `lsm.wal`（R-FENCE）。名前で公開したものは、親ディレクトリを同期するまで頼らない（R-PUB）。再生した記録は `lsm.wal` の名前を耐久にしてから確定とする（R-UNC）。`lsm.wal` の削除を同期してから残りを消す（R-PRUNE） | CouchDB の `commit_data`、btree.c の 2 回の同期、SQLite の checkpoint の前の WAL の同期、RocksDB の open の順、出荷済みの checkpoint の順。外した構成がそれぞれ反例を出す（§13.6）。r17 の R-A-SYNC1（footer の前の同期）は、r18 が `lsm.wal` のある間に末尾の footer を使わないので要らなくなった（§0.5） |
| 21 | 規則の検証 | 19 の規則のうち 17 を同じ名前で TLA+ に書き、3 つの始まりの状態（`x`、`v2`、`fresh`）で、強制終了だけ・電源断だけ・両方の構成を、同期の失敗を 1 回まで含めて TLC で探索する。`converge()` と、表のバイトが footer に見える場合は別の構成にする。規則を 1 つずつ外した 24 の構成で反例を確かめる（§13.6）。R-REC と R-SST はバイトの検査なので §13.1 の試験で確かめる。レビューで見つかった設計の穴は、直す前に前の規則のモデルで反例として再現する | AlopexDB の検証の進め方（並行と障害からの回復は TLA+、反例はコードの前にモデルへ）。r11〜r13 のモデルは取り下げ、r15 で比べた方式 (b) は r16 でモデルから外した |
| 22 | v0.9 の範囲 | Changefeed は保持の契約と論理差分ログの境界だけ、follower read は `begin_at` の照合の契約だけを本書の範囲にする（§17） | 検証すべき範囲を、v0.9 で実装するものに絞る |
| 23 | 由来の識別 | 出荷済みのとおり、どちらが正本かは `lsm.wal` の有無だけで決める。r13 の `db_uuid` と `epoch` は使わない | 名前を比べる手順をなくしたので、識別がいらない |
| 24 | 版の自己完結 | manifest と `X.alopex` の Metadata は、それだけで生きている表の集合を決める全量を持つ。論理状態に依存する物理変更は、依存する位置を反映の前の検査（`requires_lsn`）にする | 出荷済みの `LsmManifest` も全量を持つ。差分の記録をつなぐ手順を持たない |
| 25 | 失敗の扱い | 書き込みや同期が失敗した操作は、結果を不明として writer か版の書き手を止め、再オープンかエラーの後の close の回復で決める。運転中に元に戻す手順は持たない。名前の同期が失敗したときは、外したものも新しいものも消さない（§5.8） | 出荷済みの停止の規則（[release/v0.8.17 L210–L211](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/release/v0.8.17.md#L210-L211)） |
| 26 | 順序の領域（§6.4） | 1 つの L2 は 1 つの順序の領域で、時刻が戻る適用は `OutOfOrderApply` で拒否する。複数の Range の同居は v0.9 では実現せず、満たすべき 3 つの契約だけを定める | 同居の実現には、領域ごとの単調性、FIFO、安全な上限を一度に設計する必要があり、v0.9 の基盤の範囲を超える（alopex-db/alopex#440） |
| 27 | ロック | 出荷済みのまま（`X.alopex.lock` のカーネルロック、ロックファイルは消さない） | [single-process-lock D8 L134–L137](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/single-process-lock.md#L134-L137)。r13 で消すことにしたのは誤りで、取り消した |
| 28 | 旧形式の扱い | v0.8.8〜v0.8.17 の `X.alopex` は新しい形式そのもので、展開せずにその場で開く。v0.8.x のサイドカーは出荷済みの回復の後に `lsm.wal` を置き換える（§5.7） | 新しい保存形式を作らない。最初の open の時間がデータ量に比例しない（§13.4） |
| 29 | 書き込みの置き場 | 方式 (a)：変わった分を `X.alopex` の末尾に足し、footer を足す。方式 (b)（空きブロックと 2 つのヘッダー）は比べて採らない（§3.6.3） | (a) は保存形式を変えず、close の後に旧版が読める。r15 の比較では、要る規則は (a) が 4 つ、(b) が 5 つで、どちらもモデルで反例がなかった。r16 で見つかった footer の耐久化の穴は (b) にも同じ原因であり、(a) を変える理由にならない |
| 30 | footer の選び方 | `lsm.wal` がある open は、サイドカーが記録した位置の footer だけを使う。`X.alopex` がちょうど記録した書き直し先なら、その footer。そうでなければ manifest の L で終わる footer。末尾の 64 バイトは見ず、後ろ向きにも探さない。記録した footer が使えなければ失敗する。`lsm.wal` がない open は、出荷済みのとおり末尾の footer を使う（それは R-PRUNE の全体の同期の後のものだけである） | SQLite の WAL は salt がヘッダーと合わない frame を使わず、回復は commit の frame が持つ DB の大きさだけを使う。表のバイト列が footer に見えうるので（`adopt_end_footer`）、記録した位置しか使わない（§0.5、§13.6） |
| 31 | 取り込んだ表の扱い | 表を `sst/` に同期してから commit 記録を書き、manifest の集合に入れるのは次の Flush。commit 記録が再生されうる間は表を守る（§5.3） | r12 で確かめた commit の順の性質を、置き場だけ変えて引き継ぐ。r16 で FM-STORAGE-003 に取り込みを入れた（`IngestCommit`）。close は行を `ingest_ts` で書き直して `X.alopex` に入れる（R-MAT） |
| 32 | 層の外への約束 | 制御された終わり方（close、エラーで止まった後の close）では `X.alopex` と `X.alopex.lock` だけ。強制終了・電源断・媒体の故障では、何が壊れうるか、どう検出するか、どこまで戻るかを書き、壊れないとは約束しない（§3.3） | 依頼者の指摘（2026-12-17、2026-12-18） |
| 33 | 集合と置き場 | 生きている表の集合は manifest だけが決める（R-MAN）。表が `X.alopex` と `sst/` のどちらにあるかは、基準の footer だけが決める（R-A-APPEND） | 1 つの事実に持ち主は 1 つ。r15 は置き場を manifest にも持たせ、R-A-REWRITE の後に食い違って、同じ表が footer に 2 回載った（§0.3） |
| 34 | 旧版が close の後に読む値 | close が書く Metadata の `wal_format_version` は出荷済みの値（R-VER）。取り込んだ表は実際の時刻で書き直す（R-MAT） | v0.8.17 の rehydrate はこの値で拒む。旧版の reader は `ingest_ts` を知らない |
| 35 | v0.8.x が残したサイドカー | manifest を読まず、出荷済みの回復で開き、Flush、manifest、`lsm.wal` の置き換えの順で新しい版にする。次の close は R-A-REWRITE（R-MIG） | 置き換えの途中の強制終了の後に v0.8.17 が書いた値を失わない。#682 の WAL v2 → v3 の手順 |
| 36 | close の契約 | close の成功は「`X.alopex` が完成し、中身と名前が耐久」までとする。close と `converge()` は始まりから戻るまで commit を受け付けない（R-ADMIT）。サイドカーの削除は Drop の後始末で、close の後に commit があれば Drop が収束し直してから消す。失敗しても記録するだけで close の戻り値を変えず、サイドカーが正本のまま残る。`converge()` は出荷済みの約束どおり、戻ったときの `X.alopex` だけで応答済みの commit がすべて読める（R-CONV） | 出荷済みの close は `converge()` で（[mod.rs L1157–L1168](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/mod.rs#L1157-L1168)）、`converge()` は `commit_lock` を持ち（[L1043–L1047](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/mod.rs#L1043-L1047)）、削除は Drop だけが行い、最新でなければ収束し直し、失敗を記録するだけである（[L2142–L2175](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/mod.rs#L2142-L2175)）。SQLite も WAL の削除を close の結果に含めない（[wal.c L2595–L2665](https://github.com/sqlite/sqlite/blob/b0bd9841a570a7548fe027cecb06ade67664dafd/src/wal.c#L2595-L2665)） |
| 37 | 名前の公開 | 名前で公開したものは、公開前、公開したが耐久か分からない、耐久の 3 つの状態を持つ。open は見た名前を耐久にしてから commit を受け付け、置き換えで外したものは新しい名前が耐久になってから消し、同期が失敗したらどちらも消さない（R-PUB）。中断した書き直しの `X.alopex.tmp` は次の open が消す（R-STAGE） | RocksDB の回復と MANIFEST の失敗の扱い（[db_impl_open.cc L2855](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl_open.cc#L2855)、[version_set.cc L6750–L6760](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/version_set.cc#L6750-L6760)）、出荷済みのステージングの照合（[wal-overflow-format L454–L477](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/wal-overflow-format.md#L454-L477)） |
| 38 | 採番と所有の位置 | `X.alopex` から作るサイドカーは、`checkpoint.meta` と `flushed_lsn` を footer の `wal_sequence_number` から始める。Flush は集合と `flushed_lsn` を同じ manifest の置き換えで書き、回復はその大きい方より後だけを再生する（R-SEQ）。単一ノードでは `commit_ts` = `commit_lsn` | 出荷済みの rehydrate（D5）と回復（[mod.rs L665–L712](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/mod.rs#L665-L712)）に `flushed_lsn` を足したもの。RocksDB の Flush の MANIFEST の記録と同じ（§0.5） |
| 39 | 結果の分からない取り込み | 記録の同期が失敗したら、表を消さずに writer を止める。回復が記録を再生し、`lsm.wal` の名前を耐久にしてから確定を決める（R-UNC） | 出荷済みの overflow の停止（wal-overflow-format L57–L63）、RocksDB の open の順 |
| 40 | 記録のバイト | manifest は版、長さ、CRC32 を持つ（R-REC。版と CRC の検査は `checkpoint.meta`、長さは WAL の 1 件の枠から写す）。`lsm.wal` は版 4、commit 記録は種類 4（R-VER、§6.1）。表は初めて枝刈りに使う前に、バイトの外の期待値で 1 度確かめる（R-SST） | 出荷済みの `checkpoint.meta`、WAL の 1 件の枠、WAL の版と種類の検査、コンテナの reader の `SectionEntry.checksum` の検査。新しい形式を作らない |

## 15. 参考実装

| 本書の要素 | 参考実装 |
|---|---|
| サイドカー、収束、1 行ルール、コンテナの形式、close と Drop の順、旧形式の互換表 | AlopexDB の出荷済みの方式（[`docs/single-file-convergence.md`](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/single-file-convergence.md)、v0.8.8〜v0.8.17） |
| ロック | AlopexDB の出荷済みの方式（[`docs/single-process-lock.md`](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/single-process-lock.md)） |
| 版で旧版を締め出すこと、各クラッシュ点の扱い、結果の分からない書き込みの後の停止 | AlopexDB の出荷済みの方針（[`docs/wal-overflow-format.md` L155–L159](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/wal-overflow-format.md#L155-L159)、[`docs/release/v0.8.17.md` L210–L211](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/release/v0.8.17.md#L210-L211)） |
| 変わった分をファイルの末尾に足し、末尾にヘッダーを書き、その後に 1 回同期すること（R-A-APPEND、R-A-FOOT。手本はヘッダーの前と後で同期するが、本書は r18 で前の同期を外した）。写して rename する回収 | CouchDB（[`couch_file.erl` `write_header` L400–L405](https://github.com/apache/couchdb/blob/40afbcfc7273f8dc47f8ef6d3394f377b9d0b629/src/couch/src/couch_file.erl#L400-L405)、[`find_header` L682–L712](https://github.com/apache/couchdb/blob/40afbcfc7273f8dc47f8ef6d3394f377b9d0b629/src/couch/src/couch_file.erl#L682-L712)、[ブロックの先頭のバイト L814–L821](https://github.com/apache/couchdb/blob/40afbcfc7273f8dc47f8ef6d3394f377b9d0b629/src/couch/src/couch_file.erl#L814-L821)、[`couch_bt_engine.erl` `commit_data` L560–L580](https://github.com/apache/couchdb/blob/40afbcfc7273f8dc47f8ef6d3394f377b9d0b629/src/couch/src/couch_bt_engine.erl#L560-L580)、[compaction L1197–L1208](https://github.com/apache/couchdb/blob/40afbcfc7273f8dc47f8ef6d3394f377b9d0b629/src/couch/src/couch_bt_engine.erl#L1197-L1208)）、OpenBSD の btree.c（[`O_APPEND` L1088–L1090](https://github.com/openbsd/src/blob/1a16f8d7885b44952ceb5cb4e84b28edb55fa203/usr.sbin/ldapd/btree.c#L1088-L1090)、[同期・ヘッダー・同期 L822–L824](https://github.com/openbsd/src/blob/1a16f8d7885b44952ceb5cb4e84b28edb55fa203/usr.sbin/ldapd/btree.c#L822-L824)、[`btree_read_meta` L1001–L1077](https://github.com/openbsd/src/blob/1a16f8d7885b44952ceb5cb4e84b28edb55fa203/usr.sbin/ldapd/btree.c#L1001-L1077)、[`btree_compact` L3058–L3108](https://github.com/openbsd/src/blob/1a16f8d7885b44952ceb5cb4e84b28edb55fa203/usr.sbin/ldapd/btree.c#L3058-L3108)） |
| 戻るべき長さを別の記録が持つこと、記録と合わないものを使わないこと（R-A-OPEN の L と書き直し先） | SQLite の WAL（[commit の frame の `nTruncate` L1004–L1012](https://github.com/sqlite/sqlite/blob/b0bd9841a570a7548fe027cecb06ade67664dafd/src/wal.c#L1004-L1012)、[salt の照合 L1032–L1047](https://github.com/sqlite/sqlite/blob/b0bd9841a570a7548fe027cecb06ade67664dafd/src/wal.c#L1032-L1047)、[回復 L1543–L1556](https://github.com/sqlite/sqlite/blob/b0bd9841a570a7548fe027cecb06ade67664dafd/src/wal.c#L1543-L1556)） |
| 比べた方式 (b)：空きブロックと 2 つのヘッダー（r15 で比べた。r16 でモデルから外した） | DuckDB（[L730–L731](https://github.com/duckdb/duckdb/blob/91843abe6b86244aefe63c4820602215a456c309/src/storage/single_file_block_manager.cpp#L730-L731)、[`MarkBlockAsModified` L1011–L1048](https://github.com/duckdb/duckdb/blob/91843abe6b86244aefe63c4820602215a456c309/src/storage/single_file_block_manager.cpp#L1011-L1048)、[`WriteHeader` L1458–L1487](https://github.com/duckdb/duckdb/blob/91843abe6b86244aefe63c4820602215a456c309/src/storage/single_file_block_manager.cpp#L1458-L1487)）、LMDB（[`mdb.c`](https://github.com/LMDB/lmdb/blob/ce201088de95d26fc0da36ba805bf2ddc2ba74ff/libraries/liblmdb/mdb.c)） |
| 生きている表の集合を記録で決めること（manifest） | RocksDB の MANIFEST（[version_set.cc L6619–L6627](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/version_set.cc#L6619-L6627) が現在の集合を新しい MANIFEST に書き出し、[L6668–L6701](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/version_set.cc#L6668-L6701) が編集の記録を追記して同期し CURRENT を切り替える） |
| 取り込んだ表の行の時刻と、書き直した出力に実際の時刻を入れること（R-MAT） | RocksDB（global seqno を読むときに置き換える。[`block.h` L742–L758](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/table/block_based/block.h#L742-L758)） |
| Flush の順：表、manifest、checkpoint、WAL の回収（R-FLUSH） | AlopexDB の出荷済みの checkpoint（[`mod.rs` L985–L1023](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/mod.rs#L985-L1023)）、RocksDB（Flush の manifest の記録に残す WAL の番号。[`db_impl_files.cc` L975–L1000](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl_files.cc#L975-L1000)、[L343](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl_files.cc#L343)） |
| 消す前に、残すものを同期すること（R-PRUNE の 1 回目の同期） | CouchDB（ヘッダーの前と後の同期、§3.6.3）、AlopexDB の出荷済みの収束（同期してから rename、D11）。r17 の R-A-SYNC1 の手本とした LMDB の順（[`mdb.c` L3684–L3686](https://github.com/LMDB/lmdb/blob/ce201088de95d26fc0da36ba805bf2ddc2ba74ff/libraries/liblmdb/mdb.c#L3684-L3686)）は、r18 では使わない |
| 回復の根拠を進める前に、進めた先を同期すること（`Rerecord`、R-UNC） | SQLite（checkpoint で写す前に WAL を同期する。[`wal.c` L2364–L2365](https://github.com/sqlite/sqlite/blob/b0bd9841a570a7548fe027cecb06ade67664dafd/src/wal.c#L2364-L2365)）、RocksDB（回復した記録を Flush し、新しい WAL を同期し、MANIFEST に書いてから受け付ける。[db_impl_open.cc L1935–L1943](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl_open.cc#L1935-L1943)、[L2838](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl_open.cc#L2838)、[L2855](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl_open.cc#L2855)） |
| close の成功とサイドカーの削除を分けること。WAL の削除を close の結果に含めないこと | SQLite（[`sqlite3WalClose` L2595–L2665](https://github.com/sqlite/sqlite/blob/b0bd9841a570a7548fe027cecb06ade67664dafd/src/wal.c#L2595-L2665)）、AlopexDB の出荷済みの Drop（[`mod.rs` L2131–L2174](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/mod.rs#L2131-L2174)） |
| 名前を耐久にしてから頼ること。同期が失敗したら外したものを消さないこと（R-PUB） | RocksDB（回復した状態を書いてから書き込みを受け付ける [db_impl_open.cc L2855](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl_open.cc#L2855)、表を公開する前のディレクトリの同期 [L2296–L2310](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl_open.cc#L2296-L2310)、失敗した MANIFEST の隔離 [version_set.cc L6696–L6709](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/version_set.cc#L6696-L6709)、[L6750–L6760](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/version_set.cc#L6750-L6760)）、AlopexDB の出荷済みの `save_checkpoint_meta`（[`checkpoint.rs` L85–L102](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/checkpoint.rs#L85-L102)） |
| 自分の一時ファイルを open で消し、知らないファイルと別名は消さないこと（R-STAGE） | AlopexDB の出荷済みのステージングの照合（[`wal-overflow-format.md` L454–L477](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/wal-overflow-format.md#L454-L477)）、RocksDB（[`db_impl_files.cc` L726–L732](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl_files.cc#L726-L732)、[L792–L804](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl_files.cc#L792-L804)、[`filename.cc` L30](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/file/filename.cc#L30)） |
| 採番の始まりと、Flush 済みの位置より前を再生しないこと（R-SEQ） | AlopexDB の出荷済みの rehydrate（[container.rs L552–L574](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/container.rs#L552-L574)）と回復（[mod.rs L665–L712](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/mod.rs#L665-L712)）、RocksDB（[db_impl_files.cc L975–L1000](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl_files.cc#L975-L1000)、[db_impl_open.cc L1285–L1290](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl_open.cc#L1285-L1290)、[L1379–L1385](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl_open.cc#L1379-L1385)、[L1843–L1848](https://github.com/facebook/rocksdb/blob/8579995874968e654be27a7a2abf24d9ee89a75e/db/db_impl/db_impl_open.cc#L1843-L1848)） |
| 収束の間 commit を止めること、`converge()` の約束、close の後の commit を Drop が収束し直すこと（R-ADMIT、R-CONV、R-PRUNE） | AlopexDB の出荷済みの `converge()`（[mod.rs L1034–L1047](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/mod.rs#L1034-L1047)、[L1062–L1065](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/mod.rs#L1062-L1065)）、commit の印（[L1850–L1854](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/mod.rs#L1850-L1854)）、Drop（[L2142–L2175](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/mod.rs#L2142-L2175)） |
| 結果の分からない書き込みの出力を残して止まること（R-UNC） | AlopexDB の出荷済みの overflow（[`wal-overflow-format.md` L57–L63](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/wal-overflow-format.md#L57-L63)） |
| 記録に版、長さ、CRC を持たせ、使う前に確かめること（R-REC） | AlopexDB の出荷済みの `checkpoint.meta`（版と CRC。固定 24 バイトで長さの欄はない。[checkpoint.rs L41–L80](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/checkpoint.rs#L41-L80)）と WAL の 1 件の枠（長さ。[wal.rs L412–L458](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/wal.rs#L412-L458)） |
| 表を、そのバイトの外にある期待値で確かめること（R-SST） | AlopexDB の出荷済みのコンテナの reader（[reader.rs L224–L230](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/storage/format/reader.rs#L224-L230)）と SSTable の全体の CRC（[sstable.rs L886–L900](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/sstable.rs#L886-L900)） |
| 旧版が知らない版と種類を拒むこと（R-VER） | AlopexDB の出荷済みの WAL（[wal.rs L102–L120](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/wal.rs#L102-L120)、[L278–L283](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/crates/alopex-core/src/lsm/wal.rs#L278-L283)）、v0.8.17 の overflow（[overflow.rs L269–L281](https://github.com/alopex-db/alopex/blob/62e890258a775a33f1e7d1fb823a6ac621938a88/crates/alopex-core/src/lsm/wal/overflow.rs#L269-L281)） |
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
| [alopex-db-design-spec.md](../concepts/alopex-db-design-spec.md) | §3.1 LSM-Tree Storage Engine | 出荷済みのサイドカーと収束、サイドカーの manifest、close の追記（§5.1、§5.2）、TableCache とコンテナのその場の読み取り（§5.6）に合わせる |
| 同上 | §3.2 Transaction Manager | commit パイプライン、`ReadView`、保持の契約を本書 §6 に合わせる |
| [file-format-comparison.md](../tech/file-format-comparison.md) | Alopex 単一最終ファイル方針 | 「確定した状態は単一ファイル」は変えない。耐障害性の更新を「WAL + atomic rename」から「WAL と、close の追記（セクション、Metadata、SectionIndex、footer の後に 1 回の同期）、回収のときだけ rename」に直す |
| alopex リポジトリ [`docs/single-file-convergence.md`](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/single-file-convergence.md) | トリガー表（L41–L48）、D13 | flush は収束しない（`X.alopex` を書かない）。`converge()` の約束（戻った時点の `X.alopex` は単体で完全）は変えない（R-CONV）。戻るのは、`X.alopex` と、書き直しのときはその名前が耐久になり、manifest の L を新しい末尾にした後である。D13 の (A)（展開せずに読む）と (C)（変わった分だけ書く）を済みにする。サイドカーに manifest が加わる。1 行ルールと互換表は変えない |
| alopex リポジトリ [`docs/single-process-lock.md`](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/single-process-lock.md) | なし | 変えない（ロックファイルは消さない） |
| alopex リポジトリ [`docs/wal-overflow-format.md`](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/wal-overflow-format.md) | WAL の版（L155–L177） | サイドカーの `lsm.wal` の版 4 を、#682 の版 3 とは別の値として書き足す。Metadata の `wal_format_version` は 2、コンテナの版は上げない（R-VER） |

## 17. 非目標

- **旧版へ戻すこと。** 要らない。close が終わった `X.alopex` は出荷済みの形式のままで、v0.8.8〜v0.8.17 がそのまま読める（§13.6 の `OldReadsAtRest`）。強制終了で残ったサイドカーは、新しい版で開いて close するまで、旧版では開けない。サイドカーの `lsm.wal` は版 4 で、v0.8.17 の通常の reader も overflow の reader も版のエラーにし、ファイルを変えない（R-VER）。overflow を有効にした DB は #682 の規則に従う（§5.7）。
- **書き込み用に開いている間の `X.alopex` を写して使うこと。** 開いている間の正本はサイドカーで、写したものは最後の close の時点の状態にしかならない。単体で渡すのは、どのプロセスも開いていない間の `X.alopex` だけ（出荷済みと同じ）。
- **v0.8.7 以前のディレクトリの DB と、素のディレクトリ。** 出荷済みの `ConvergePolicy::SidecarOnly` のまま、本書の対象にしない（§5.7）。
- **`X.alopex` の中の死んだバイトをその場で回収すること。** 回収は全体の書き直し（R-A-REWRITE）だけで、運転中に `X.alopex` の中を書き換えない。
- **電源断の後の耐久性の保証。** 出荷済みの方針どおり、約束するのはプロセスのクラッシュに対する確認済みの commit の耐久性までで、電源断と同期の失敗の耐久性は主張しない（[wal-overflow-format L325–L337](https://github.com/alopex-db/alopex/blob/f172b390912e8cbd91ea224da5eb1bbddbf0c51a/docs/wal-overflow-format.md#L325-L337)）。モデルは電源断 1 回を調べたが、媒体と OS の前提（§13.1 の前提の試験）を確かめていない環境での保証にはしない（§3.3.2）。
- **前提を確かめられない環境。** ファイルの末尾への追記が前のバイトを変えないこと、rename が古い名前か新しい名前のどちらか一方になること、親ディレクトリの同期で名前の変更が耐久化されることを確かめられないファイルシステム。
- **複数のプロセスからの同時の読み書き。** 出荷済みのロックのまま（[alopex-db/alopex#640](https://github.com/alopex-db/alopex/issues/640) は別の課題）。
- クラスタ層の Range 分割・移動、Changefeed の配送、分散トランザクションの協調そのもの。本書は、それらが載る確定点・保持・時刻・適用位置の境界だけを定める（§6.4）。
- 物理キー形式のバイト列の変更。`CanonicalRowKey` の形式は維持し、`table_id` の位置の意味を物理 ID にする。
- **Changefeed の配送と再開の実装。** 本書が定めるのは、論理差分ログを commit と同じ確定点で書くこと（§6.5）、保持の契約（`changelog_floor`、`changelog_gc_floor`、`ChangelogTruncated`。§3.2、§6.3）、論理差分ログの読み出しの境界だけである。カーソルの管理、配送、再開の手順は、単一サーバーでは [#508](https://github.com/alopex-db/alopex/issues/508)、クラスタでは [#441](https://github.com/alopex-db/alopex/issues/441) の範囲とする。
- **follower read の実装。** 本書が定めるのは、`begin_at` が `RangeReadRequirement` を照合する契約（§6.2）と、適用位置と `closed_ts` を commit 記録で書くこと（§6.4）だけである。v0.9 の単一ノードでは Range の要求は空で、照合は関数単体の試験で確かめる（§13.2）。適用位置を待って読む経路（read-your-own-commit の障壁と複製への振り分け）は [#274](https://github.com/alopex-db/alopex/issues/274)、Range の配置は [alopex-db/alopex#440](https://github.com/alopex-db/alopex/issues/440) の範囲とする。
- **複数の Range を 1 つの L2 に同居させること。** 本書は、1 つの L2 を 1 つの順序の領域とし、時刻が戻る適用を拒否する（§6.4）。同居の実現は [alopex-db/alopex#440](https://github.com/alopex-db/alopex/issues/440) の範囲とし、本書は満たすべき 3 つの契約と契約試験だけを定める。

## 18. 実装順

1. L1: `StorageFile`（故障注入を含む。§5.8）、サイドカーの manifest と Flush の順（§5.1、§5.2）、コンテナのセクションを位置と長さで開く入口と TableCache（§5.6）、R-FENCE、R-SEQ、R-ADMIT、close の追記（R-A-APPEND〜R-PRUNE）、R-A-OPEN、R-A-REWRITE、`converge()`（R-CONV。戻った時点の `X.alopex` は単体で完全）、R-PUB、R-STAGE、R-UNC、R-REC、R-SST、v0.8.x のサイドカーの置き換え（R-MIG、§5.7）、R-VER、版の書き手（§5.4）、取り込みと R-MAT（§5.3）。どれも FM-STORAGE-003 の遷移と同じ名前で実装し、§13.1 の試験で対応づける。B1、B3。
2. L2: commit パイプラインと `applied_lsn`・`visible_ts`・停止状態、範囲の読み取り、`ReadView` と SuperVersion、`RetentionRegistry` と `gc_safe_point`、取り込みの確定、順序の領域と `OutOfOrderApply`。
3. L3: 表ごとの世代キー、物理 ID、`SchemaSnapshot` と依存の登録。B2。
4. L4: `RowCodec`、`KeyAccessPlan`、論理差分の正規形、直接呼び出しの削除。B5。
5. L5: 共有キャッシュの公開条件と物理インデックス ID。B4。
6. L6: 移行ジョブ（世代による段階と commit 条件）と保守ワーカー、同期 API からの切り離し。High。
7. §13.1 の障害注入と、§13.3 の破損検出試験で M1 の原因を確定し、§13.4 の三者比較で #920 の性能を確認する。R-A-REWRITE を自動で選ぶ割合を §13.4 の計測で決める。M2・Low。

### 参照ファイル一覧

出荷済みの方式（alopex `f172b390`、v0.8.17 の後の main）の確認箇所:

- `docs/single-file-convergence.md`、`docs/single-process-lock.md`、`docs/wal-overflow-format.md`、`docs/release/v0.8.17.md`
- `crates/alopex-core/src/lsm/{container.rs, checkpoint.rs, wal.rs, sstable.rs, mod.rs, lock.rs}`
- `crates/alopex-core/src/storage/format/{header.rs, section.rs, footer.rs, writer.rs, reader.rs}`

#920 の実装（確認基点 `77cb4b6b`、未公開の `perf/920-read-opt`）の主な箇所:

- `crates/alopex-core/src/lsm/{mod.rs, compact.rs, container.rs, snapshot.rs}`
- `crates/alopex-core/src/storage/publication.rs`、`crates/alopex-core/src/row_key_range.rs`
- `crates/alopex-sql/src/catalog/{persistent.rs, table.rs}`、`crates/alopex-sql/src/storage/key.rs`、`crates/alopex-sql/src/executor/{mod.rs, dml/row_key_migration.rs}`
- `crates/alopex-embedded/src/{lib.rs, hnsw_cache.rs}`、`crates/alopex-server/src/http/hnsw.rs`

検査モデル（alopex `27800069`、[alopex-db/alopex#1021](https://github.com/alopex-db/alopex/pull/1021)。§13.6 と同じコミット）:

- `formal/tla/storage/SidecarConvergence.tla` と 8 つの構成、`formal/tla/storage/unsafe/` の 24 の構成
- `formal/inventory/FM-STORAGE-003.md`、`formal/scenarios/FM-STORAGE-003.md`、`formal/evidence/FM-STORAGE-003_20261219_r20_summary.md`
