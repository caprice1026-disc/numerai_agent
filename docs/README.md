# 文書一覧

基準日：2026-12-05（日本時間）。このディレクトリは、Numeraiの最初の質問から、先行研究の調査、採用した構成、今後の実装条件までをまとめる。

**実装状況：学習・SDK疎通・ローカル推論を試験済み。実 Holdout、正式なメタ比較、Numerai への提出は未実施。**

## 読む順序

初めて読む場合は、[目的と範囲](project-scope.md) → [設計判断](decisions/README.md) → [構成](architecture.md) → [評価設計](evaluation-and-holdout.md) → [実装計画](implementation-plan.md)の順がよい。

## 全体設計と実装の準備

| 文書 | 内容 |
|---|---|
| [project-scope.md](project-scope.md) | 背景、目的、ユーザーの選択、現時点の成果物と対象外 |
| [architecture.md](architecture.md) | 図の全構成要素、3役と独立Reviewer、信頼境界、情報の流れ |
| [repository-layout.md](repository-layout.md) | 既存構成案 + docs/、各ディレクトリの役割と編集主体 |
| [codex-runtime.md](codex-runtime.md) | Python SDK、native subagent、独立session、usage、停止、検証事項 |
| [skills.md](skills.md) | 8種類のSkills仕様、roleとの違い、公式Skillの適合作業 |
| [implementation-plan.md](implementation-plan.md) | 段階ごとの成果物、実装順、完了条件 |
| [open-questions.md](open-questions.md) | 未確定の期間・予算・閾値・外部API仕様 |
| [decisions/README.md](decisions/README.md) | 採用済みの方針、具体化案、修正した前提 |

## Numerai・データ・評価

| 文書 | 内容 |
|---|---|
| [numerai-overview.md](numerai-overview.md) | 扱う銘柄、Classic/Signals、バックテストの意味、自己学習とホスト推論 |
| [data-and-metrics.md](data-and-metrics.md) | v6のdate・target・特徴量、LightGBM、Corr、NCORR、baseline |
| [evaluation-and-holdout.md](evaluation-and-holdout.md) | 4段階、purged walk-forward、成熟、レジーム、多重試行、Holdout制限 |
| [numerai-integration.md](numerai-integration.md) | NumerAPI・MCP、Diagnostics、モデル投入、実行制約、監視 |

## 研究ループ・記録・改善

| 文書 | 内容 |
|---|---|
| [research-loop.md](research-loop.md) | 仮説から採点・記録まで、状態遷移、停止、再試行 |
| [registry-and-memory.md](registry-and-memory.md) | 全実験の保存、系譜、artifact、digestと教訓、閲覧ビュー |
| [meta-research.md](meta-research.md) | Codexによる探索戦略・Skills改善、独立した能力評価、変更範囲 |
| [research/related-work.md](research/related-work.md) | autoresearch、RD-Agent、MLEvolverとその他の先行研究 |

## 根拠と履歴

| 文書 | 内容 |
|---|---|
| [conversation-coverage.md](conversation-coverage.md) | これまでの質問・要件と文書の対応、取りこぼし確認 |
| [sources.md](sources.md) | 一次資料、確認日、利用時の留意点 |
| [research/2026-12-05-implementation-research.md](research/2026-12-05-implementation-research.md) | 本リポジトリ作成前にまとめた詳細調査の保存版 |
| [assets/architecture-reference.png](assets/architecture-reference.png) | ユーザー提供の構成図 |

## 記述の区分

- **採用済み**：会話でユーザーが選択した方針。実装完了とは意味が違う。
- **提案・初期案**：採用方針をコードへ落とすための具体化。値や方式を確定していないものを含む。
- **確認済み仕様**：記載した一次資料・公開コード等で確認した事実。認証付きの実運用まで確認したとは限らない。
- **未確認・要検証**：実行環境・SDK版・データ・API応答で確認する必要がある事項。

日付付き調査記録より、現在の[設計判断](decisions/README.md)と各分野の設計文書を優先する。実装開始後も、観測した事実に合わせて文書と状態を更新する。
