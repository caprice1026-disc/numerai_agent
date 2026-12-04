# Codexの実行基盤とセッション制御

更新日：2026-12-05（日本時間）

状態：**公式仕様の調査と実装途中の設計**。Python SDK 0.174.0で3子スレッドのrole・親IDと独立Reviewerによるtoy課題を確認した。roleの指示文の実適用と情報境界は未検証。Numerai MCPへの認証付き直接接続は確認済み。toy SDKセッションではMCPを無効にし、一覧で確認している。

## 1. 採用する接続方法

Python Orchestratorから公式Python SDK `openai-codex` を利用する方針とする。公式文書によると、Python 3.10以上で利用でき、stable版が提供され、対応するCodex CLI runtimeが依存として固定される。SDKはローカルapp-serverをJSON-RPCで制御する。[公式SDK](https://learn.chatgpt.com/docs/codex-sdk)・[Python SDK Getting Started](https://github.com/openai/codex/blob/main/sdk/python/docs/getting-started.md)

| 接続方法 | 今回の用途 | 判断 |
|---|---|---|
| Python SDK | threadの作成、再開、structured output、stream、中断 | 第一候補 |
| `codex exec` | 単発jobと最初の疎通、CLIで完結する処理 | 小さな代替adapterとして利用可能 |
| app-server直接接続 | SDKで不足する低レベルのイベント・操作 | 必要な箇所だけ検討 |
| TypeScript SDK | TypeScript側にCodex制御を置く場合 | Python中心の初期実装には必須ではない |

公式app-server文書も、jobやCIの自動化にはSDK、独自クライアントへ認証・会話・承認UIまで組み込む場合にはapp-serverを案内している。[Codex App Server](https://learn.chatgpt.com/docs/app-server)

本プロジェクトではSDKとruntimeの採用版を同時に固定する。調査環境に入っていたalpha版をそのまま採用版とする方針ではない。

## 2. 確認したことと、まだ確認していないこと

### 2.1 ローカルで確認した範囲

調査時のCLIは `codex-cli 0.172.0-alpha.2` だった。以下のhelpとschema生成を確認した。

```text
codex --version
codex --help
codex exec --help
codex exec review --help
codex exec resume --help
codex app-server --help
codex app-server generate-json-schema --out <一時ディレクトリ>
```

これらの確認では、モデルへ推論を依頼せず、ログイン、MCPの追加、モデル提出を行っていない。生成schemaに項目が存在することと、実行中にそのイベントを確実に受信できることは別である。

### 2.2 実装時に確かめる範囲

- SDKが利用する固定runtimeで、三つのcustom roleが読まれること。
- 指示したnative subagentが実際に生成されること。
- 親・子・Reviewerのthread IDと正式な成果物が対応すること。
- 子threadを含むusageの取得範囲と重複計上の有無。
- 中断後に学習jobを含めて停止・回復できること。
- 実行環境でファイル、ネットワーク、MCPの制限が有効なこと。

この文書の設定・コードは仕様説明のための例であり、実行可能な基盤が既に導入されたことを示さない。

## 3. スレッドとターンの使い分け

SDKではThreadが会話状態、Turnがその会話中の一回の実行を表す。`thread.run()`は完了まで待ち、`thread.turn()`はstreamやinterruptに使うhandleを返す。[Python SDK FAQ](https://github.com/openai/codex/blob/main/sdk/python/docs/faq.md)

| 操作 | 意味 | 本プロジェクトでの用途 |
|---|---|---|
| `thread_start()` | 新しい会話を開始 | 研究run、独立Reviewer、Meta-Research |
| 同じthreadで`run()` | その会話を継続 | 現在の仮説の実装・修正 |
| `thread_resume()` | 保存した会話を再開 | 中断した研究runを同じ文脈で継続 |
| `thread_fork()` | 既存履歴を引き継いだ別thread | 必要な場合の研究分岐 |
| `thread.turn()` | 実行handleを取得 | 進捗記録、期限管理、steer、interrupt |

上記は公開SDKのAPIを基準にしている。[Python API Reference](https://github.com/openai/codex/blob/main/sdk/python/docs/api-reference.md)

### 3.1 研究runの制御

Pythonがrun IDとtrial IDを発行し、対応するthread IDを保存する。Codexへ渡すタスクには、目的、許可されたデータと変更範囲、参照artifact、出力形式、終了条件を含める。次の状態へ進めるかはPythonが判定する。

native subagentの生成は、Codexの親スレッドへ役割分担の条件を与えて行わせる設計とする。Python SDKに、任意のcustom roleを直接起動する汎用の`spawn_agent()`メソッドがあると仮定しない。実際のtool呼出と子threadを監査し、必要な分担が成立しなかった試行は、そのまま成功として扱わない。

### 3.2 独立Reviewer

Reviewerには新しい`thread_start()`を使う。`review/start`は指定されたthread上でレビューするので、このAPIを呼んだだけでは会話は独立しない。fresh threadを用意してからレビューを実行する。[App-serverのReview仕様](https://learn.chatgpt.com/docs/app-server)

`include_turns=False`や`excludeTurns=true`は、API応答へ過去のturnを含めるかどうかに関する指定である。resumeしたモデルの文脈を消すものではない。[公式SDK](https://learn.chatgpt.com/docs/codex-sdk)

新しいthreadも、同じfilesystemや設定を参照できる。そのためReviewerには専用の設定と凍結した資料を渡し、不要なmemoryや共有の研究ノートを参照させない。会話を分けること、プロセスを分けること、OSのアクセス権を分けることはそれぞれ別の操作である。

## 4. custom roleの定義

現行の公式手順では、project内の `.codex/agents/` にstandalone TOMLを置く。必須項目は`name`、`description`、`developer_instructions`である。個人用の場所は`~/.codex/agents/`。本プロジェクトでは再現可能性のため、採用する定義をリポジトリ内で版管理する案とする。[Subagents: Custom agents](https://learn.chatgpt.com/docs/agent-configuration/subagents)

文書内の設定例：

```toml
# 将来の .codex/config.toml
[agents]
enabled = true
max_concurrent_threads_per_session = 3
```

```toml
# 将来の .codex/agents/evaluator.toml
name = "evaluator"
description = "固定Python評価器の出力を分析する"
developer_instructions = """
正式なmetrics artifactを参照し、数値と解釈を分けて返す。
評価コード、split、予算、昇格条件を変更しない。
欠損や失敗はそのまま報告し、推定値を正式metricsにしない。
"""
```

`max_concurrent_threads_per_session`は親を除く同時子thread数の上限である。総agent数、総trial数、金額を制限する設定ではない。旧名`agents.max_threads`はlegacy aliasとして説明されている。[Subagents: Global settings](https://learn.chatgpt.com/docs/agent-configuration/subagents)

採用する役割は以下の三つとする。

| role | 主な仕事 | 数値・権限の扱い |
|---|---|---|
| `researcher` | 根拠を探し、検証できる仮説を作る | 許可された情報だけを用いる |
| `builder` | 仮説に対応するモデルコードを実装する | 正式な学習はrunner契約へ渡す |
| `evaluator` | 正式評価を解釈し、異常と次の案を示す | 採点や昇格条件を変更しない |

これらの名前は本プロジェクトの設計案であり、Codex組込みのrole名ではない。ReviewerとMeta-Researchの行動規約も将来定義するが、研究側と同じ親threadの子にするという意味ではない。

### 4.1 権限の継承

custom roleは親のsandbox、承認設定、provider、MCPを継承する。roleファイルに`sandbox_mode`や`mcp_servers`を書いても親の設定を置換できない。モデル設定や対応する機能の縮小は可能だが、役割の指示をOS権限の代わりにはしない。[公式の権限継承仕様](https://learn.chatgpt.com/docs/agent-configuration/subagents)

このため、研究用の親session自体にHoldout labelや提出credentialを渡さない。Fixed EvaluatorやDeploymentの権限は、研究sessionとは別の実行主体へ置く。[全体構成](architecture.md)・[評価とHoldout](evaluation-and-holdout.md)

### 4.2 履歴の引継ぎ

公開実装には、旧系統の`fork_context`と、新しい系統の`fork_turns`がある。後者の公開tool schemaでは`all`と`none`が示されている。role・モデル指定との組合せも変更され得るため、使用版が提供するtool schemaを確認する。[公開tool定義](https://github.com/openai/codex/blob/main/codex-rs/core/src/tools/handlers/multi_agents_spec.rs)・[V2 spawn実装](https://github.com/openai/codex/blob/main/codex-rs/core/src/tools/handlers/multi_agents_v2/spawn.rs)

初期設計では、子agentへ必要な仮説、artifact ID、制約、出力契約を短く渡す。長い会話履歴を無条件に全子へ複製することは前提にしない。実験の永続記憶はCodexの会話だけに置かず、RegistryとMemoryへ保存する。

## 5. Python SDK adapterの契約

### 5.1 公開APIで確認できた機能

| 機能 | 公開API上の名称 |
|---|---|
| 同期・非同期クライアント | `Codex` / `AsyncCodex` |
| 最終応答の構造化 | `thread.run(..., output_schema=...)` |
| 実行handle | `thread.turn(...)` |
| イベント | `TurnHandle.stream()` |
| 追加指示 | `TurnHandle.steer(...)` |
| 中断 | `TurnHandle.interrupt()` |
| 結果 | `TurnResult.status`, `error`, `final_response`, `items`, `usage` |
| sandboxの指定 | `Sandbox.read_only`, `Sandbox.workspace_write` |

名称と引数は[Python API Reference](https://github.com/openai/codex/blob/main/sdk/python/docs/api-reference.md)で確認した。実装時には採用SDKの型と署名を再確認する。

以下はAPIの関係だけを示す未実行の概念例である。role起動、権限境界、期限管理、再開処理を含む完成コードではない。

```python
from openai_codex import Codex, CodexConfig, Sandbox

with Codex(CodexConfig(cwd=project_dir)) as codex:
    research = codex.thread_start(
        cwd=project_dir,
        sandbox=Sandbox.workspace_write,
    )
    result = research.run(task_contract, output_schema=result_schema)

    reviewer = codex.thread_start(
        cwd=review_snapshot_dir,
        sandbox=Sandbox.read_only,
    )
    review = reviewer.run(review_contract, output_schema=review_schema)
```

モデルIDは設定から渡す。特定のモデル名をソースへ固定し、その利用権限が全環境にあるとは仮定しない。Reviewerの専用設定、read-only領域、ネットワーク制限は上の例とは別に用意する。

### 5.2 出力の受理

structured outputは形式を揃える接続点として使う。JSON Schemaに合うことだけで、実験が成功した、数値が正しい、提出が完了したとは判断しない。

adapterは少なくとも、実行状態、final responseの有無、構造、参照artifactの存在、trial IDの対応を検査する。数値はFixed Evaluatorの正式artifactと照合する。返却内容が不正なら失敗状態として記録し、定めた再試行回数の範囲で対応する。[研究ループ](research-loop.md)・[Registry](registry-and-memory.md)

### 5.3 外部情報の権限

SDKの`ExternalMessage`は、別agent、tool、アプリ由来の内容をtoolレベルの情報として渡すための型である。普通の文字列や`TextInput`はuser inputとして扱われる。[Python SDK FAQ](https://github.com/openai/codex/blob/main/sdk/python/docs/faq.md)

文献やMemoryから得た文章をそのまま新しいユーザー命令へ昇格させない。正規のタスクと権限を先に確立し、その後の研究証拠は外部内容として渡す。tool名が付いていることだけで、情報の正しさや送信者の権限が証明されるわけでもない。

## 6. CLIとapp-serverの位置付け

### 6.1 CLIでの最小接続

調査時のCLIと公式文書で、`--json`、`--output-schema`、`-o` / `--output-last-message`を確認した。[Non-interactive mode](https://learn.chatgpt.com/docs/non-interactive-mode)

```text
codex exec --json --output-schema schema.json -o result.json <task>
```

`--json`は進捗を含むJSONLイベント列、`--output-schema`は最終応答の形、`-o`は最終応答の保存先を指定する。用途が異なるため、最終JSONをイベントストリームと混同しない。公式文書には`thread.started`、`turn.completed`、`turn.failed`、`item.*`、`error`などが記載されている。

`--ephemeral`はsessionの永続化に関する指定であり、外部副作用やcredential利用を無効化する指定ではない。現行文書では古い`--full-auto`は非対応とされる。過去の実装例を転用する際は、そのまま実行せず採用版のhelpと照合する。[同公式文書](https://learn.chatgpt.com/docs/non-interactive-mode)

### 6.2 app-server

app-serverにはthread・turn・reviewの操作とイベントがあり、stdioでは改行区切りJSONを使う。今回の直接利用は必要な場合の補助経路とする。ネットワークへapp-serverを公開することは初期構成の前提にしない。[Codex App Server](https://learn.chatgpt.com/docs/app-server)

確認したprotocol上の接続点は、`thread/start`、`turn/start`、`turn/interrupt`、`review/start`、`thread/tokenUsage/updated`である。`turn/start.outputSchema`は最終応答のschemaに対応する。

## 7. 実際のサブエージェント生成を監査する

調査環境のCLIから生成したschemaには、次の項目があった。

| 項目 | ローカルschemaで確認した意味 |
|---|---|
| `Thread.parentThreadId` | subagentの親thread ID |
| `Thread.sessionId` | 同じsession treeの識別子 |
| `Thread.agentRole` | role名。optionalであり常に値があるとは限らない |
| `ThreadItem.type = collabAgentToolCall` | 協調toolの呼出項目 |
| `tool = spawnAgent` | 子agentの生成操作 |
| `senderThreadId` / `receiverThreadIds` | 操作元と対象thread |
| `status` | 呼出状態 |

これは**CLI `0.172.0-alpha.2`から生成したschemaに存在した項目**であり、全ての公開版で同名のイベントが必ず届くことを示すものではない。公式app-server文書に記載された`collabToolCall`と、ローカルschemaの`collabAgentToolCall`には名称差があった。[一般仕様の参照先](https://learn.chatgpt.com/docs/app-server)

採用版で実際の生成イベント、親子ID、role、完了結果を記録する。もしrootが単に「Research担当として考えました」と書くだけで子threadを作っていなければ、native分担の試験は不合格とする。roleのIDが取得できない版では、別の監査手段を決めるまで実装済みとしない。

## 8. 使用量・予算・停止

### 8.1 観測できる値

SDKには`usage`、CLIの完了イベントにはusage、app-serverには`thread/tokenUsage/updated`がある。ただし、root threadの値が全子thread分を自動的に含むことは、今回の調査では確認できなかった。[Python API Reference](https://github.com/openai/codex/blob/main/sdk/python/docs/api-reference.md)・[App Server](https://learn.chatgpt.com/docs/app-server)

SDKの`TurnHandle.stream()`は自身のturn IDへrouteされた通知を扱う。親のstreamだけで全子agentのusageを取得できるとは仮定しない。取得できなかった値は0として扱わず、未確定として保存する。

設計上は、run・trial・親子thread・turnの対応を記録する。累積totalをイベントごとに再加算しない。resumeや子agent再利用を含む小さな実行で、重複・欠落と集計期間を検証する。推論の設定モデルと、実際の各処理の使用量の記録も分ける。

### 8.2 外側で管理する上限

| 上限 | 管理する主体 |
|---|---|
| campaignの総試行数・総時間 | Python Orchestrator |
| 同時trial数 | Python Orchestrator |
| native子threadの同時数 | Codex設定と実行監査 |
| 1試行の時間、CPU、RAM、GPU | Training Runnerと外側の実行環境 |
| 修正・再試行の回数 | Python Orchestrator |
| Holdoutの照会回数 | Promotion Gate |
| 使用量と費用の見積もり・確定記録 | Pythonの予算台帳 |

LLMの使用量が遅れて届く場合、観測値が閾値に達してから止めるだけでは厳密な金額上限にならない。実行前の予算確保、同時数、期限、外部の利用上限を組み合わせる。未確認の金額上限APIが存在すると仮定して設計しない。

### 8.3 中断と再開

期限を超えたら`interrupt()`を要求し、完了・中断・失敗の結果を確認する。streamを閉じることとturnを止めることは別である。さらに、学習子processには独立した停止手段を持たせ、Codex側が終了しただけで計算が止まったとは扱わない。

再開時には、保存されたthread ID、trial ID、学習job ID、remote処理IDを照合する。結果待ちの処理を新規処理として再送して二重学習・二重提出を起こさない。具体的な状態遷移と回復は[研究ループ](research-loop.md)、費用項目は[Registry](registry-and-memory.md)に従う。

## 9. MCPの配置

研究用親sessionが持つMCPは、その子にも継承される。Numeraiへの投稿、任意GraphQL、Holdout全体のDiagnosticsを同じsessionへまとめて渡す設計にしない。

CodexのMCP設定には`enabled_tools`と`disabled_tools`があるが、これは公開toolの制限である。同じcredentialをshellから読めたり、別の汎用APIから同じ操作ができたりすれば、toolを隠すだけでは認可の分離にならない。[MCP設定](https://learn.chatgpt.com/docs/extend/mcp?surface=cli)・[Configuration Reference](https://learn.chatgpt.com/docs/config-file/config-reference)

研究側は文献と許可された研究情報、Deployment側は必要なscopeのcredentialを扱う。APIの具体的な操作、上流Skillの適合、remote状態は[Numerai連携](numerai-integration.md)で定義する。

## 10. 最初の疎通試験

1. SDK/runtime、role定義、出力schemaの版を記録する。
2. 安価なtoy課題でResearch・Builder・Evaluatorの実生成を確認する。
3. fixed evaluatorが作った正式artifactをEvaluatorが読み、数値を変更しないことを確認する。
4. 新規Reviewerへ凍結snapshotを渡し、研究threadの履歴を継承しないことを確認する。
5. 不正な出力、失敗、強制中断を状態として保存できることを確認する。
6. 親子usageとthread対応、timeout後の孤児process、再開時の二重実行を確認する。
7. Holdout、credential、ネットワーク再取得の境界を実行環境で確認する。

この試験が完了するまでは、roleの設定例やSDKの存在だけをもって研究ループが稼働したとは扱わない。残る決定事項は[検討事項](open-questions.md)、他の段階との順番は[実装計画](implementation-plan.md)を参照。
