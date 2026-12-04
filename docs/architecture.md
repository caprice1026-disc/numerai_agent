# 全体アーキテクチャ

更新日：2026-12-05（日本時間）

状態：**採用方針と実装前の設計**。この文書にあるサービス、サブエージェント、データ境界は、現段階では稼働していない。

## 1. 目的と採用した方針

`numerai_agent` は、Numeraiのデータで予測モデルを研究し、実験の成功・失敗を次の研究へ反映するための研究ラボである。最終的には、モデルに加えて、仮説の選び方、実験手順、記憶の使い方も比較・改善できる状態を目指す。

ユーザーが選んだ構成は、Python Orchestratorが全体を管理し、CodexのネイティブサブエージェントへResearch・Builder・Evaluatorを分担する形である。Reviewerは研究セッションから会話履歴を引き継がない新規Codexセッション、将来のMeta-ResearchもCodexを用いる。

数値計算、実験の状態、予算、データ分割、Holdoutへの照会、モデルの昇格条件は通常のプログラムが管理する。Evaluatorという名前には、以下の二つを含める。

- **Fixed Evaluator**：固定したPythonプログラム。予測表を検査し、正式な数値を計算する。
- **Evaluator Agent**：Codexサブエージェント。正式な数値を読み、変化や異常を解釈する。

この分担は、ユーザーが希望した三役のエージェント構成と、評価基盤を変更対象から外す方針を両立するための設計である。Codexが実行を支援できる範囲と設定の継承は、[公式Subagents文書](https://learn.chatgpt.com/docs/agent-configuration/subagents)と[公式Python SDK](https://learn.chatgpt.com/docs/codex-sdk)で確認している。実行上の詳細は[Codex実行基盤](codex-runtime.md)を参照。

## 2. ユーザーが選んだ構成図

![研究ラボの構成方針。Research Director、研究と実装、固定評価、独立レビュー、記憶、昇格、Numerai連携、将来のメタ研究を分離する。](assets/architecture-reference.png)

この図は、会話で合意した構成を残した参照図である。詳細設計では、図のEvaluatorを前述の二つへ分け、Builderが作るコードを実行するTraining Runnerを明示する。画像中の「固定された評価基盤・権限管理・予算制御」は、研究エージェント自身が変更して採点条件を緩めることができない領域として扱う。

## 3. コンポーネントと責任

| コンポーネント | 実行主体 | 主な入力 | 主な出力・判断 |
|---|---|---|---|
| Research Director | Python Orchestrator | 研究条件、残予算、実験台帳、固定ルール | 次の処理の開始、停止、再試行、候補の凍結 |
| 研究用の親スレッド | Codex | Orchestratorが発行したタスク契約 | サブエージェントへの分担と結果の取りまとめ |
| Research Agent | Codexサブエージェント | 文献、閲覧可能な過去実験、現在の研究目的 | 仮説、根拠、変更する要素、比較方法 |
| Builder Agent | Codexサブエージェント | 仮説、変更範囲、実験契約 | モデルコードと設定の候補、実行要求 |
| Training Runner | 制限付きPython実行環境 | 凍結した候補コード、許可されたデータ、計算予算 | 学習済みモデル、予測表、実行記録 |
| Fixed Evaluator | 固定Pythonプログラム | 予測表、正解、日付・銘柄集合、評価仕様 | 正式metrics、入力検査結果、評価失敗状態 |
| Evaluator Agent | Codexサブエージェント | 正式metrics、許可されたログ、baselineとの差 | 解釈、異常の指摘、次の実験案 |
| Reviewer | 新規Codexセッション | 候補snapshot、仮説、正式metrics、再現手順 | 再現性・リーク・実装上の問題のレビュー |
| Experiment Registry | Pythonと永続ストレージ | 全試行と成果物、親子関係、処理状態 | 履歴、再開に必要な状態、検索用のビュー |
| Research Memory | 保存・検索プログラムとCodex | 閲覧可能な実験の証拠、文献、レビュー | 個別実験のdigest、条件付きの教訓、手順の候補 |
| Promotion Gate | 固定Pythonプログラム | 凍結候補、事前に定めた条件、残照会枠 | Holdoutの照会可否、昇格適格性 |
| Deployment | PythonとNumerai用adapter | 許可されたモデル成果物、提出設定 | remote処理ID、割当・提出状態 |
| Live Monitor | Pythonとスケジューラ | round、モデル版、提出状態、確定成績 | 欠落・実行失敗・性能変化の記録 |
| Meta-Research | 独立Codexセッションと固定評価 | 研究方法の履歴、同予算の比較課題 | 研究手順、探索、記憶検索の変更案 |

Research Directorと研究用親スレッドは別の責任を持つ。Codexの親スレッドが仮説や次の一手を提案しても、処理を開始できるか、予算が残っているか、Holdoutへ進めるかはPythonが判断する。

RegistryとMemoryも分ける。Registryは実験の事実を残し、Memoryはその中から研究に必要な情報を取り出す。LLMの要約が変わっても、元の予測表や正式metricsを上書きしない。詳しくは[Registryと研究記憶](registry-and-memory.md)を参照。

## 4. 通常の研究とモデルの昇格を分ける

### 4.1 反復する研究ループ

1. Pythonが研究条件と予算を確認し、試行IDを発行する。
2. Researchが仮説と比較方法を作る。
3. Builderが許可されたモデルコード・設定を変更する。
4. Pythonがコードと入力条件を凍結し、Training Runnerを起動する。
5. Fixed Evaluatorが予測表を検査し、正式な採点を行う。
6. Evaluator Agentが結果を分析する。
7. fresh Reviewerがコードと証拠を独立した会話で確認する。
8. Registryへ結果を残し、許可された知見をMemoryへ反映する。

試行が失敗した場合も、開始した事実、失敗箇所、費用、再試行との関係を残す。途中で候補を打ち切ったことも研究履歴の一部である。詳細な状態遷移は[研究ループ](research-loop.md)を参照。

Research、Builder、Evaluatorは前段階の結果に依存する。三役を分離することと、常に三役を同時に走らせることは同じではない。最初は学習ジョブを一つずつ実行し、文献調査、独立候補の分析、ログ調査など、依存がない処理から並列化する。

### 4.2 昇格とライブ評価

反復研究から選んだ候補は、モデル重み、前処理、特徴量、予測の後処理、アンサンブル比率まで凍結する。Promotion Gateが照会条件を確認し、独立した評価を経て、運用方針に従ってDeploymentへ渡す。

Research Validationでの「改善を保持する」という判断と、Numeraiへモデルを投入する判断は別の操作にする。過去の研究スコアだけでライブ性能が保証されたとは扱わない。提出を受理された事実、モデル推論の成功、将来の予測成績が確定した事実も分けて記録する。詳しくは[Numerai連携](numerai-integration.md)を参照。

## 5. 情報と実行権限の境界

### 5.1 会話の分離とアクセス制御

Codexのサブエージェントは、親のsandbox、承認設定、provider、MCP設定を継承する。custom agentの指示だけでは独立した読み取り専用sandboxや秘密データのアクセス境界を作れない。[公式の継承仕様](https://learn.chatgpt.com/docs/agent-configuration/subagents)

そこで、次の四つを分ける設計を採用する。

| 領域 | 持たせる情報 | 主な制御 |
|---|---|---|
| 研究領域 | 許可されたTraining/Research Validation、文献、実験の公開ビュー | 変更できるコード、ネットワーク、閲覧範囲を実行環境で制限 |
| 計算領域 | 対象試行のコード、入力データ、モデル成果物 | CPU/RAM/時間、入出力、依存関係を固定 |
| 信頼側の評価・制御領域 | 正式評価器、Holdout label、照会台帳、昇格条件 | 研究コードから更新できない所有者・実行環境で管理 |
| 提出領域 | 許可された成果物、Numeraiの限定credential | 投稿操作とremote状態の管理を限定 |

これは最初から四つの大規模サービスを立てるという意味ではない。単一ホストで始める場合も、プロセス、コンテナ、mount、実行ユーザー、認証情報の渡し方で同じ責任境界を実現する。物理構成は実装時に検証する。

### 5.2 Holdoutを研究領域へ戻さない

Holdoutのラベルを作業ディレクトリから隠しても、同じ公開データを自由に再取得できるなら封印にならない。研究セッションには任意のデータ取得経路を残さず、文献を管理されたretrieval brokerまたは事前取得資料から渡す案とする。広いweb探索が必要なら、文献調査専用の別セッションから許可した資料を戻す。

評価結果の流出経路はファイルだけではない。Diagnostics、共有cache、ログ、Reviewerへの資料、検索用Memory、LLM Wikiを通じて既に見た期間も管理する。全試行を完全保存する領域と、研究側が自由に検索できるビューを分ける。具体策は[評価とHoldout](evaluation-and-holdout.md)を参照。

### 5.3 生成コードを正解データと同じプロセスで実行しない

Holdout推論では、隔離された推論プロセスへ特徴量を渡し、数値の予測表を回収する。正解を持つFixed Evaluatorは、予測表を検査して採点する役割に限定し、候補のPythonコードやpickleを読み込んで実行しない。

同様に、学習runnerへCodexの認証情報やNumeraiの投稿credentialを渡す必要はない。提出credentialを持つDeploymentは、研究コードを自由に実行する環境と分ける。

## 6. Reviewerの独立性

Reviewerは、研究中の会話を`resume`したり`fork`したりせず、`thread_start`で新しい会話を始める。app-serverの`review/start`は指定されたthreadで動くため、その呼出だけでは新しい独立会話にならない。[公式app-server仕様](https://learn.chatgpt.com/docs/app-server)

渡すものは、凍結したコード、仮説、データmanifest、正式metrics、再現手順である。Builderの会話全体や「採用すべきだ」という主張は必須入力にしない。

新しいthreadでも、共通AGENTS.md、Skills、memory、MCPが環境から再び参照される場合がある。Reviewer専用設定と資料snapshotを用い、必要な範囲だけを見せる。この方法で会話上の先入観を減らせるが、同じ基盤モデルが持つ誤りまで統計的に独立にできるとは主張しない。

## 7. 自己改善の範囲

| 段階 | 改善対象 | このプロジェクトでの扱い |
|---|---|---|
| モデルの改善 | 特徴量、学習方法、正則化、モデル構造 | 最初の研究ループで扱う |
| 研究方法の改善 | 仮説選択、実験計画、教訓の検索、Skills | 記録基盤を作り、比較可能な形で順に追加する |
| 研究システムの改善 | 探索戦略、記憶機構、実行基盤の一部 | Meta-Researchとして独立評価後に扱う |

ここでの自己改善は、Codexの基盤モデル自体を追加学習するという意味ではない。モデル研究の成果物と、研究を進める手順やソフトウェアを改善する。

Karpathy autoresearchからは変更範囲の限定と短い反復、RD-Agentからは仮説・開発・実行・feedbackの分離、MLEvolverからは実験ごとのdigestと必要時の詳細参照を取り込む方針である。各OSSを丸ごと導入することは前提にしない。根拠と適用範囲は[研究ループ](research-loop.md)、[研究記憶](registry-and-memory.md)、[Meta-Research](meta-research.md)、[出典一覧](sources.md)で扱う。

Meta-Researchも、評価器、Holdoutのアクセス条件、予算上限、昇格条件を自分の試験中に変更できる主体にはしない。評価の基準を変更する必要がある場合は、別の設計変更として版を更新し、過去の実験と区別する。

## 8. 初期実装で小さく保つもの

小さなLightGBMと日付ごとのNumerai Corrから始める方針は採用済み。数値small set、具体的なデータ版、target、期間、パラメータ、閾値は実装前に確定する。この研究上の主目的は、現行の報酬やライブcontributionの直接最適化と同じ意味ではない。[データと評価指標](data-and-metrics.md)

同様に、次の初期値は性能計測後に決める。

- 1試行とcampaign全体の計算時間・費用。
- メモリ上限と学習ジョブの並列数。
- Research ValidationとHoldoutの期間。
- 候補の改善採用・昇格の閾値。
- Meta-Researchの比較課題と合格条件。

最初の技術検証は、toy課題でのnative role生成、fresh Reviewer、正式metricsの受け渡し、強制中断、再開時の重複防止、Holdoutの境界である。段階は[実装計画](implementation-plan.md)、未確定事項は[検討事項](open-questions.md)にまとめる。

## 9. ディレクトリへの対応

| 場所 | 役割 |
|---|---|
| `orchestrator/` | 状態、予算、Codex adapter、job管理 |
| `research/` | 仮説、文献、実験計画 |
| `models/` | 研究で変更するモデルコード |
| `evaluation/` | 分割、固定採点、予測表の検査 |
| `registry/` | 実験台帳と成果物参照 |
| `memory/` | digest、教訓、検索 |
| `deployment/` | Numeraiへの提出とremote状態管理 |
| `monitoring/` | 提出・実行・確定成績の監視 |
| `meta_research/` | 研究方法の変更案と比較 |
| `.codex/agents/` | Codexの役割定義を将来置く場所 |
| `.agents/skills/` | 再利用手順を将来置く場所 |

ディレクトリの存在は機能の実装完了を意味しない。roleファイル、実行可能なSkills、評価コード、実験状態機械を導入する段階では、この文書と[Codex実行基盤](codex-runtime.md)・[Skills仕様](skills.md)の契約を確認する。
