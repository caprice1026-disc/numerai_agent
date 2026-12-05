# Numerai Deployment

状態：Numeraiの公開状態取得、送信要求の台帳、LightGBM予測関数とpackage作成を実装した。公式commitのPython 3.13環境で合成モデルの推論を確認した。凍結した実候補と隔離jobで作成したpackageの来歴も再照合した。実送信と遠隔状態の確定は未実施。[実候補とpackageの照合](../.agent/isolated-package-binding.md)

既知の遠隔IDから、対象モデル・ラウンドの提出を読み直して観測を台帳へ保存できる。モデルアップロードは実行トリガーと提出のIDを相互に照合する。[遠隔IDからの再照合](../.agent/numerai-remote-reconciliation.md)

提出credentialを研究セッションに渡さない。アップロードIDだけで完了とせず、受理・割当・roundを追跡する。

提出準備では、隔離Holdoutの合格記録、署名付き独立レビュー、候補とパッケージを照合する。提出側が信頼する独立レビューの公開鍵を、照会前に評価側で登録した鍵と照合する。署名と採点受領書が一致したら、評価側の固定ラベルと保存予測から採点値を再計算する。[独立レビューの検証手順](../.agent/holdout-independent-review.md)・[採点結果の再照合](../.agent/holdout-metric-replay.md)

## 提出準備の引き渡し

評価台帳に記録された成果物のパスと Docker イメージを参照できる評価ホストで、準備済みの要求を再検証して証明を作る。提出準備時に使った独立レビューの公開鍵、証拠資料のハッシュを含む JSON、署名を指定する。台帳はレビューの署名対象のハッシュを保持する。公開鍵は発行担当者が信頼済みの設定から取得する。発行担当者は予定していたモデルとラウンドを確認してから、自身の鍵で証明に署名する。

```powershell
python -m evaluation.deployment_handoff protected.sqlite request-id reviewer.pub review-evidence.json review.sig handoff.json
ssh-keygen -Y sign -f evaluator.key -n numerai-agent-deployment-handoff-v1 handoff.json
```

提出担当者は証明、署名、パッケージを受け取る。事前に登録した発行者の公開鍵と、提出計画の要求 ID・モデル ID・ラウンドを自分の設定から指定する。検証に成功すると照合済みの JSON が表示される。

```powershell
python -m deployment.handoff handoff.json handoff.json.sig evaluator.pub candidate.pkl request-id model-id 1413
```

証明には提出先、候補と照会の識別子、設定・採点資料・パッケージのハッシュが入る。提出担当者は台帳やラベルを持たずに検証できる。発行後の露出やラウンドの受付状態は別途確認する。送信開始時は評価台帳の `claim_send` で採点、承認、露出、パッケージを再検証する。

受取環境の Linux コンテナで検証を試す手順は、[署名付き引き渡しの実行記録](../.agent/deployment-signed-handoff.md#concrete-steps) を参照。

## Classic モデル送信のローカル検証

ホスト推論用のモデルは、署名付き準備証明、別途指定した提出先、固定した設定とパッケージを照合し、現在の保護台帳で送信権を取得する。対象ラウンドの受付と PUT の成功を確認してから１回だけ登録を呼び、返されたアップロードIDを既存の遠隔照合へ渡す。送信権取得後に結果が不明になった要求は、再送せず照合を待つ。[モデル送信の実行計画](../.agent/numerai-model-upload-dispatch.md)

ここで扱うのは Classic のホスト推論に使うモデルの登録で、自前推論による CSV 提出は別経路である。送信ライブラリは、PUT の失敗や登録応答の途絶後に再送が始まらないことを含め、模擬通信で検証した。実運用には、保護台帳へ照会して送信権を取得できる構成、提出側の限定認証、送信先と割当の運用確認が必要になる。[Numerai Model Uploads](https://docs.numer.ai/numerai-tournament/submissions/model-uploads)

## 評価側からの送信権の取得

Linux では、`python -m evaluation.upload_authority` を評価側で起動し、提出側の `UploadAuthorityClient` を `send_model_upload` に渡す。接続先の評価側UIDと提出側UIDをそれぞれ固定し、専用の Unix ソケットで相互に照合する。提出側に渡すのは署名付き準備証明、パッケージ、接続に必要な設定である。評価側は保護台帳とレビュー資料を管理し、固定した１件の要求に対する送信権取得、アップロードID記録、結果不明の記録を扱う。[送信権を照合する手順](../.agent/numerai-upload-authority.md)

合成台帳を使った別々の非 root コンテナで、送信権の取得とアップロードIDの記録を確認した。提出側は評価台帳や保護資料を開けず、評価側の再起動後も同じ要求では再送しなかった。実運用の権限配置と限定認証、実アップロードは未検証である。[隔離試験の結果](../.agent/numerai-upload-authority.md#outcomes--retrospective)

[設計文書](../docs/numerai-integration.md)を参照。
