# Codex SDKの役割分担を小さな課題で検証する

この計画は `PLANS.md` に従う生きた文書である。

## 目的

実際のResearch、Builder、Evaluatorの子スレッドと独立したReviewerを使い、機械検証できる結果を返せるか調べる。後の研究ループで必要な親子関係、停止、使用量の観測範囲を記録する。

## 進捗

- [x] (2026-12-05) Python SDK 0.174.0と同梱runtimeで単一スレッドの応答を確認した。
- [x] (2026-12-05) 役割定義、toy課題とSDKの監査コードを作った。
- [ ] 生成イベント、子のroleと親ID、別ReviewerのID、JSON結果を確認した。残りはrole定義の内容の実適用とReviewerの可視範囲の検証。
- [ ] 中断要求と終了状態を確認した。残りは外部jobの停止、異常出力、親子別usageと期限管理の検証。

## 発見

システムにある `codex` はalpha版だがPython SDKは対応する安定版runtimeを同梱する。新規threadで `OK` を受信できた。採用版の生成証拠は `collabAgentToolCall` のspawnではなく `subAgentActivity` のstarted/completedで観測された。名前だけではcustom roleの定義が適用された証拠にはならない。

## 判断の記録

2026-12-05。実データとNumerai認証を課題に渡さず、結果の形式だけでなく実際に生成された子スレッドの記録を確認する。Reviewerは履歴を引き継がない新規threadとする。個別roleによる命令はOS権限の代わりにはならない。

## 結果と振り返り

作業中。完了には使用量と停止を含む実測が必要。

## 背景と配置

`orchestrator/` はPython側の実行制御、`.codex/agents/` は役割ごとの定義、`tests/` は再実行できる契約試験を置く。子スレッドは親がCodexの協調機能を使って生成する独立した作業単位である。Reviewerは親の会話を継承しない新しいスレッドで、渡された成果物だけを検討する。

## 作業手順

採用runtimeのSDKと生成済み型を読み、親の結果に含まれる協調tool呼び出しと子IDを取り出す。Researchは仮説、Builderは簡単な変換、Evaluatorはその検証を担当させる。識別可能な役割が3つ生成され、JSON形式の結果が検証できたときだけ成功とする。Reviewerは別に `thread_start` で起動する。失敗、不明なusage、実際の中断を成功や0として扱わない。

## 実行手順

リポジトリ直下で `.venv/Scripts/python.exe -m unittest discover -s tests` を実行する。実SDKのtoy課題は `.venv/Scripts/python.exe -m orchestrator.sdk_probe` で実行し、親子IDと結果をGit管理外の `runs/` に記録する。入力に秘密や実データを含めない。各turnは120秒で中断を要求するが、SDKや外部processが中断に応答しない場合の強制停止は未実装で、実行の監視が必要。

## 検証と受入

実際の協調イベントで役割ごとの子IDが3つ見えること、Reviewerが別の新規threadであること、schema違反が拒否されることを確かめる。中断後のturnと外部processの状態を別々に確認する。スレッド分離はファイルやネットワークの権限制御を意味しない。

## 再実行と復旧

toy実行は認証と利用枠を使う。失敗した場合は実行履歴を残し、新しいrunとして再試行する。後続で実データに適用する前にOS等の境界を別途実証する。

## 証拠

SDK 0.174.0の単一threadは `completed` と `OK` を返した。toy課題は3つの別々の `subAgentActivity` のstarted/completedを記録し、親と別Reviewerはともに `{"result":5}` を返した。親のusageは観測されたが、子のusageは未確認。custom roleの適用、外部jobの停止、設定・共有memoryの隔離は未確認。

別途、開始直後の `interrupt()` は `no active turn` を返した。1秒待ってからの要求は正常に返り、turnの終端状態は `interrupted`、usageは未観測だった。外部jobが停止した証拠ではない。

期限付きのtoy probeを実SDKで再実行し、3子の開始・完了とReviewerを含めて正常終了した。模擬handleの自動試験では期限到達時に `interrupt` が呼ばれることを確認した。

SDKのthread readで3つの子の `agent_role` がそれぞれ `researcher`、`builder`、`evaluator`、`parent_thread_id` がすべて親のIDと一致することを確認した。roleファイル内の指示文が実際に読み込まれたことは未確認。

toy probeは保存された子のroleと親IDを毎回照合し、新規Reviewerには親とfork元がないことも検査する。子の表示名だけでは成功としない。

SDK toyの親とReviewerに対し、apps、plugins、browser、computer use、code modeとweb検索を無効化し、MCP一覧の全ページでサーバーがdisabledかつ公開tool等が空であることを確認した。設定しない場合は多数のアプリ連携が見えたため、検証に失敗した場合はturnを開始しない。これはMCPの可視性の確認であり、共有filesystemやshell、ネットワークの権限を隔離した証拠ではない。

## インターフェースと依存

`openai-codex==0.174.0` と同梱runtimeを使う。MCP一覧検査は固定版SDKの内部clientを利用するため、SDK更新時には互換性を再確認する。`orchestrator.sdk_probe` は各実行に異なるIDを付けてスレッドID、観測イベント、usage、結果を保存する。SDK実行時に秘密情報を成果物へ出力しない。

変更記録（2026-12-05）: 実際のイベント形式と未検証の条件を記録し、実行コマンドを追記した。

変更記録（2026-12-05）: turn中断の実測結果と未観測usageを追記した。

変更記録（2026-12-05）: 保存された子スレッドのroleと親IDの照合結果を追記した。

変更記録（2026-12-05）: toy probeのturn期限と中断要求を追加した。強制停止とは区別する。
