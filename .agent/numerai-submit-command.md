# Classic モデルの提出前検証と送信をコマンドにする

この ExecPlan は `PLANS.md` に従って更新する。

## 目的

提出担当者が、渡されたモデルパッケージと提出設定を手元で照合し、結果を終了コードと JSON で確認できるようにする。実際に送る場合は `send` を明示し、分離した評価側の送信権確認に接続する。署名、提出先、設定、パッケージを照合する処理は両方のモードで共有する。

## Progress

- [x] (2026-12-05 10:32Z) 既存の署名検証、送信ライブラリ、Linux の送信権確認サービスの契約を確認した。
- [x] (2026-12-05) 提出前検証と明示的な送信を、共通の照合処理を使う CLI として接続した。
- [x] (2026-12-05) 一時鍵と模擬通信で、成功時の JSON、不一致の拒否、送信権を取得できない場合の終了と再送防止を確認した。
- [ ] 配備した評価・提出環境における限定認証と、承認済みの実送信を検証する。

## Surprises & Discoveries

従来の `deployment.handoff` コマンドは引き渡しの署名、提示された提出先とパッケージを検証できる。一方、実際の送信に使う設定は別ファイルであるため、署名された `spec_sha256` とそのファイルの内容も照合する必要がある。`deployment.model_upload` と `deployment.authority` は、送信権の取得と通信の役割を分けている。CLI では `verify` と `send` を設け、意図した操作を呼び出し時に選べるようにする。

## Decision Log

2026-12-05。`verify` はローカルファイルと OpenSSH を使って証明、設定、パッケージを照合する。ネットワーク、評価側のソケット、Numerai の認証情報から独立して実行できる。`send` は Linux で動作し、評価側の Unix ソケットと信頼する評価側UIDを指定する。Numerai の提出用認証は送信プロセスの環境変数 `NUMERAI_PUBLIC_ID` と `NUMERAI_SECRET_KEY` から供給する。

成功時は、提出前の検証なら `verified`、登録 ID を台帳に記録した送信なら `tracking` を JSON で返し、終了コード `0` とする。送信権を取得できなかった場合は `not_claimed`、送信権を取得した後で結果の照合が必要な場合は `reconciliation_required` として終了コード `1` を返す。後者でアップロードIDを含めるのは、その ID を応答で受け取って UUID として検証できた場合に限る。他の処理エラーは標準エラーで `model upload unavailable` と表示する。`tracking` からは、遠隔照合で対象ラウンドの提出、受理、選択を確認する。

## Outcomes & Retrospective

通常の試験は30.604秒で270件中238件が成功し、32件をスキップした。モデル送信の個別試験15件が成功した。認証情報とソケットを用意せず `verify` を実行し、`verified` を確認した。署名または設定が不一致の場合は環境変数やソケットを参照せず、共通のエラーで終了した。アップロードIDを受け取った後で台帳に記録できなかった場合は、検証済みの ID を伴う `reconciliation_required` が返った。

分離した Linux コンテナによる Docker 試験は11.700秒で１件成功した。提出側で `submit_model.main` を実行し、評価側の Unix ソケットを通じて送信権を取得した。模擬サービスからのアップロードIDを台帳に記録して `tracking` を返した。評価側の再起動後に再実行すると `not_claimed` を返し、模擬送信や登録は再度発生しなかった。

試験は一時鍵、合成パッケージ、模擬通信で行った。実運用では、既存の評価サービスを保護環境へ配備し、対象モデル枠とラウンド、限定認証を確認してから実送信する。

## Context and Orientation

`deployment/handoff.py` は、評価担当者が署名した準備証明の形式、署名、提出先、パッケージのハッシュを検証する。`deployment/model_upload.py` は、実際に送信するパッケージと固定設定を検証し、現在のラウンドと評価側の送信権を確かめてから登録を行う。`deployment.authority.UploadAuthorityClient` は Linux のローカルソケットで `evaluation.upload_authority` に接続する。評価側のサービスは保護台帳を用いて現在の承認、採点、露出とパッケージを再照合する。[送信権を照合する手順](numerai-upload-authority.md)・[モデル送信の実行計画](numerai-model-upload-dispatch.md)

## Plan of Work

`deployment/submit_model.py` に `verify` と `send` を追加する。入力は準備証明、署名、信頼済みの発行者公開鍵、パッケージ、準備証明に結び付いた設定ファイル、別途指定した要求ID・モデルID・ラウンド番号である。設定には登録時のラウンドID、データ版、実行イメージなどが含まれる。双方で同じ検証を行い、不一致があれば次の処理へ進まない。

設定ファイル `SPEC` は、運用側が `VerifiedDeploymentLedger.prepare` に渡した秘密情報を含まない JSON を保管し、そのまま提出側へ渡す。準備証明は設定内容の SHA-256 を持ち、提出側は照合に設定ファイル本体を使う。運用側は準備前に公式一覧で選んだランタイムとデータ版の組み合わせを確認する。CLI では各 ID の UUID 形式と、署名した設定との一致を確認する。[データ版と実行環境の確認](../docs/numerai-integration.md)

`send` は `--authority-socket` と `--evaluator-uid` を受け取り、相手UIDを確認する接続を既存の送信処理へ渡す。送信権取得後の PUT とアップロード登録、遠隔IDの保存、応答不明時の扱いは既存処理を利用する。再実行でも `sending`、`unknown`、`tracking` の要求を送り直さない。

## Concrete Steps

リポジトリルートの仮想環境で、登録時と同じ内容の `request-spec.json`、信頼済みの `evaluator.pub`、受け取った準備証明と署名、固定したモデルを使う。`request-id` と `model-id` は運用側の設定から取得した値に置き換える。

    python -m deployment.submit_model verify handoff.json handoff.json.sig evaluator.pub candidate.pkl request-spec.json request-id model-id 1413

実送信を許可された Linux の提出プロセスでは、既に動いている評価側サービスのソケットのパスと評価側の UID を指定する。提出用の認証情報はプロセス環境へ設定する。以下は引数の順序を示す例である。

    python -m deployment.submit_model send handoff.json handoff.json.sig evaluator.pub candidate.pkl request-spec.json request-id model-id 1413 --authority-socket /authority/submit.sock --evaluator-uid 10001

模擬試験では実サービスへの書き込みを行わず、ローカルの一時鍵と合成パッケージを使用する。

    .\.venv\Scripts\python.exe -X utf8 -B -m unittest discover -s tests -p test_model_upload.py -v

コンテナ間接続を含む模擬試験には、評価・提出の接続試験と共通のイメージを使う。[ローカルイメージの準備](numerai-upload-authority.md#concrete-steps)

    $env:NUMERAI_DEPLOYMENT_RECEIVER_IMAGE = 'numerai-deployment-receiver:local'
    .\.venv\Scripts\python.exe -X utf8 -B -m unittest discover -s tests -p test_upload_authority_isolation.py -v

## Validation and Acceptance

認証情報とソケットがない環境で `verify` を実行し、`verified` と終了コード `0` を受け取ることを確かめる。署名、設定、パッケージ、提出先の不一致を拒否する。`send` の試験では、許可した評価接続と模擬通信からアップロードIDを受け取ると `tracking` になることと、送信権を得られない場合は非ゼロで終了し外部更新を始めないことを確認する。同じ要求を再実行しても登録処理は一度に限る。

## Idempotence and Recovery

`verify` は状態を変更しないので同じ資料を照合し直せる。`send` で既に送信権を使った要求は、評価側がその状態を保持する。相手の応答が途切れた場合は評価側の台帳と既知の遠隔IDを照合し、結果が不明な要求の再送を避ける。確認済みの ID がある要求は既存の遠隔照合に渡す。

## Artifacts and Notes

提出側には署名付き準備証明、発行者の検証用公開鍵、パッケージ、固定設定を置く。保護台帳と採点・レビュー資料は評価側で管理する。提出の認証情報は送信プロセスにだけ供給する。

## Interfaces and Dependencies

引数の順序は `python -m deployment.submit_model verify HANDOFF SIGNATURE EVALUATOR_PUBLIC_KEY PACKAGE SPEC REQUEST_ID MODEL_ID ROUND_NUMBER` と同じ位置引数を持つ `send`。`send` 用の追加引数は `--authority-socket PATH --evaluator-uid UID` とする。OpenSSH、既存の署名検証と送信ライブラリ、Linux の送信権確認サービスを使う。

2026-12-05 の更新では、提出前の検証、接続先の評価側による送信権取得、模擬登録と再実行の結果を記録した。
