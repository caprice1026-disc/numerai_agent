# Numerai Deployment

状態：Numeraiのuploadとsubmissionを読み取るadapterと送信要求の台帳を実装し、実アカウントの空の応答を確認済み。package照合、実送信と遠隔terminal判定は未実装。

NumerAPI/MCP adapter、モデル登録、提出、remote状態の照合を実装する。

提出credentialを研究セッションに渡さない。アップロードIDだけで完了とせず、受理・割当・roundを追跡する。

[設計文書](../docs/numerai-integration.md)を参照。
