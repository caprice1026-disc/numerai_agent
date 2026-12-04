# 会話の内容と文書の対応

この文書は、これまでの質問、採用した方針、調査で分かったことを、実装時に参照できる場所へ対応付ける。生の会話全文をそのまま保存するものではなく、意思決定と技術情報を整理して残す。

## 最初の質問と研究の目的

| 会話の項目 | 保存先 |
|---|---|
| 起点のNumerai Wiki、上位参加者の実装から学ぶ目的 | [project-scope.md](project-scope.md)、[related-work.md](research/related-work.md) |
| どのような銘柄を扱うか | [numerai-overview.md](numerai-overview.md) |
| 過去データをバックテストできるか | [numerai-overview.md](numerai-overview.md)、[evaluation-and-holdout.md](evaluation-and-holdout.md) |
| 学習とライブ投入をAPIで行えるか | [numerai-integration.md](numerai-integration.md) |
| Codex向けMCP導入スクリプト・Skills | [numerai-integration.md](numerai-integration.md)、[skills.md](skills.md) |
| 自己改善ML研究エージェントを作るための調査 | [related-work.md](research/related-work.md)、[詳細調査](research/2026-12-05-implementation-research.md) |

## 採用したアーキテクチャ

| 会話の項目 | 保存先 |
|---|---|
| 添付のResearch DirectorからLive Monitorまでの構成図 | [architecture.md](architecture.md)、[画像原本](assets/architecture-reference.png) |
| Python SDK + Research / Builder / Evaluatorの3役 | [codex-runtime.md](codex-runtime.md)、[architecture.md](architecture.md) |
| Reviewerは独立したCodexセッション | [codex-runtime.md](codex-runtime.md)、[research-loop.md](research-loop.md) |
| 数値計算、状態、予算、モデル昇格は通常のプログラム | [architecture.md](architecture.md)、[research-loop.md](research-loop.md) |
| Meta-ResearchもCodex | [meta-research.md](meta-research.md) |
| 固定評価・権限・予算を自己変更の対象外へ | [architecture.md](architecture.md)、[AGENTS.md](../AGENTS.md) |
| 以前のリポジトリ構成にdocs/を追加 | [repository-layout.md](repository-layout.md) |
| 8 Skillsの案を維持 | [skills.md](skills.md) |

## 評価・過学習対策

| 会話の項目 | 保存先 |
|---|---|
| 最も簡単なモデル・指標から開始 | [data-and-metrics.md](data-and-metrics.md)、[program.md](../program.md) |
| LightGBM + 日付別Numerai Corr | [data-and-metrics.md](data-and-metrics.md) |
| Training / Research Validation / Holdout / Liveの4段階 | [evaluation-and-holdout.md](evaluation-and-holdout.md) |
| Purged Walk-Forward Validation | [evaluation-and-holdout.md](evaluation-and-holdout.md) |
| target期間と学習・検証の情報漏洩防止 | [evaluation-and-holdout.md](evaluation-and-holdout.md)、[data-and-metrics.md](data-and-metrics.md) |
| 複数市場レジームでの評価 | [evaluation-and-holdout.md](evaluation-and-holdout.md) |
| 実験回数と多重検定 | [evaluation-and-holdout.md](evaluation-and-holdout.md)、[registry-and-memory.md](registry-and-memory.md) |
| 固定benchmarkとの比較 | [data-and-metrics.md](data-and-metrics.md) |
| 未成熟targetの除外 | [data-and-metrics.md](data-and-metrics.md)、[evaluation-and-holdout.md](evaluation-and-holdout.md) |
| 非公開の検証情報へのアクセス制限 | [evaluation-and-holdout.md](evaluation-and-holdout.md)、[architecture.md](architecture.md) |
| Sealed Holdoutの反復利用、照会制限、期間更新 | [evaluation-and-holdout.md](evaluation-and-holdout.md) |
| 公開validationを内部封印する限界、Diagnostics経由の露出 | [evaluation-and-holdout.md](evaluation-and-holdout.md)、[numerai-integration.md](numerai-integration.md) |
| CorrからNCORR・contributionへ段階的に拡張 | [data-and-metrics.md](data-and-metrics.md) |
| 予測スコアと売買損益・現行報酬の区別 | [numerai-overview.md](numerai-overview.md)、[data-and-metrics.md](data-and-metrics.md) |

## 自己改善・実験履歴・記憶

| 会話の項目 | 保存先 |
|---|---|
| Karpathy autoresearchの簡潔さ | [related-work.md](research/related-work.md)、[research-loop.md](research-loop.md) |
| RD-Agentの金融研究ループ | [related-work.md](research/related-work.md)、[research-loop.md](research-loop.md) |
| MLEvolverの記憶管理 | [related-work.md](research/related-work.md)、[registry-and-memory.md](registry-and-memory.md) |
| 全実験を残すRegistry | [registry-and-memory.md](registry-and-memory.md) |
| 個別実験の要約と教訓を分ける | [registry-and-memory.md](registry-and-memory.md) |
| AIDE / AIDE² / ML-Master / AI Scientist v2 / AIRA / MLE-bench / AlphaAgent / AlphaEvolve / Agent Improvement Loop | [related-work.md](research/related-work.md) |
| 検索可能な研究知識・Wikiと数値正本の分離 | [registry-and-memory.md](registry-and-memory.md) |
| メタ研究の同一予算比較と未使用課題 | [meta-research.md](meta-research.md) |

## 実装の具体化と訂正

| 会話の項目 | 保存先 |
|---|---|
| Codex role設定、thread、usage、中断、独立性 | [codex-runtime.md](codex-runtime.md) |
| NumerAPI `diagnostics()`、`model_upload()`、MCP scope | [numerai-integration.md](numerai-integration.md) |
| v6 date/ticker/Jupiter、旧Skill/旧eraとの違い | [data-and-metrics.md](data-and-metrics.md)、[skills.md](skills.md) |
| 子Agentの権限継承、共有memoryへの注意 | [codex-runtime.md](codex-runtime.md)、[architecture.md](architecture.md) |
| ホスト推論の資源・依存・ネットワーク制約 | [numerai-integration.md](numerai-integration.md) |
| 失敗・再試行・remote状態照合・ライブ監視 | [research-loop.md](research-loop.md)、[numerai-integration.md](numerai-integration.md) |
| 詳細設計前の技術検証と未確定事項 | [implementation-plan.md](implementation-plan.md)、[open-questions.md](open-questions.md) |
| 外部仕様の根拠と確認範囲 | [sources.md](sources.md)、[詳細調査](research/2026-12-05-implementation-research.md) |

古い説明の誤記をそのまま有効な手順として残さず、[設計判断](decisions/README.md)に修正内容を記録する。新しい事実が得られた際も、履歴と現在の有効な仕様を区別する。
