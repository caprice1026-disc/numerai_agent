# 関連研究と採用する機構

確認日：2026-12-05（日本時間）

状態：一次資料に基づく調査記録。記載したOSSの導入・性能再現は未実施。

## 1. この調査の使い方

本プロジェクトは、**autoresearchの小さい実験単位、RD-Agentの金融研究ループ、MLEvolverの個別実験記憶**を組み合わせる。以下の「本プロジェクトへの適用」は設計判断であり、論文がNumeraiで有効性を実証したという意味ではない。

コードや論文が公開されていること、実際にインストール可能であること、当プロジェクトで再現できることを区別する。確認した範囲も併記する。採用するSDK・モデル・データの仕様は、[Codex実行基盤](../codex-runtime.md)、[データと指標](../data-and-metrics.md)、[出典一覧](../sources.md)を参照。

## 2. 一覧と優先順位

| 研究・実装 | 確認範囲 | 利用する考え方 | 本プロジェクトでの位置付け |
|---|---|---|---|
| Karpathy autoresearch | 公式README・実験指示・評価準備コード | 小さい変更範囲、固定予算、ベースライン比較 | 初期設計の参考 |
| RD-Agent(Q) | 論文本文・公式API・研究ループの実コード | 仮説→実験契約→実装→実行→分析→記録 | 初期設計の参考 |
| MLEvolver | 論文本文。公式実行可能リポジトリは未確認 | 個別digestと元記録の再取得、教訓の選択 | 初期の記憶設計の参考 |
| AIDE | 論文要旨・公式リポジトリ | コード候補の木探索、作成・修正・改善 | 系譜を保存し、探索の高度化は後段 |
| AIDE² | 論文本文 | 同予算で研究方法を比較する外側のループ | 将来のメタ研究 |
| ML-Master | 論文要旨 | 並行した探索経路から必要な経験を選択 | 将来の記憶・探索比較 |
| AI Scientist-v2 | 論文情報・公式README | 実験管理、段階的な探索、研究記録 | 将来の実験管理比較 |
| Meta AI Research Agents / AIRA-dojo | 論文要旨・論文が示す公式リポジトリ | 探索方策と変更操作を独立に比較 | 将来の探索比較 |
| MLE-bench | OpenAI公式リポジトリ | エージェント能力の課題別・外部評価 | メタ研究の評価設計の参考 |
| AlphaAgent | 論文要旨・論文が示す実装 | ファクターの類似性、仮説整合性、複雑さ | 金融固有の補助的な視点 |
| AlphaEvolve | 原著white paper要旨・公式発表 | 実行可能な候補と数値評価器による進化探索 | 将来の探索比較 |
| OpenAI Agent Improvement Loop | 公式Cookbook本文 | trace→feedback→eval→改善作業への引継ぎ | メタ研究の記録・回帰評価の参考 |

## 3. 初期設計の中心となる3件

### 3.1 Karpathy autoresearch

公式実装では、モデル側の `train.py` を変更し、データ準備と評価を担う `prepare.py` を固定する。最初にベースラインを実行し、一定時間の訓練後に結果を記録して変更の保持・棄却を決める。確認した版の訓練予算は300秒であり、初期化・コンパイル等はその外側にある。これは単一GPUでのLLM訓練の実験設定である。[公式README](https://github.com/karpathy/autoresearch)・[program.md](https://raw.githubusercontent.com/karpathy/autoresearch/master/program.md)・[prepare.py](https://raw.githubusercontent.com/karpathy/autoresearch/master/prepare.py)

**採用する設計判断：** 変更範囲を絞り、固定した条件で小さな実験を反復する。NumeraiのCPU LightGBMに必要な時間はベースライン計測後に決める。継続・停止はPythonの予算管理が制御する。

元の指示では改善しない変更に対してGitの状態を戻す。本プロジェクトでは、棄却した候補のコードも残し、最良候補への参照だけを変更する。過去の試行数、原因調査、再現、アンサンブル候補の評価に必要なためである。

### 3.2 RD-Agent(Q)

論文は、仕様化・仮説合成・実装・検証・分析をつなぐ金融研究ループを提案する。公式 `RDLoop` の実装にも実験生成、実装、実行、feedback、recordの分離がある。モデル研究の起動処理はcheckpointの読み込み、step数、loop数、総時間の指定を扱う。[論文本文](https://arxiv.org/html/2505.15155v2)・[rd_loop.py](https://github.com/microsoft/RD-Agent/blob/main/rdagent/components/workflow/rd_loop.py)・[model.py](https://github.com/microsoft/RD-Agent/blob/main/rdagent/app/qlib_rd_loop/model.py)

公式APIでは、仮説、実験、フィードバック、親子関係を持つTrace、親候補の選択などが区別されている。これらは研究状態を会話だけで保持しない設計の参考になる。[API Reference](https://rdagent.readthedocs.io/en/latest/api_reference.html)

**採用する設計判断：** 仮説を、変更範囲・データ・比較条件を備えた実験契約へ変換してからBuilderへ渡す。数値は固定Python評価器が計算し、Codexは解釈と次の仮説を担当する。

公式金融シナリオはQlib、CSI300、独自の特徴量・売買バックテストなどを前提とする。本プロジェクトではそれらを丸ごと取り込まず、Numeraiの予測表とスコアに対応するadapterを設計する。論文のバックテスト結果をNumeraiでの期待収益として扱わない。[Finance Quant Agent](https://rdagent.readthedocs.io/en/latest/scens/quant_agent_fin.html)

### 3.3 MLEvolver

原著は *Demystifying the Autoresearch Harness: How Context and Skills Shape Self-Evolving Agents*（2026-11-20）。Context Foldingは、実験ごとに短い記録を保ち、選んだ実験を詳細まで展開する方式である。Skill Deletionは未選択の教訓を活動中のカタログから外すが、実験履歴とstanding rulesを削除しない。ここでいうSkillはタスク固有の再利用可能な教訓である。[論文本文](https://arxiv.org/html/2611.28244v1)

**採用する設計判断：** 元の証拠、個別digest、教訓、Codexの手順Skillを分ける。教訓は適用条件と根拠を持たせ、古いものを検索対象から退避できるようにする。金融では過去の局面に対応した教訓が再び有用になる可能性があるため、原記録は削除しない。

以前の説明にあった「最大19.2%改善」はKernelBenchの幾何平均高速化指標であり、Numeraiの予測精度ではない。72.7%のメダル率はMLE-Bench Liteの22課題中16課題という結果であり、統合システムの比較では32Kのcontext上限と100反復という条件が設定されている。この値を一般的な成功確率や、Numeraiの予算推奨値として扱わない。金融の時系列外検証での改善は今回確認していない。[論文本文](https://arxiv.org/html/2611.28244v1)

公式の実行可能リポジトリは、確認した論文・著者投稿・検索結果からは特定できなかった。依存パッケージとして導入済みとは扱わず、記憶管理の機構を小さく参考実装する。[著者が投稿した論文ページ](https://huggingface.co/papers/2611.28244)

## 4. 探索と自己改善の追加候補

### 4.1 AIDE

*AIDE: AI-Driven Exploration in the Space of Code* は、ML開発をコードの最適化問題として扱い、候補を木として探索する。公式AIDE MLは作成・デバッグ・改善を行う研究用実装である。[論文](https://arxiv.org/abs/2502.13138)・[公式実装](https://github.com/WecoAI/aideml)

本プロジェクトでは最初から複雑な探索器を実装せず、親実験IDと全候補を保存して、後から木探索へ移行できるようにする。多くの候補を保持することは多重試行を免除するものではなく、探索方策を変えた場合も同じ予算と検証条件で比較する。

### 4.2 AIDE²

*Recursive self-improvement of AI research agents* は、研究エージェントの実行基盤を変更する外側のループと、個別課題を解く内側のループを分ける。内側が見る指標とは別の評価と、選択に使わなかった課題で一般化を確認している。[論文本文](https://arxiv.org/html/2609.26457v1)

本プロジェクトでは、研究方針や検索方法の候補版を別runで比較する参考にする。モデルのHoldoutをメタ研究にも共用せず、別の研究能力評価を設計する。エージェント自身のコード変更によって、評価器や予算上限まで変更可能にすることは採用しない。

### 4.3 ML-Master

*ML-Master: Towards AI-for-AI via Integration of Exploration and Reasoning* は、並行した解法の探索経験を選択的な記憶として利用する研究である。今回確認したのは2025-06-19公開の原著要旨であり、手元でのコード実行は行っていない。[論文](https://arxiv.org/abs/2506.16499)

本プロジェクトへの適用候補は、複数のモデル系統が増えた際に、すべてのログを各エージェントへ渡すのではなく、現在の仮説に関係する経験を選ぶことである。初期は少数候補の逐次実行と条件検索で始め、並列探索の便益を後から測る。

### 4.4 Sakana AI Scientist-v2

*The AI Scientist-v2: Workshop-Level Automated Scientific Discovery via Agentic Tree Search* は、仮説、実験、分析、論文作成をつなぎ、experiment managerが探索を支援する。公式READMEは、広い探索が必ずしも強いテンプレートからの研究を上回るとは限らないことも明記している。[論文](https://arxiv.org/abs/2504.08066)・[公式リポジトリ](https://github.com/SakanaAI/AI-Scientist-v2)

本プロジェクトでは実験管理と記録を参考にする。初期の目的は固定条件で信頼できるモデル比較を完了することであり、論文自動執筆や大規模な探索管理は後段の候補とする。

### 4.5 Meta AI Research Agents / AIRA-dojo

*AI Research Agents for Machine Learning: Search, Exploration, and Generalization in MLE-bench* は、Greedy・MCTS・進化的探索などの方策と、候補に施す変更操作の組合せを比較する。論文が示す実装は `facebookresearch/aira-dojo` である。[論文](https://arxiv.org/abs/2507.02554)・[公式リポジトリ](https://github.com/facebookresearch/aira-dojo)

本プロジェクトへの示唆は、探索方策だけを入れ替えて優劣を断言しないことである。「正則化変更」「特徴量削減」「新モデル」「修正」などの操作集合、候補数、計算予算も固定して評価する。初期の比較対象は単純な逐次探索でよい。

### 4.6 AlphaEvolve

*AlphaEvolve: A coding agent for scientific and algorithmic discovery* は、LLMによるコード変更と自動評価からのfeedbackを進化的探索へ組み合わせる研究である。[原著white paper](https://arxiv.org/abs/2506.13131)・[Google DeepMindの公式発表](https://deepmind.google/blog/alphaevolve-a-gemini-powered-coding-agent-for-designing-advanced-algorithms/)

本プロジェクトでは、候補生成と評価器を独立させる設計の参考にする。数学・計算性能のように高速かつ明確に検証できる目的と、将来の市場を予測する目的では評価の難しさが異なる。数値評価器があるだけで金融汎化が保証されるわけではない。公式コードの利用可否や製品契約は、本調査で確定した依存条件に含めない。

## 5. 評価と金融特有の参考研究

### 5.1 MLE-bench

OpenAIのMLE-benchは、MLエンジニアリング能力を競技課題で評価するためのベンチマークである。公式リポジトリには、課題によって公開元データから正解が分かるなど、リークや準備処理に関する既知の問題も記録されている。[公式リポジトリ](https://github.com/openai/mle-bench)

本プロジェクトでは、研究能力を自己申告や最高スコアだけで評価せず、独立した課題・採点処理・実行条件を設ける参考にする。既成ベンチマークであっても、データの入手経路と評価器の妥当性を確認する。Kaggleでのメダル率と金融の将来成績は別の評価である。

### 5.2 AlphaAgent

*AlphaAgent: LLM-Driven Alpha Mining with Regularized Exploration to Counteract Alpha Decay* は、既存ファクターとの構造的な類似性、仮説とファクターの意味の整合性、式の複雑さを制御する。ASTに基づく構造の比較も扱う。[論文](https://arxiv.org/abs/2502.16789)・[論文が示す実装](https://github.com/RndmVariableQ/AlphaAgent)

本プロジェクトでは、同じ発想を名前だけ変えて何度も試すことや、説明に合わない実装を見逃さないための参考にする。ASTの違いだけでは予測の独自性は分からないため、将来は実際の予測相関も補助情報にする。Numeraiの提供特徴量には意味が公開されていないものがあり、金融的な物語を後付けして証拠にしない。

### 5.3 OpenAI Agent Improvement Loop

公式Cookbookの *Build an Agent Improvement Loop with Traces, Evals, and Codex* は、実行traceと人間・LLMのfeedbackから評価項目を作り、改善案をCodexへ引き継ぐ例である。自動生成した評価にも正確性・代表性の確認が必要だと説明している。[公式Cookbook](https://developers.openai.com/cookbook/examples/agents_sdk/agent_improvement_loop)

本プロジェクトでは、失敗を短い反省文で終わらせず、再現例・期待動作・回帰評価へ変換する参考にする。この例が利用するOpenAI Agents SDKと、研究セッションの制御に採用するCodex SDKは別の接続面である。HALOやPromptfooの追加導入は初期要件に含めない。

### 5.4 Numerai参加者の実践：mdoのera単位時系列検証

起点となったWikiが紹介するmdo本人の2020年の投稿は、eraをgroupとして時間順に分割し、XGBoostの設定・特徴量選択を検証する例を示す。当時の本人のモデルについての報告であり、現在の上位順位やv6での再現を示す資料ではない。[本人の投稿：Era-wise Time-series Cross Validation](https://forum.numer.ai/t/era-wise-time-series-cross-validation/791)

本プロジェクトでは「同じ時点の銘柄群をまとめ、未来の期間で比較する」という設計意図を参考にする。掲載コードのtarget、era表現、スコア、purgeに関する当時の議論をv6へ機械的に移植しない。v6のdate、60D2L、label利用可能時刻、現行scorerに合わせた分割は[評価設計](../evaluation-and-holdout.md)で定める。

## 6. 採用判断

| 初期に実装へ反映するもの | 後で効果を比較するもの |
|---|---|
| 固定した研究条件・評価器・有限予算 | MCTS、進化的探索、banditによる配分 |
| 仮説・実験・数値・解釈の分離 | 複数モデル系統の大規模並列探索 |
| 全試行の保存と親子関係 | embedding検索・知識グラフ |
| 個別digestと証拠の再取得 | 手順Skillの自動改訂と研究基盤の改変 |
| 独立Reviewerと限定的なHoldout照会 | 独立suiteによるメタ研究の本格運用 |

論文の順位や成功率だけで機能を追加しない。[研究ループ](../research-loop.md)と[Registry・記憶](../registry-and-memory.md)を先に成立させ、改善余地を記録してから[メタ研究](../meta-research.md)で比較する。

## 7. 未確認事項

- MLEvolverの公式実行可能リポジトリと導入条件。
- 各OSSの現行commitでの実行再現性、依存ライブラリ、ライセンス上の再利用条件。
- 上記研究の記憶・探索機構がNumeraiの時系列外成績へ与える効果。
- 将来のメタ研究に適した小規模な評価課題群と、その情報露出履歴。

これらを確認する前に、OSS導入済み、性能再現済み、金融で有効と記載しない。設計全体の未確定事項は[open-questions.md](../open-questions.md)へ集約する。
