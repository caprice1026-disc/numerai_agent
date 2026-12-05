# Codexの生成要求を通信制限された実行環境から計測する

この ExecPlan は `PLANS.md` に従って更新する。

## 目的

研究用のCodexを外部ネットワークのない環境で動かし、評価側が認めた生成要求だけを、ホスト側の予算台帳を経て実行できるようにする。SDKへ計測側の認証情報、台帳、別の課題を渡さず、実際に使った応答と予算を結び付ける。

## Progress

- [x] (2026-12-05) 既存DockerイメージではLinux版SDKが未導入で、ネットワークを切るとloopbackだけになることを確認した。
- [x] (2026-12-05) 固定版SDKのイメージを作り、ホストとコンテナ間の生成要求の経路を実装した。
- [x] (2026-12-05) 実SDK、模擬生成、予算と期限による拒否、コンテナ終了を検証した。

## Surprises & Discoveries

既存の学習コンテナは固定の入出力ディレクトリを使い、標準入出力で生成要求を交換する契約は持っていない。Dockerの `none` ネットワークではコンテナのloopbackだけが設定される。ホスト上のサービスへ渡すデータはDockerのattachを経由させる。[Dockerのnoneドライバー](https://docs.docker.com/engine/network/drivers/none/)

## Decision Log

コンテナには固定した実行コードだけを読み取り専用で渡し、台帳と計測の認証情報はホストに置く。Dockerのログ保存は無効にし、上限付きの標準入出力で比較用の生成要求を１件だけ受け付ける。ホストの計測プログラムで課題・スキーマ・期限と予約を照合する。外向きネットワークがないことと、ホストが受け付ける通信の範囲を別々に検証する。

## Context and Orientation

`docker/meta-sdk.Dockerfile` が既存のPythonベースに固定版SDKとCLIを入れる。`meta_research/meter_isolation.py` はDockerの起動と通信を担当し、`meta_research/response_meter.py` の既存台帳をホストで使う。コンテナ内のHTTP接続はloopbackに限定し、ホストの接続先やヘッダーをSDKから指定できるようにしない。

## Plan of Work

固定した合成課題でカナリアを動かし、コンテナの設定、インターフェース、結果、使用量を照合する。同じ実行で予算の足りない場合は生成を拒否する。失敗時や期限到達時はコンテナを停止し、停止を確認するまで次の実行を開始しない。コンテナでの外向き通信には依存しない。

## Concrete Steps

リポジトリルートでLinuxベースイメージの識別子とSDK依存を固定してビルドする。Windows PowerShellで、実際のイメージIDを指定して統合試験を実行する。

    docker build --file docker/meta-sdk.Dockerfile --tag numerai-meta-sdk:0.174.0 docker
    $env:NUMERAI_TEST_META_ISOLATION_IMAGE = docker image inspect numerai-meta-sdk:0.174.0 --format '{{.Id}}'
    python -m unittest discover -s tests -p test_meta_meter_isolation.py -v

固定した合成課題のために初回は生成せず、ホストで正規化した入力のハッシュだけを記録する。再実行は、課題を送る前に取得したハッシュが一致する場合だけホストから模擬生成先へ送る。現行の確認課題・秘密鍵・実APIキーは試験へ渡さない。

## Validation and Acceptance

Docker設定とコンテナ内のインターフェースを照合し、外向きネットワーク、公開ポート、ホスト側台帳のマウントがないことを確認する。一件の許可済み生成ではホストの応答IDと使用量がSDKと一致する。入力ハッシュが違う場合、予算が不足する場合、計数中にローカル期限に達する場合は生成を拒否する。Dockerでコンテナの終了を確認する。秘密や課題の本文をDockerログや結果の要約に転記しない。

## Idempotence and Recovery

曖昧な終了を新しいコンテナとして自動再試行しない。ローカル停止の際にホストで既に確保した枠は保持する。試験の容器は、その試験が作ったものだけを終了・削除する。

## Outcomes & Retrospective

Linux amd64 で固定イメージ `sha256:30e71fda13ffaba1e9785864544f6a0fb18705b37431e00e8e8ef12514f77b51` を構築した。SDK 0.174.0 を `--network none` で起動し、コンテナ内のインターフェースが `lo` だけであることを確認した。WindowsホストからDocker標準入出力で固定課題を受け取り、入力ハッシュを固定した。

４試行のうち、入力と予算が一致する１試行だけが模擬生成先へ届いた。成立した要求の使用量は入力37、出力7、合計44トークンで、ホスト台帳とSDKのログが一致した。入力ハッシュの違いと予算不足は生成前に拒否し、４つともDockerの終了状態を確認した。集約の SHA-256 は `cbff2dfac4b7d74470605007f2262ccd735dfb9557cc1026127e32adb3aaaebc`。記録は `runs/meta-isolation-proof-20261205/summary.json` にある。

計数が実際に遅れた初回の試験では、７秒の期限でコンテナを停止し、生成も生成枠の予約も行われなかった。回帰試験では計数開始後にテスト用の時計を進め、Dockerの起動速度と独立にこの停止経路を検査する。従来のSDK接続試験ではSDKのパイプに関する `ResourceWarning` が引き続き出た。

回帰テストは161件中158件が成功し、任意のWindows MXC試験３件を対象外とした。起動速度に依存しない期限試験へ変更した後、隔離SDKの３件を再実行して成功した。

今回の経路は固定の合成課題で検証した。後続の実装で通常の選択試行にも接続した。サービスの認証を使った応答と、上流処理の停止まで含めた検証は残っている。実際の確認課題は未予約。[隔離した選択ランナー](meta-isolated-selection.md)
