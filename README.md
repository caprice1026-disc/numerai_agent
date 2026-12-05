# numerai_agent

Numerai向けの自己改善ML研究エージェント。Pythonが実験・予算・評価・昇格を管理し、Codexが仮説の提案、実装、結果の分析を担う。

**現在は設計文書、設定検証、合成データでの研究ループと、実データを使う限定的な学習・推論・採点試験を整備した段階。実データでの自動研究、保護評価サービス、提出処理は未完成。** 設定例は未確定値を含み、そのまま研究を開始できない。

## 採用した方針

| 項目 | 方針 |
|---|---|
| エージェント | Python Codex SDK + Research / Builder / Evaluatorの3役のサブエージェント + 新規セッションのReviewer |
| 最初のモデル・目的関数 | 小さなLightGBM + 日付別Numerai Corr。同じ期間・銘柄・分割で固定baselineと比較 |
| 評価・運用 | 数値計算、状態遷移、予算、アクセス制御、昇格条件は通常のPythonプログラム |
| 実験履歴 | 成功・失敗・中断・不採用を含む全実験とモデル系譜をRegistryへ保存 |
| 過学習対策 | Training / Research Validation / Sealed Holdout / Liveの4段階。時点整合性、purge、照会制限、試行履歴を管理 |
| 記憶 | 個別実験のdigest、再利用できる教訓、元の証拠を別々に保持。Codex Skillsとも区別 |
| 先行研究 | autoresearchの簡潔さ、RD-Agentの金融研究ループ、MLEvolverの記憶管理を取り入れる |
| 将来の拡張 | Meta-Researchも独立したCodexセッション。固定評価・権限・予算は自己変更の対象外 |

上の内容はユーザーが選択した設計方針。詳細な数値・期間・依存バージョンは[未確定事項](docs/open-questions.md)で管理する。

## 最初に読む文書

1. [文書一覧](docs/README.md) — 全体の案内。
2. [プロジェクトの目的と範囲](docs/project-scope.md) — 何を作るか、今回どこまで準備したか。
3. [全体アーキテクチャ](docs/architecture.md) — 責務、情報の流れ、実行境界。
4. [データと評価指標](docs/data-and-metrics.md) / [評価とHoldout](docs/evaluation-and-holdout.md) — 最初の比較と漏洩防止。
5. [実装計画](docs/implementation-plan.md) — 着手順と各段階の完了条件。

既存のやり取りをどこへ整理したかは[会話の内容と文書の対応表](docs/conversation-coverage.md)を参照。設計の根拠は[先行研究](docs/research/related-work.md)、[出典一覧](docs/sources.md)、[当日の調査記録](docs/research/2026-12-05-implementation-research.md)に残す。

## 構成図

ユーザーが提示した構成図。図の「Evaluator」は固定Python評価器を表す。3役目のEvaluator Agentは、その評価結果を解釈する役割として別に置く。

![研究エージェントの構成図](docs/assets/architecture-reference.png)

Registryは図の処理段階に到達した時だけでなく、実験計画の登録時から全段階のイベントを保存する。各ブロックと実装先の対応は[リポジトリ構成](docs/repository-layout.md)に記載。

## 実装を始めるとき

[AGENTS.md](AGENTS.md)と[program.md](program.md)を読み、[Phase 0](docs/implementation-plan.md#phase-0-仕様と実行環境の固定)から進める。最初にSDKの小さな疎通、データ契約、固定scorer、再現可能なbaselineを成立させる。

Python 3.10.9のWindows環境で確認した依存関係は `requirements.lock` に記録している。設定の検証は `python -m orchestrator.campaign configs/campaign.example.json`、自動試験は `python -m unittest discover -s tests` で実行できる。SDKのtoy試験は `.agent/phase-1-sdk.md` にある未検証事項を含み、完了した研究ループではない。

合成データで分割から学習、採点、台帳とartifact保存までを試すには、仮想環境で `python -m orchestrator.toy_campaign runs/toy-campaign` を実行する。同じ出力先の成功結果は再実行せず検証して返す。この試験はCodexによる仮説生成や実データの評価を含まない。

学習をネットワークなしのDocker containerで実行する合成試験には `python -m orchestrator.isolated_toy <出力先> <信頼済みimage ID>` を使う。入力には学習ラベルと検証featureだけを渡し、検証targetの採点はホスト側で行う。imageの構築・再開手順と未完成の境界は [.agent/isolated-toy-campaign.md](.agent/isolated-toy-campaign.md) を参照する。

Codexの3役と新規Reviewerも接続する合成試験は `python -m orchestrator.agent_toy <出力先> <信頼済みimage ID>` で実行する。SDK認証と利用枠が必要で、未確定のSDK要求は自動で再送しない。子agentの使用量、金額上限、実データの隔離は未確立であり、本格的な自動研究や昇格処理ではない。手順は [.agent/agent-toy-loop.md](.agent/agent-toy-loop.md) を参照。

上記の合成試験は `code_mode_host` が無効で、Builderは許可された変換を選ぶだけでコードを実行しない。別途、Windows MXCで新規workspaceとアクセス制限を検証する実験的な準備処理を、次の合成Builder試験に接続した。実データを使う本格研究への接続と、すべてのtoolの境界確認は未完了である。検証範囲と未確認のtoolは [.agent/windows-research-isolation.md](.agent/windows-research-isolation.md) を参照。

実際にBuilderが作ったコードを隔離containerで実行する合成試験は `python -m orchestrator.builder_loop <出力先> <信頼済みimage ID>` で実行できる。変更範囲、復旧、未完了の境界は [.agent/builder-runner.md](.agent/builder-runner.md) に記録している。

この試験は各SDK段階の後に親子threadのtoken使用量の観測下限を照合し、予約を超えたら後続を止める。完了した試行の再照合は `python -m orchestrator.thread_usage <出力先>` で行える。SDK記録の欠落や段階内の超過は防げず、token数は料金ではない。[照合の条件と制限](.agent/thread-usage.md)を参照。

SDKの各sessionには開発中の `rollout_budget` も補助的に設定する。cached入力を含む総token数や料金の厳密な上限ではなく、response後の判定と再起動時のリセットがある。[実測と制限](.agent/native-rollout-budget.md)を参照。

固定した実train部分とround 1413のlive特徴量で、Docker内の学習・公式推論・予測キーの照合を行う技術試験もある。入力snapshotとimageの条件、再現方法、未完了の境界は [.agent/real-live-baseline.md](.agent/real-live-baseline.md) を参照。提出や成績評価は行わない。

その実データ学習済みbaselineは７部品を照合した候補として固定し、同じ依存版のDocker環境でパッケージ化して旧live入力の予測を再現した。候補の固定と再現手順は [.agent/real-candidate-freeze.md](.agent/real-candidate-freeze.md) を参照。これは正式なHoldout評価や将来成績の証明ではない。

固定候補の非保護メタ情報を新規の独立sessionでレビューし、時点整合性・Holdoutの独立性・性能証拠が不足すると判定した。合成候補では、独立評価者の署名と隔離採点・パッケージを照合する提出準備を試験した。実候補の提出は未実施。[実候補のレビュー](.agent/real-candidate-review.md)・[独立レビューと提出準備](.agent/holdout-independent-review.md)

完了したHoldoutの合否は、評価側で承認・露出履歴・再採点結果を確認してから返す。研究側に渡すファイルには、形式の版、候補ID、合否を含める。[合否の返却手順](.agent/holdout-research-feedback.md)

評価環境で再検証した提出準備を署名付きで引き渡し、受取側で保護ラベルにアクセスせず、提出先とパッケージを照合できる。[引き渡し手順](deployment/README.md#提出準備の引き渡し)

モデルのアップロード送信は署名済みの設定と送信権を確認し、ファイル転送の成功後に登録を一度だけ試みる。応答を失った場合に再送せず、照合待ちの記録を保持することを模擬通信で確認した。[送信と再照合の手順](.agent/numerai-model-upload-dispatch.md)

Linux では、提出側が評価台帳を開かずに送信権の取得と結果の記録を依頼できる。[評価側と提出側の接続手順](.agent/numerai-upload-authority.md)

提出側のコマンドでは、署名付き資料のローカル照合と、送信権を使う実行を選べる。登録の応答を照合するときは、コマンドが返したアップロードIDを使う。[提出コマンドの使い方](.agent/numerai-submit-command.md)

既露出の過去データを訓練・検証期間に分け、固定baselineと公式CORR scorerの接続、２回の再現性も試した。これは未露出Holdoutや時点整合性を証明するバックテストではない。手順と結果は [.agent/real-research-baseline.md](.agent/real-research-baseline.md) を参照。

保存済みの実研究比較を再照合し、12日間の既露出検証で基準モデルを研究側の採用記録に登録した。ライブ運用の採用記録は運用者の署名と提出観測を別に照合する。[採用台帳の実行記録](.agent/model-selection-ledger.md)

同じ既露出データで木の葉の最大数を15から7に変更した候補も比較した。固定baselineと同じ対象・採点器を使った予備結果と制約は [.agent/real-research-comparison.md](.agent/real-research-comparison.md) に記録している。

固定候補を使い、受付中の公開ラウンドの予測をローカルに保存し、候補・入力・予測を記録と照合できるようにした。ラウンド確定後の単日採点は、対象日と全銘柄の検証ラベルがそろう場合に実行する。手順は [予測の保存](.agent/prospective-live.md) と [確定後の採点](.agent/prospective-corr.md) を参照。

同じ固定候補にラウンド1413の全1,040特徴量と公式ベンチマークを渡し、通信なし・1 CPU・4 GB以下のローカル環境で7,026銘柄の予測を再現した。[推論時間とメモリの測定](.agent/prospective-live.md#全特徴量と公式ベンチマークでの推論)

ラウンド1413では、同じ学習データで作った基準モデルと比較候補の予測も、受付中に同じ7,026銘柄で固定した。確定後は両モデルの同日 CORR とその差を計算する。[比較予測の実行記録](.agent/prospective-pair-1413.md)

段階8では、合成課題と既露出の実研究記録で２つの研究手順を予備比較した。外向き通信のないLinux SDKと模擬応答で、選択から署名後の確認までを実行し、両段階の署名済み結果を再検証できる。確認課題を評価側に保管したまま署名付きの資料で事前登録し、選択結果に対する評価者の署名と開示条件を確認してから現物を読む。実サービスの認証付き計測と、独立評価者による本番課題での正式比較は未実施。[確認ランナー](.agent/meta-confirmation-run.md)・[確認課題の事前登録](.agent/meta-confirmation-commitment.md)・[選択と確認の集計](.agent/meta-evaluation-summary.md)

観測された成績と昇格判断、評価データの露出、使用量記録の完全性を判定する課題形式を追加した。既露出の12日間の実研究記録では、２つの手順の保存済み回答を再採点し、どちらも四項目が採点キーと一致した。[研究証拠を読む課題形式](.agent/meta-research-evidence-profile.md)

既存の開発テンプレートの方針も引き継ぐ。複雑な機能や大きなリファクタリングを実装する際は、[PLANS.md](PLANS.md)に従い、日本語のExecPlanを`.agent/`配下へ作る。`docs/implementation-plan.md`は全体の実装順を示す文書であり、個別機能のExecPlanとは分ける。

学習データ、モデル重み、APIキー、SQLite実体、保護対象の評価結果はGitに入れない。研究環境とHoldout・Deploymentのアクセス境界は、実際の実行基盤で実装する。ディレクトリ名やエージェントへの文章だけでは権限は分離されない。

文書の基準日：**2026-12-05（日本時間）**。変化する外部仕様は、実装時に採用バージョンと実応答を固定・確認する。
