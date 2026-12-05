# 選択ランナーを通信隔離されたCodex SDKへ接続する

この ExecPlan は `PLANS.md` に従って更新する。

## 目的

段階8の選択ランナーで各試行を外部ネットワークのないコンテナに通す。ホストが課題、回答スキーマ、生成要求の共通部分を登録値と照合してから予算を確保する。既存の合成カナリアと診断経路を使い続けられるようにする。

## Progress

- [x] (2026-12-05) 固定の合成カナリアと選択ランナーの制約、既存の使用量照合を確認した。
- [x] (2026-12-05) 隔離コンテナと選択ランナーを接続し、実行条件を事前登録に固定した。
- [x] (2026-12-05) 実SDKと模擬生成で通常の選択、予算超過、登録値の不一致を確認した。

## Surprises & Discoveries

選択ランナーを止めるWindowsのJob Objectは、別のプロセスで動くDockerが保有するコンテナまでは停止しない。親ランナーがコンテナを作成し、試行ワーカーは標準入出力の接続だけを担当する。これで試行ワーカーが期限で止まっても、親ランナーはコンテナを停止・削除できる。

Dockerが作成を受け付けた後、CLIがコンテナIDを返す前にタイムアウトする場合がある。作成前の一意名とソースの照合ラベルを使って、見つかった実行資源がその試行に属する場合だけ回収する。

## Decision Log

合成カナリアは評価課題を使わず、最初の実行では生成を拒否して共通入力を計算する。互いに独立した二回目のコンテナで開始条件を観測する。選択では正解と台帳をホストに置き、明示した一課題と固定スキーマだけを標準入力で渡す。コンテナの停止と削除は、試行ワーカーを制限する親プロセスが確認する。

## Context and Orientation

`meta_research/selection_run.py` は、手順を選ぶ選択課題と別に保管する確認課題を台帳へ登録する。`meta_research/meter_isolation.py` は、Dockerのネットワーク設定、読み取り専用マウント、コンテナ内で利用できる接続先を絞る。`meta_research/response_meter.py` は、登録した課題と同じ文がユーザー入力に一度だけ現れることを確認し、その文だけを空欄にした生成入力のハッシュを登録値と照合する。これで、課題が変わっても共通の指示や生成設定を固定できる。計測に使うキーはホスト側の処理だけが参照する。

## Plan of Work

`meta_research/meter_isolation.py` のDocker境界と生成ブリッジを再利用する。`meta_research/selection_run.py` はイメージIDと共通入力のハッシュを登録条件に追加し、各試行がその条件で動いたことを既存の応答ID・使用量の照合と合わせて記録する。正式評価を登録する経路では認証付きの隔離計測を要求する。

## Concrete Steps

リポジトリルートのPowerShellで、SDKイメージを用意し、仮想環境のPythonから統合試験を実行する。

    docker build --file docker/meta-sdk.Dockerfile --tag numerai-meta-sdk:0.174.0 docker
    $env:NUMERAI_TEST_META_ISOLATION_IMAGE = docker image inspect numerai-meta-sdk:0.174.0 --format '{{.Id}}'
    .\.venv\Scripts\python.exe -X utf8 -B -m unittest discover -s tests -p test_meta_metered_selection.py -v

認証付きの隔離選択を用意するコマンドは `python -m meta_research.selection_run <台帳> <開始設定JSON> snapshot <出力先>`。開始設定には `provider` に `local_meter`、`meter_backend` に `openai`、`cli_version` に `0.174.0`、`isolation_image` にDockerイメージIDを設定し、`model` と `effort` を固定する。`snapshot` はホストの `NUMERAI_META_OPENAI_API_KEY` を使って合成課題を処理する。登録に使う設定は出力先の `context.json` に書き出される。認証付きの一連のコマンドはまだ実行していない。

## Validation and Acceptance

実際のLinux版SDKと模擬生成を使い、二つの手法に独立した予算が割り当たり、すべての完了応答が台帳の使用量と一致することを確認する。予算不足または登録値の不一致の試行は生成を開始せず、その後の試行も停止する。確認課題やNumeraiの認証情報は使わない。

## Idempotence and Recovery

試験は毎回新しい一時ディレクトリで実行する。選択中に止まった場合は報告と予算台帳を残す。同じ選択予約や、結果が確定していない生成要求は自動再実行しない。

## Outcomes & Retrospective

Windows上の通常経路と、外向きネットワークのないLinuxコンテナ上のSDK 0.174.0で選択ランナーを実行した。各経路で予算内の４試行が完了し、応答IDは相互に異なり、各応答の合計44トークンをホスト台帳に記録した。予算超過では３番目の試行を拒否し、４番目は開始しなかった。隔離経路で共通入力のハッシュだけを差し替えた試験では、最初の試行を拒否し、生成要求の台帳記録も予算予約も作られなかった。どの比較も確認課題を開かなかった。

認証付きの計数・生成と独立評価者による未使用確認課題の評価が残っている。実サービスの鍵はこの環境に設定されていない。

後続の実装では、判断の根拠を評価側で読み直せるよう、隔離コンテナを削除する前にSDKログを固定し、検査したDocker構成と終了状態をローカルの資料へ残す。[選択記録の再照合](meta-selection-audit.md)

追記（2026-12-05） 選択ランナーの接続と確認結果を反映し、Docker作成のタイムアウト時に一意名とラベルで回収する経路を記録した。
