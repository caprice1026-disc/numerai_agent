# Experiment Registry

状態：ディレクトリ雛形。実装はこれから。

全trial、系譜、状態イベント、artifact、照会履歴を保存するschemaとwriterを置く。

SQLite実体や大きなartifactをGitへ入れない。完全保存領域と研究Agentに返すビューを分ける。

[設計文書](../docs/registry-and-memory.md)を参照。
