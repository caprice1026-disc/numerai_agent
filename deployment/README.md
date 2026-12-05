# Numerai Deployment

状態：Numeraiの公開状態取得、送信要求の台帳、LightGBM予測関数とpackage作成を実装した。公式commitのPython 3.13環境で合成モデルの推論を確認した。凍結した実候補と隔離jobで作成したpackageの来歴も再照合した。実送信と遠隔状態の確定は未実施。[実候補とpackageの照合](../.agent/isolated-package-binding.md)

NumerAPI/MCP adapter、モデル登録、提出、remote状態の照合を実装する。

提出credentialを研究セッションに渡さない。アップロードIDだけで完了とせず、受理・割当・roundを追跡する。

[設計文書](../docs/numerai-integration.md)を参照。
