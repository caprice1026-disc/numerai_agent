# 凍結候補と提出物を実ファイルに結び付ける

この計画はリポジトリの PLANS.md に従い、進捗と判断を更新する。

## 目的

Holdout で選んだ候補と提出する予測関数が同じモデルと設定に由来するか確認する。候補を構成するファイルを登録し、その内容から候補 ID を計算する。実体が失われた場合や変更された場合、提出の準備と送信開始を拒否する。合成データで一連の動作を再現できるようにする。

## Progress

- [x] (2026-12-05) 既存の候補、提出台帳、パッケージ作成、テストを確認した。
- [x] (2026-12-05) 実ファイルの候補登録と再検証を追加した。
- [x] (2026-12-05) 固定候補から提出ファイルを生成し、提出準備と送信開始時に検証する処理を追加した。
- [x] (2026-12-05) 合成モデルで改変と取り違えを検査し、通常テスト 87 件中 78 件が成功、9 件は環境指定なしで省略された。
- [x] (2026-12-05) Docker、公式推論環境、Windows 分離環境を含む全 87 テストが成功した。

## Surprises & Discoveries

候補と提出ファイルは現在、呼び出し側が任意の SHA-256 文字列を指定できる。SHA-256 はファイルの内容を表す 64 桁の照合値だが、文字列だけでは実際のファイルの存在を示せない。

## Decision Log

- 判断: ハッシュだけの既存提出台帳は既定では準備と送信開始を拒否し、VerifiedDeploymentLedger は実体を検証する。状態遷移の単体テストだけは明示的に検査を置き換える。理由: 旧 API の誤使用を防ぎ、架空ハッシュの試験も続けるため。日付: 2026-12-05、Codex。
- 判断: 同じ OS アカウントや SQLite を変更できる相手を防ぐ境界とは呼ばない。理由: 登録後の検査で事故を検出できても、権限を持つ相手による台帳自体の改変は防げない。日付: 2026-12-05、Codex。

## Outcomes & Retrospective

候補の７つの実ファイルを結び付け、モデルと設定から予測関数を作って、ファイルの取り違えと変更を準備時と送信開始時に検出できた。Holdout の採点がこのモデルを使ったこと、独立reviewの実体、過去データの時点整合性は未検証であり、この実装だけでは本番提出の根拠にならない。

## Context and Orientation

evaluation/holdout.py は候補を model、preprocessing、features、inference_code、dependencies、neutralization、ensemble の 7 つのハッシュから識別する。registry/store.py はファイルのパス、サイズ、ハッシュを SQLite に登録し再確認する。deployment/package.py は LightGBM のモデルから Numerai の予測関数を作る。deployment/ledger.py は合格判定と提出要求の状態を記録するが、ファイルの存在を確認しない。これらはまだ実際の Numerai への送信機能ではない。

## Plan of Work

まず evaluation/candidate.py に、登録済み成果物を 7 種類の候補部品として結び付け、各ファイルのハッシュを毎回検証する機能を作る。候補 ID と部品の対応は同じ SQLite に保存し、同じ ID を異なる内容へ付け直せないようにする。次にモデル本体、特徴量の順序、欠損値の方針、推論コード、依存関係と、前処理・中立化・アンサンブルなしという条件を読み込んで package.py で生成したファイルに結び付ける。提出準備と送信開始の直前に再検証する。候補やファイルが変化した場合は失敗させ、古い自己申告の記録を実証済みとして扱わない。

## Concrete Steps

作業ディレクトリは C:\Users\81905\Downloads\div\numerai_agent とする。既存の Python 環境で次を実行する。

    .\.venv\Scripts\python.exe -m unittest discover -s tests

全ての統合テストも実行する場合は、PowerShell で次を実行する。

    $env:NUMERAI_TEST_DOCKER='1'; $env:NUMERAI_TEST_HOSTED='1'; $env:NUMERAI_TEST_WINDOWS_SANDBOX='1'; .\.venv\Scripts\python.exe -m unittest discover -s tests

合成モデルを使う新しいテストが、ファイルの変更、別候補のパッケージ、未登録の候補を拒否することを確認する。公式実行環境のテストは Docker が使える場合に NUMERAI_TEST_HOSTED=1 を指定して実行する。

## Validation and Acceptance

登録済みの各部品が一致する場合だけ検証が通る。部品を一つ書き換えるか、未登録のハッシュを使うと検証は失敗する。パッケージが候補のモデル、特徴量、コード、実行時バージョンと合わなければ準備と送信開始が拒否される。既存のテストも全て通ること。

## Idempotence and Recovery

新しい表は CREATE TABLE IF NOT EXISTS で追加し、旧記録は削除しない。同じ登録の再実行は同じ結果を返す。元のファイルが変わった場合は、復旧した正しいファイルを再検証するか新しい候補として登録する。実送信は行わない。

## Artifacts and Notes

統合テストの結果は `Ran 87 tests in 51.701s`、`OK`。Codex SDK の終了時に未閉鎖ストリームの ResourceWarning が 2 件出たがテストは成功した。

## Interfaces and Dependencies

Python 標準ライブラリの hashlib、json、sqlite3 と既存の Registry、HoldoutLedger、LightGBM、cloudpickle を使う。新しい候補登録 API は候補部品名から Registry の成果物 ID への辞書を受け取り、候補 ID を返す。照合 API は候補 ID を受けて実体が全て一致する場合のみ成功する。

`evaluation.candidate.CandidateFiles(registry).register(artifacts)` で登録し、`read(candidate_id)` で検証済みバイト列を得る。`deployment.provenance.CandidatePackages(registry).build(candidate_id, output_path, artifact_id, trial_id, registry)` はパッケージを生成し、その SHA-256 等を返す。`VerifiedDeploymentLedger` は通常の提出台帳と同じ `prepare` と `claim_send` を提供し、候補とパッケージを都度照合する。既存の `DeploymentLedger` 単体は照合できないため両操作を拒否する。

2026-12-05 追記: 後続の採点証拠実装で、独立レビューの実体がまだ検証できないことを確認した。現在の `VerifiedDeploymentLedger` も `prepare` と `claim_send` を拒否する。合成テストではこの検査を明示的に置き換え、候補とパッケージの照合を引き続き検証する。

2026-12-05 更新: 自己申告だけの旧経路を既定で拒否するよう判断を変更し、合成テストと統合テストの結果および残る限界を記した。
