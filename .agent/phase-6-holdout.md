# Holdout照会と凍結候補の台帳を作る

この計画は `PLANS.md` に従って更新する。情報境界の実証前に実データのHoldoutを照会しない。

## 目的

候補のモデル、特徴量、前処理、環境をhashで凍結し、同じ候補に対する同じHoldoutの再要求で照会を増やさない。照会枠の予約と結果登録をSQLite transactionで整合させる。

## 進捗

- [x] (2026-12-05) 候補と評価対象の識別、期間の重複検査、照会予約とjobのclaimを実装した。
- [x] (2026-12-05) 同時照会、同一候補の再要求、jobの同時claim、結果の再登録を試験した。
- [ ] feature-only推論、trusted scorer、独立Reviewer、実アクセス境界と昇格判定を接続する。

## 発見

ネットワークなしのDocker jobでは入力を限定できたが、host側のファイル変更とCodexのネットワークからHoldoutを保護する構成はまだない。SQLiteの可視範囲の列はOS権限の代替ではない。

## 判断の記録

2026-12-05。照会は候補hashとcohortを一意にし、予約と利用数の検査を同じtransactionに置く。開始済みで結果が不明な場合に自動で枠を戻さない。保護データへのアクセスが確保できるまで合成データだけで試験する。

## 結果と振り返り

作業中。照会台帳の実装だけでHoldout serviceや昇格の完成とはしない。

## 背景と配置

`evaluation/holdout.py` に凍結候補とcohortおよび照会の管理を置く。cohortは対象期間とtarget情報を持つ評価対象集合で、候補は固定した入力artifactの集合である。状態の正本は `registry/` のSQLiteである。

## 作業手順

候補はモデル、前処理、特徴量、推論コード、依存関係の各hashから決定論的に識別する。cohortは対象期間、label参照区間、target、照会上限を固定する。既存の保護期間とlabel区間が重複するcohortを別名で追加しない。新規照会を予約する際に候補とcohortの一致済み照会を返し、枠を超える新しい候補は拒否する。結果は同じ照会IDへの冪等な登録に限定する。

## 実行手順

リポジトリ直下で `.venv/Scripts/python.exe -m unittest discover -s tests -v` を実行する。試験は一時DBと架空のhash・日付だけを使用する。

## 検証と受入

候補のどの要素が変わっても別hashになる。別名の重複期間を拒否し、同一候補の再送は同じ照会を返す。並行する新規候補は照会上限を超えず、失敗や応答不明でも予約を失わない。正式なscoreや詳細が研究agentへ戻らないことは実行境界を使って別途検証する。

## 再実行と復旧

候補とcohortの登録は同一内容に限り再実行可能。照会が予約済みで結果が不明なときは自動再採点せず、実際のworkerと結果storeを照合する。

## 証拠

候補構成要素のどれを変えてもhashが変わり、日付・label区間の重複、照会上限、同時claim、確定結果の変更を拒否した。jobのclaimは起動権を一度だけ返す。worker停止後はrunningのまま残す。実ファイルhashの照合、履歴の真偽、thresholdの固定・評価、保護領域との接続は未実装。

## インターフェースと依存

`evaluation.holdout.HoldoutLedger` は `Registry` のSQLite接続を使う。`freeze_candidate` は必須artifactのSHA-256からcandidate IDを作る。`register_cohort` と `reserve` はトランザクション内で検証する。

変更記録（2026-12-05）: 候補・cohort・照会台帳と合成試験の結果を記録した。実際のデータ隔離や昇格判定とは区別する。
