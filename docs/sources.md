# 出典と調査範囲

確認日：**2026-12-05（日本時間）**。公式文書、公開実装、原著論文を中心に確認した。外部の具体的な仕様の近くにも、各設計文書から出典を付けている。

## 確認したことと未実施のこと

文書・公開コード・論文の調査と、ローカルCodex CLI helpおよびapp-server schemaの静的な確認を行った。Codex SDKからのモデル呼出、大規模データ取得、モデル学習、認証付きNumerai Diagnostics、ライブ提出、ステーキング、各研究OSSの性能再現は実施していない。

上流のmain/masterとオンライン文書は変更される。以下のURLは資料への入口であり、実装の再現性を保証する固定revisionではない。実装時にはcommit、package、runtime、データsnapshotをmanifestへ記録する。論文の性能数値は元の課題・予算・評価条件に限定し、Numeraiの将来収益へ読み替えない。

[保存版の調査記録](research/2026-12-05-implementation-research.md)で使うS01–S32をそのまま引き継ぐ。現在の採用状態は[設計判断](decisions/README.md)を参照。

## 中核の一次資料

| ID | 一次資料 | 主な確認内容 |
|---|---|---|
| S01 | [Codex SDK](https://learn.chatgpt.com/docs/codex-sdk) | Python SDK、thread制御、runtime |
| S02 | [Codex Python API reference](https://github.com/openai/codex/blob/main/sdk/python/docs/api-reference.md) | run/turn/stream/interrupt、出力schema |
| S03 | [Codex Subagents](https://learn.chatgpt.com/docs/agent-configuration/subagents) | role TOML、継承、並行数 |
| S04 | [Non-interactive mode](https://learn.chatgpt.com/docs/non-interactive-mode) | exec、JSONL、最終出力 |
| S05 | [Codex App Server](https://learn.chatgpt.com/docs/app-server) | thread/turn/review/usage |
| S06 | [Build skills](https://learn.chatgpt.com/docs/build-skills) | Skillsの構成と読み込み |
| S07 | [Numerai Data](https://docs.numer.ai/numerai-tournament/data) | v6、日付、target、欠損 |
| S08 | [hello_numerai.ipynb](https://github.com/numerai/example-scripts/blob/master/numerai/hello_numerai.ipynb) | v6 baseline、日付評価、benchmark |
| S09 | [Correlation (CORR)](https://docs.numer.ai/numerai-tournament/scoring/correlation-corr) | Numerai Corrの定義 |
| S10 | [numerai_tools/scoring.py](https://github.com/numerai/numerai-tools/blob/master/numerai_tools/scoring.py) | CORR、NCORR、contributionの実装 |
| S11 | [numerai-tools CHANGELOG](https://github.com/numerai/numerai-tools/blob/master/CHANGELOG.md) | 中立化の修正 |
| S12 | [Numerai Scoring](https://docs.numer.ai/numerai-tournament/scoring) | v6 neutral指標、round、診断、成熟 |
| S13 | [Numerai Models](https://docs.numer.ai/numerai-tournament/models) | benchmarkと旧版の訓練説明 |
| S14 | [NumerAPI base_api source](https://numerapi.readthedocs.io/en/latest/_modules/numerapi/base_api.html) | diagnostics、model_uploadの定義 |
| S15 | [Numerai experiment-design Skill](https://github.com/numerai/example-scripts/blob/master/numerai/agents/skills/numerai-experiment-design/SKILL.md) | 旧版前提と反復指示 |
| S16 | [Model Uploads](https://docs.numer.ai/numerai-tournament/submissions/model-uploads) | callable、auto diagnostics、リソース |
| S17 | [Numerai API & MCP](https://docs.numer.ai/numerai-tournament/api) | MCP、scope、SDK、GraphQL |
| S18 | [Numerai Predict](https://github.com/numerai/numerai-predict) | ホスト実行環境 |
| S19 | [autoresearch program.md](https://raw.githubusercontent.com/karpathy/autoresearch/master/program.md) | 小さい変更範囲、固定予算、結果記録 |
| S20 | [RD-Agent(Q)論文](https://arxiv.org/abs/2505.15155) | 金融研究ループ |
| S21 | [RD-Agent rd_loop.py](https://github.com/microsoft/RD-Agent/blob/main/rdagent/components/workflow/rd_loop.py) | 段階別処理と履歴 |
| S22 | [RD-Agent model.py](https://github.com/microsoft/RD-Agent/blob/main/rdagent/app/qlib_rd_loop/model.py) | checkpoint、再開、反復・時間制御 |
| S23 | [MLEvolver論文本文](https://arxiv.org/html/2611.28244v1) | per-attempt folding、教訓管理、実験条件 |
| S24 | [AIDE²論文本文](https://arxiv.org/html/2609.26457v1) | 研究方法の評価と未使用課題 |
| S25 | [scikit-learn TimeSeriesSplit](https://scikit-learn.org/stable/modules/generated/sklearn.model_selection.TimeSeriesSplit.html) | sample単位gap、時系列分割 |
| S26 | [Numerai scoring definitions](https://docs.numer.ai/numerai-tournament/scoring/definitions) | target期間、return lag、data delay |
| S27 | [mlfinlab cross-validation interface](https://github.com/hudson-and-thames/mlfinlab/blob/master/mlfinlab/cross_validation/cross_validation.py) | label区間の重複purge。公開部分にはstubがあり、利用可能実装として推奨していない |
| S28 | [Generalization in Adaptive Data Analysis and Holdout Reuse](https://arxiv.org/abs/1506.02629) | 反復するholdout適応の問題 |
| S29 | [The Probability of Backtest Overfitting](https://www.davidhbailey.com/dhbpapers/backtest-prob.pdf) | 選択と過学習 |
| S30 | [The Deflated Sharpe Ratio](https://davidhbailey.com/dhbpapers/deflated-sharpe.pdf) | 多重試行、選択バイアス、非正規性 |
| S31 | [arch: Time-series bootstraps](https://bashtage.github.io/arch/bootstrap/timeseries-bootstraps.html) | block bootstrapと前提 |
| S32 | [statsmodels cov_hac](https://www.statsmodels.org/stable/generated/statsmodels.stats.sandwich_covariance.cov_hac.html) | 時系列相関に頑健な共分散推定 |

## 文書整備時に追加・補足した資料

同じ研究の論文本文、公式リポジトリ、運用文書など。確認した深さと本プロジェクトへの適用は、右列の文書に記載する。ユーザーのWikiは研究の背景資料、mdoの投稿は本人による当時の実践記録として扱う。

| 資料 | 参照先 | 説明する文書 |
|---|---|---|
| 論文 | [https://arxiv.org/abs/2502.13138](https://arxiv.org/abs/2502.13138) | [research/related-work.md](research/related-work.md) |
| 論文 | [https://arxiv.org/abs/2502.16789](https://arxiv.org/abs/2502.16789) | [research/related-work.md](research/related-work.md) |
| 論文 | [https://arxiv.org/abs/2504.08066](https://arxiv.org/abs/2504.08066) | [research/related-work.md](research/related-work.md) |
| 原著white paper | [https://arxiv.org/abs/2506.13131](https://arxiv.org/abs/2506.13131) | [research/related-work.md](research/related-work.md) |
| 論文 | [https://arxiv.org/abs/2506.16499](https://arxiv.org/abs/2506.16499) | [research/related-work.md](research/related-work.md) |
| 論文 | [https://arxiv.org/abs/2507.02554](https://arxiv.org/abs/2507.02554) | [research/related-work.md](research/related-work.md) |
| 論文本文 | [https://arxiv.org/html/2505.15155v2](https://arxiv.org/html/2505.15155v2) | [research/related-work.md](research/related-work.md) |
| Google DeepMindの公式発表 | [https://deepmind.google/blog/alphaevolve-a-gemini-powered-coding-agent-for-designing-advanced-algorithms/](https://deepmind.google/blog/alphaevolve-a-gemini-powered-coding-agent-for-designing-advanced-algorithms/) | [research/related-work.md](research/related-work.md) |
| 公式Cookbook | [https://developers.openai.com/cookbook/examples/agents_sdk/agent_improvement_loop](https://developers.openai.com/cookbook/examples/agents_sdk/agent_improvement_loop) | [meta-research.md](meta-research.md) |
| Signals Data | [https://docs.numer.ai/numerai-signals/data](https://docs.numer.ai/numerai-signals/data) | [data-and-metrics.md](data-and-metrics.md) |
| 公式FAQ | [https://docs.numer.ai/numerai-tournament/faq](https://docs.numer.ai/numerai-tournament/faq) | [numerai-integration.md](numerai-integration.md) |
| Submissions | [https://docs.numer.ai/numerai-tournament/submissions](https://docs.numer.ai/numerai-tournament/submissions) | [numerai-integration.md](numerai-integration.md) |
| 本人の投稿：Era-wise Time-series Cross Validation | [https://forum.numer.ai/t/era-wise-time-series-cross-validation/791](https://forum.numer.ai/t/era-wise-time-series-cross-validation/791) | [research/related-work.md](research/related-work.md) |
| 論文が示す実装 | [https://github.com/RndmVariableQ/AlphaAgent](https://github.com/RndmVariableQ/AlphaAgent) | [research/related-work.md](research/related-work.md) |
| 公式リポジトリ | [https://github.com/SakanaAI/AI-Scientist-v2](https://github.com/SakanaAI/AI-Scientist-v2) | [research/related-work.md](research/related-work.md) |
| 公式実装 | [https://github.com/WecoAI/aideml](https://github.com/WecoAI/aideml) | [research/related-work.md](research/related-work.md) |
| 公式リポジトリ | [https://github.com/facebookresearch/aira-dojo](https://github.com/facebookresearch/aira-dojo) | [research/related-work.md](research/related-work.md) |
| 公式README | [https://github.com/karpathy/autoresearch](https://github.com/karpathy/autoresearch) | [research/related-work.md](research/related-work.md) |
| 公式AGENTS.md | [https://github.com/numerai/example-scripts/blob/master/AGENTS.md](https://github.com/numerai/example-scripts/blob/master/AGENTS.md) | [numerai-integration.md](numerai-integration.md) |
| Model Upload Skill | [https://github.com/numerai/example-scripts/blob/master/numerai/agents/skills/numerai-model-upload/SKILL.md](https://github.com/numerai/example-scripts/blob/master/numerai/agents/skills/numerai-model-upload/SKILL.md) | [numerai-integration.md](numerai-integration.md) |
| 公開tool定義 | [https://github.com/openai/codex/blob/main/codex-rs/core/src/tools/handlers/multi_agents_spec.rs](https://github.com/openai/codex/blob/main/codex-rs/core/src/tools/handlers/multi_agents_spec.rs) | [codex-runtime.md](codex-runtime.md) |
| V2 spawn実装 | [https://github.com/openai/codex/blob/main/codex-rs/core/src/tools/handlers/multi_agents_v2/spawn.rs](https://github.com/openai/codex/blob/main/codex-rs/core/src/tools/handlers/multi_agents_v2/spawn.rs) | [codex-runtime.md](codex-runtime.md) |
| Python SDK FAQ | [https://github.com/openai/codex/blob/main/sdk/python/docs/faq.md](https://github.com/openai/codex/blob/main/sdk/python/docs/faq.md) | [codex-runtime.md](codex-runtime.md) |
| Python SDK Getting Started | [https://github.com/openai/codex/blob/main/sdk/python/docs/getting-started.md](https://github.com/openai/codex/blob/main/sdk/python/docs/getting-started.md) | [codex-runtime.md](codex-runtime.md) |
| MLE-bench | [https://github.com/openai/mle-bench](https://github.com/openai/mle-bench) | [meta-research.md](meta-research.md) |
| 著者が投稿した論文ページ | [https://huggingface.co/papers/2611.28244](https://huggingface.co/papers/2611.28244) | [research/related-work.md](research/related-work.md) |
| Configuration Reference | [https://learn.chatgpt.com/docs/config-file/config-reference](https://learn.chatgpt.com/docs/config-file/config-reference) | [codex-runtime.md](codex-runtime.md) |
| MCP設定 | [https://learn.chatgpt.com/docs/extend/mcp?surface=cli](https://learn.chatgpt.com/docs/extend/mcp?surface=cli) | [codex-runtime.md](codex-runtime.md) |
| LLM Wikiの記事 | [https://llmwiki-public-blume.workspace-705220.chatgpt.site/inbox/financial-ml/numerai](https://llmwiki-public-blume.workspace-705220.chatgpt.site/inbox/financial-ml/numerai) | [project-scope.md](project-scope.md) |
| 公式データページ | [https://numer.ai/data](https://numer.ai/data) | [data-and-metrics.md](data-and-metrics.md) |
| install-mcp.sh | [https://numer.ai/install-mcp.sh](https://numer.ai/install-mcp.sh) | [numerai-integration.md](numerai-integration.md) |
| prepare.py | [https://raw.githubusercontent.com/karpathy/autoresearch/master/prepare.py](https://raw.githubusercontent.com/karpathy/autoresearch/master/prepare.py) | [research/related-work.md](research/related-work.md) |
| API Reference | [https://rdagent.readthedocs.io/en/latest/api_reference.html](https://rdagent.readthedocs.io/en/latest/api_reference.html) | [research/related-work.md](research/related-work.md) |
| Finance Quant Agent | [https://rdagent.readthedocs.io/en/latest/scens/quant_agent_fin.html](https://rdagent.readthedocs.io/en/latest/scens/quant_agent_fin.html) | [research/related-work.md](research/related-work.md) |

## 外部文書間の差がある箇所

- v6のdate / ticker / Jupiterと、旧era / v5.3 / Ender / BMCを使うSkill・サンプルを分ける。
- SDKに残る旧diagnostics fieldと、現在のneutral指標を実schemaで照合する。
- Numerai roundごとのscore configurationと、その時点の報酬設定を保存する。
- Codexの文書と採用runtimeのイベント・schemaを照合する。
- MLEvolverは論文の機構を確認したが、公式の実行可能なリポジトリは特定できていない。

これらの差は推測で埋めず、[未確定事項](open-questions.md)の確認計画へ引き継ぐ。
