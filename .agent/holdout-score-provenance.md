# 凍結モデルから Holdout の採点を再現する

この計画は PLANS.md に従って更新する。

## 目的

候補と提出ファイルが一致しても、Holdout の成績がその候補を使って計算された証拠にはならない。固定された候補モデル、基準モデル、評価データから実際に予測と公式指標を計算し、その入力と結果を台帳に記録する。研究者と保護データを隔離する仕組みはまだ完成していないので、まず合成データで動作を検証する。

## Progress

- [x] (2026-12-05) 候補・提出台帳と scorer の実装を確認し、任意の metrics を自己申告できる点を確認した。
- [x] (2026-12-05) データ、基準モデル、採点コードと実行時の主要ライブラリ版を予約前に固定し、候補から採点結果を作る処理を追加した。
- [x] (2026-12-05) 提出準備と送信開始の直前に採点証拠を検証するようにした。
- [x] (2026-12-05) 合成モデルとデータで変更、証拠欠落、遅い固定、再実行を試験した。Docker、公式推論環境、Windows 分離環境を含む全 91 テストが成功した。

## Surprises & Discoveries

evaluation/holdout.py の finish は policy、review、metrics の構造と整合性を検証するが、metrics を誰がどう計算したか確認しない。候補や dataset の SHA-256 を受け取っても、それだけでは実体が使われた証拠にならない。

## Decision Log

- 判断: 基準モデルとデータの Registry 成果物を照会予約前に固定する。理由: 結果を見てから基準を選ぶことを防ぐため。日付: 2026-12-05、Codex。
- 判断: 同じ OS ユーザーが SQLite とファイルを変更できる状態では、保護境界や独立した監査の証明と呼ばない。理由: ローカルな整合性検査は権限を持つ攻撃者を防げない。日付: 2026-12-05、Codex。

## Outcomes & Retrospective

合成の候補と逆方向の基準モデルを実際に評価し、基準との差が 0.1 を上回ることを確認した。どちらも合成の同じデータで作られた動作確認であり、モデルの将来成績は示さない。候補、基準、評価データの実体、採点コードと runtime の記録を照合できる。レビューの独立性、実データの時点整合性、採点処理と研究側の OS 権限の分離は未完成であり、実際の準備と送信開始は拒否する。

## Context and Orientation

evaluation/candidate.py は候補を７種類の実ファイルに結び付ける。deployment/provenance.py はその候補から予測関数を生成し、その実体を提出前に検査する。evaluation/scorer.py は date と numerai_ticker を揃えて日付別 Numerai Corr と基準との差を計算する。evaluation/holdout.py は候補、期間、照会数、昇格条件、review、結果を SQLite に記録する。registry/store.py は成果物のハッシュと種別を管理する。

## Plan of Work

新しい evaluation/holdout_scoring.py に、評価データと基準 LightGBM モデルの成果物を cohort ごとに固定し、予約前であることを検査する処理を加える。予約済み候補のモデルと features、許可した欠損、推論コード、依存バージョンがパッケージ化に使うものと一致するか検査し、固定データの feature だけで候補・基準の予測を作る。evaluation/scorer.py で target と正確に同じキーの指標を計算し、既存の HoldoutLedger.finish を呼ぶ。評価に使ったファイルと処理を識別する証拠を別表に保存する。deployment/provenance.py の VerifiedDeploymentLedger でその証拠と評価結果を再検査する。

## Concrete Steps

リポジトリルートで次を実行する。

    .\.venv\Scripts\python.exe -m unittest discover -s tests -p test_candidate_provenance.py -v
    .\.venv\Scripts\python.exe -m unittest discover -s tests

合成データだけで学習したモデルを使い、データやモデルの改変、基準の事後変更、任意に作った指標を拒否する。既存の独立 review の実体検証と本物のデータ境界は別途必要である。

## Validation and Acceptance

候補と基準の予測を実際に計算した場合に限り、採点証拠検査を通す。候補、データ、基準、スコアラーまたは評価結果が変更されれば検査は失敗する。照合付き提出台帳は、隔離推論の証拠、署名済みレビュー、保存予測からの指標の再計算を要求する。[採点結果の再照合](holdout-metric-replay.md)

## Idempotence and Recovery

SQLite の新しい表は追加のみとする。結果確定後に証拠保存が失敗した場合、同じ入力で再計算し、既存結果と一致した場合に限り証拠を保存する。異なる証拠で上書きしない。実提出は行わない。

## Artifacts and Notes

全統合テストの結果は `Ran 91 tests in 52.758s`、`OK`。SDK の終了時に未閉鎖ストリームの ResourceWarning が２件出た。

## Interfaces and Dependencies

標準ライブラリ、pandas、LightGBM、既存の numerai-tools scorer と Registry を使う。基準モデルは `baseline_model`、評価データは protected の `holdout_dataset` として Registry に登録する。候補は既存の CandidateFiles から取得する。

旧式の単一プロセス試験では、最初の照会予約前に `HoldoutScoring(registry).configure(cohort_id, dataset_artifact_id, baseline_artifact_id)` を呼ぶ。候補を予約・claim した後、`score_and_finish(query_id, policy, review)` が pass または fail を返し、採点証拠を同じ SQLite に追加する。提出準備で照合する採点には `IsolatedHoldoutScoring` と署名済みレビューを使う。runtime は候補のパッケージ化環境と一致する必要がある。[独立レビューの検証](holdout-independent-review.md)

2026-12-05 更新: 事前固定の対象に採点コードと主要ライブラリ版を加え、合成データと全統合テストの結果、未完成の保護境界を記録した。その後、独立reviewの実体が未検証のため、VerifiedDeploymentLedger は本番向けの準備と送信開始を拒否するよう変更した。合成テストだけがこの検査を明示的に置き換える。

2026-12-05 追記。後続の実装で、署名済みレビューと隔離採点が一致する合成候補のローカル提出準備を確認した。保存予測と固定ラベルの再採点結果も照合する。[採点結果の再照合](holdout-metric-replay.md)
