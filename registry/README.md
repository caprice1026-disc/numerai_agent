# Experiment Registry

状態：SQLiteによるtrial、状態変更、attempt予約、artifact参照とhash照合、内容hashに基づくartifact実体保存を実装済み。外部job照合、孤立artifactの復旧とアクセス境界は未実装。

全trial、系譜、状態イベント、artifact、照会履歴を保存するschemaとwriterを置く。

SQLite実体や大きなartifactをGitへ入れない。完全保存領域と研究Agentに返すビューを分ける。

[設計文書](../docs/registry-and-memory.md)を参照。
