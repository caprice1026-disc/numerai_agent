# Holdout照会と凍結候補の台帳を作る

この計画は `PLANS.md` に従って更新する。情報境界の実証前に実データのHoldoutを照会しない。

## 目的

候補のモデル、特徴量、前処理、環境をhashで凍結し、同じ候補に対する同じHoldoutの再要求で照会を増やさない。照会枠の予約と結果登録をSQLite transactionで整合させる。

## 進捗

- [x] (2026-12-05) 候補と評価対象の識別、期間の重複検査、照会予約とjobのclaimを実装した。
- [x] (2026-12-05) 同時照会、同一候補の再要求、jobの同時claim、結果の再登録を試験した。
- [x] (2026-12-05) 記録された露出履歴のsnapshotと重複を照合し、後から判明した露出でcohortを無効化する処理を追加した。
- [x] (2026-12-05) 固定policy・reviewの自己申告・coverageと正式metricsの機械判定を実装した。
- [x] (2026-12-05) 合成候補の実artifact照合、feature-only Docker推論、固定scorer、照会台帳を接続した。詳細は `.agent/holdout-inference-isolation.md`。
- [ ] 実データの時点整合性と実アクセス境界、昇格に使える独立Reviewerの証拠を検証する。提出準備は、隔離採点と署名済みレビューの照合を必要とする。

## 発見

ネットワークなしのDocker jobでは入力を限定できたが、host側のファイル変更とCodexのネットワークからHoldoutを保護する構成はまだない。SQLiteの可視範囲の列はOS権限の代替ではない。

## 判断の記録

2026-12-05。照会は候補hashとcohortを一意にし、予約と利用数の検査を同じtransactionに置く。開始済みで結果が不明な場合に自動で枠を戻さない。保護データへのアクセスが確保できるまで合成データだけで試験する。

## 結果と振り返り

合成データでは照会台帳、候補と予測の実体照合、分離推論と固定scorerを接続した。これらの実装だけで実データのHoldout serviceや昇格の完成とはしない。

## 背景と配置

`evaluation/holdout.py` に凍結候補とcohortおよび照会の管理を置く。cohortは対象期間とtarget情報を持つ評価対象集合で、候補は固定した入力artifactの集合である。状態の正本は `registry/` のSQLiteである。

## 作業手順

候補はモデル、前処理、特徴量、推論コード、依存関係、中立化、アンサンブルの各hashから決定論的に識別する。cohortは対象期間、label参照区間、target、照会上限を固定する。既存の保護期間とlabel区間が重複するcohortを別名で追加しない。新規照会を予約する際に候補とcohortの一致済み照会を返し、枠を超える新しい候補は拒否する。結果は同じ照会IDへの冪等な登録に限定する。

## 実行手順

リポジトリ直下で `.venv/Scripts/python.exe -m unittest discover -s tests -v` を実行する。通常テストは一時DBと合成データを使う。Docker推論と台帳の統合試験は `NUMERAI_TEST_HOSTED=1` を指定し、ローカルの対応するイメージを用いる。

## 検証と受入

候補のどの要素が変わっても別hashになる。別名の重複期間を拒否し、同一候補の再送は同じ照会を返す。並行する新規候補は照会上限を超えず、失敗や応答不明でも予約を失わない。正式なscoreや詳細が研究agentへ戻らないことは実行境界を使って別途検証する。

## 再実行と復旧

候補とcohortの登録は同一内容に限り再実行可能。照会が予約済みで結果が不明なときは自動再採点せず、実際のworkerと結果storeを照合する。

## 証拠

候補構成要素のどれを変えてもhashが変わり、日付・label区間の重複、照会上限、同時claim、確定結果の変更を拒否した。jobのclaimは起動権を一度だけ返す。worker停止後はrunningのまま残す。固定policy hash、reviewの候補ID、coverage、日付別差分、平均と年別集計を検証して判定する。receipt hashはこれらの入力を正規化した内容から計算する。その後、候補とパッケージの実ファイル hash 照合と、合成・実候補の限定資料について新規 session の review 記録を追加した。昇格に十分な review、露出履歴の真偽、実 threshold の決定、保護領域との接続は未完成。

登録済み露出とcohortの日付またはlabel区間が重なる場合は新規登録を拒否する。後日露出が記録された場合は既存cohortを無効化し、照会・判定と未送信の提出要求を止める。旧cohortに履歴snapshotの紐付けがない場合は照会を拒否し、別途監査した証拠のhashを `attest_legacy_cohort` で紐付けられる。台帳に記録されていない過去の露出を自動で発見するものではない。

判定に使った詳細receiptはqueryの状態変更と同じtransactionでDBに保存し、hashを照合して取得できる。現段階では研究側と同じDBを使うため、OS隔離なしに実Holdoutの詳細を入れない。

合成モデルを公式Numerai runtimeと隔離runnerで実行し、正解を含まない入力から得た予測をhost側の固定scorerで合成targetと照合し、合成policyと模擬reviewによるgateまで結合試験した。候補のcomponent hashとreview receiptは試験用であり、実artifactの同一性やreview主体を検証したものではない。

## インターフェースと依存

`evaluation.holdout.HoldoutLedger` は `Registry` のSQLite接続を使う。`freeze_candidate` は必須artifactのSHA-256からcandidate IDを作る。`register_cohort` と `reserve` はトランザクション内で検証する。

変更記録（2026-12-05）: 候補・cohort・照会台帳と合成試験の結果を記録した。実際のデータ隔離や昇格判定とは区別する。

変更記録（2026-12-05）: 固定policy・review・metricsに基づく機械判定を追加し、未接続の信頼境界を明示した。

変更記録（2026-12-05）: 露出履歴のsnapshot、後からの露出による無効化、旧cohortの監査経路を追加した。

変更記録（2026-12-05）: 合成feature-only推論から固定scorerとgateまでの結合試験を追加した。

変更記録（2026-12-05）: 候補の実体照合とDocker分離推論の台帳接続、その中断後復旧を追加した。実保護境界と独立reviewは未完成のままである。

変更記録（2026-12-05） 独立評価者の署名を候補・照会・固定採点条件に結び付け、隔離採点の合格記録と一緒に提出準備を検証した。本番の評価者、証拠資料、保護境界は未確定。[独立レビューの検証](holdout-independent-review.md)

変更記録（2026-12-05） 提出準備と送信権取得時に、固定ラベルと保存予測から採点値を再計算して照合する処理を追加した。[採点結果の再照合](holdout-metric-replay.md)
