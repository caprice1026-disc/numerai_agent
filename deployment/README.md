# Numerai Deployment

状態：Numeraiのuploadとsubmissionを読み取るadapterを実装し、実アカウントの空の応答を確認済み。提出と復旧の管理は未実装。

NumerAPI/MCP adapter、モデル登録、提出、remote状態の照合を実装する。

提出credentialを研究セッションに渡さない。アップロードIDだけで完了とせず、受理・割当・roundを追跡する。

[設計文書](../docs/numerai-integration.md)を参照。
