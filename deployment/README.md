# Numerai Deployment

状態：Numeraiの公開状態取得、送信要求の台帳、LightGBM予測関数とpackage作成を実装した。公式commitのPython 3.13環境で合成モデルの推論を確認した。凍結した実候補と隔離jobで作成したpackageの来歴も再照合した。実送信と遠隔状態の確定は未実施。[実候補とpackageの照合](../.agent/isolated-package-binding.md)

既知の遠隔IDから、対象モデル・ラウンドの提出を読み直して観測を台帳へ保存できる。モデルアップロードは実行トリガーと提出のIDを相互に照合する。[遠隔IDからの再照合](../.agent/numerai-remote-reconciliation.md)

提出credentialを研究セッションに渡さない。アップロードIDだけで完了とせず、受理・割当・roundを追跡する。

提出準備では、隔離Holdoutの合格記録、署名付き独立レビュー、候補とパッケージを照合する。評価側の固定ラベルと保存予測から採点値を再計算し、記録と一致することを確認する。信頼済みの評価者鍵は提出側の設定から与える。[独立レビューの検証手順](../.agent/holdout-independent-review.md)・[採点結果の再照合](../.agent/holdout-metric-replay.md)

[設計文書](../docs/numerai-integration.md)を参照。
