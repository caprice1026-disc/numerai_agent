# Codex Skillsの仕様

更新日：2026-12-05（日本時間）

状態：**導入予定の手順仕様**。この文書は実際の`SKILL.md`を作成・インストールしたものではなく、8つのSkillの責任と入出力を定義する。

## 1. role、Skill、通常のプログラムを分ける

roleは「どの担当として判断するか」、Skillは「繰り返し行う作業をどの手順で進めるか」を表す。固定評価器、予算管理、状態遷移、アクセス制御は通常のプログラムの責任とする。

| 種類 | 配置予定 | 本プロジェクトでの役割 |
|---|---|---|
| custom role | `.codex/agents/<role>.toml` | Research、Builder、Evaluatorの担当と判断方針 |
| Codex Skill | `.agents/skills/<skill>/SKILL.md` | 仮説作成、実験、分析、レビューなどの手順 |
| 実験の教訓 | Registry / Memory | 条件付きの知見、成功・失敗、根拠と反例 |
| 固定プログラム | `evaluation/`、`orchestrator/`など | 正式な数値、状態、権限、予算、昇格 |

projectのrole定義と共有Skillsの場所は、[公式Subagents文書](https://learn.chatgpt.com/docs/agent-configuration/subagents)と[Build skills](https://learn.chatgpt.com/docs/build-skills)を基準にする。

MLEvolverの論文で扱うSkillは、研究タスクから得る再利用可能な教訓であり、Codexの実行手順パッケージと同一ではない。教訓が少数の実験で得られた段階ではMemoryへ残し、再現可能な手順として検証できたものをCodex Skillへの変更候補とする。[MLEvolver論文](https://arxiv.org/html/2611.28244v1)・[Registryと研究記憶](registry-and-memory.md)

## 2. 採用予定の8つのSkill

| Skill | 主な担当 | 作業の目的 |
|---|---|---|
| `numerai-research` | Research Agent | 根拠と反証条件を持つ仮説を作る |
| `ml-experiment` | Builder Agent | 許可された範囲でモデルを実装し、実験要求を作る |
| `financial-ml-review` | 独立Reviewer | 時点整合性、再現性、リーク、比較の妥当性を調べる |
| `experiment-analysis` | Evaluator Agent | 正式なmetricsを解釈し、次の研究へつなげる |
| `research-memory` | Research / Evaluator / Meta-Research | 個別試行と教訓を証拠付きで保存・検索する |
| `numerai-model-upload` | Deploymentを支援する担当 | 適格な成果物をNumerai環境へ合わせ、投入状態を確認する |
| `live-performance-review` | Live Monitorを支援する担当 | 提出・実行の正常性と成熟した将来成績を分析する |
| `meta-research` | 独立Meta-Research | 研究手順・記憶・探索の変更案を同条件で比較する |

Skillの名前は採用方針として合意したものを維持する。最初から8つを同時に稼働させず、研究ループ、提出、ライブ、メタ研究の順に実装する。[実装計画](implementation-plan.md)

## 3. 全Skillに共通する契約

以下はプロジェクト内の設計案であり、Codex自体の必須APIフィールドではない。実際のJSON Schemaを実装するときに、[研究ループ](research-loop.md)と[Registry](registry-and-memory.md)の型名に揃える。

### 3.1 入力

| 情報 | 目的 |
|---|---|
| run / trial / hypothesis ID | どの研究を処理しているかを特定する |
| Task contract | 目的、変更範囲、出力、終了条件を明確にする |
| 許可されたartifact ID | コード、設定、データmanifest、metricsを正確に参照する |
| データ・評価・policyの版 | 異なる条件の実験を混ぜない |
| 残り予算の参照 | 次の処理が可能かをOrchestratorへ確認する |
| 閲覧範囲 | Research Validation、Holdout、ライブ情報の境界を守る |
| Skillとmemoryの版 | 同じ手順と情報から再実行できるようにする |

### 3.2 出力

全Skillは、状態、生成・参照artifact、証拠、未解決事項、次の処理要求を返す。測定値とLLMの解釈は別項目にする。存在しないファイルや未実行の検査を完了扱いにせず、`failed`、`blocked`、`incomplete`などの状態を使い分ける。

数値を扱うSkillは、Fixed Evaluatorが発行した正式artifactを参照する。ログや文章から推測した値を正式スコアとして保存しない。JSON Schemaに合うことと、内容が正しいことの検査も分ける。

### 3.3 権限と停止条件

Skillに書いた指示は権限の実装ではない。固定評価器、split、Holdout、credential、予算は実行環境とPython側で保護する。上流Skillが多くの実験や再学習を要求しても、プロジェクトの許可された処理範囲と予算に従う。

入力の不足、schema不整合、期限超過、許可されていないデータ要求は状態として返す。その理由を記録した上で、Orchestratorが再試行・中断・次の処理を決める。Skillが自分で無制限の試行を起動し続ける構成にはしない。

## 4. `numerai-research`

### 目的と担当

Research Agentが、現在の研究目的に対して、検証可能な小さな仮説を作る。文献の要約だけで終えず、何を変え、何と比較すれば仮説を評価できるかまで具体化する。

### 入出力

| 入力 | 出力 |
|---|---|
| campaignの目的、対象targetとデータ版 | 仮説と期待する効果 |
| 許可された文献・過去の実験 | 出典、根拠実験、反例 |
| baseline、変更可能な範囲、予算 | 変更する要素、比較条件、必要資源の見積もり |
| 既に試した候補の索引 | 重複試行との関係、試す理由、棄却条件 |

### 手順と完了条件

既存の失敗・成功を確認し、仮説がどの条件で成り立つと考えるかを明示する。最初は一度に変える主な要素を限定し、baselineと揃える条件を列挙する。評価に必要な情報が利用可能か、未成熟targetや外部データの時点整合性が問題にならないかも確認する。

完了条件は、Builderが実装に移せる実験計画ができ、根拠・反証条件・必要資源・未確定事項が識別できること。Researchが独自にHoldoutやDiagnostics全期間を照会することは、このSkillの責任に含めない。

文献は管理された取得経路または事前取得資料から使う。任意のweb探索が必要な場合の別セッションは、[アーキテクチャ](architecture.md)で定める。

## 5. `ml-experiment`

### 目的と担当

Builder Agentが、仮説に対応するモデルコードと設定を作り、Training Runnerへ渡せる成果物へまとめる。学習ジョブの許可と実行上限はOrchestratorが管理する。

### 入出力

| 入力 | 出力 |
|---|---|
| 仮説、baseline、変更する要素 | コード差分、実験設定、変更理由 |
| データmanifest、特徴量、target、split参照 | 必要列と型、前処理、学習時点の条件 |
| 許可されたコード領域と依存関係 | 再現コマンド、依存lock、seed |
| runner契約と予算 | 学習・予測要求、成果物の予定、失敗情報 |

### 手順と完了条件

実験ごとの作業領域で変更し、実行前に候補コードと設定を固定する。前処理のfit範囲やearly stoppingの参照期間も明示し、将来の情報が学習へ入らないようにする。提出用credentialを持つ環境で学習コードを実行しない。

完了条件は、指定範囲の変更が再現可能で、必要な学習・予測成果物をrunnerが生成できることである。モデルの成績が良いこと自体は、このSkillが自己判定する成功条件にしない。負の結果も実験として残す。

固定評価器、分割、昇格条件を変更して成績を良くする操作は対象外。詳しくは[研究ループ](research-loop.md)・[評価とHoldout](evaluation-and-holdout.md)を参照。

## 6. `financial-ml-review`

### 目的と担当

研究threadから履歴を引き継がないReviewerが、候補と評価方法の妥当性を確認する。固定プログラムの検査を補完する役割とし、LLMレビューだけでリークが存在しないことを証明したとは扱わない。

### 入出力

| 入力 | 出力 |
|---|---|
| 凍結したコードと設定 | 問題箇所、影響、根拠 |
| データmanifestとsplit仕様 | 時点整合性・label重複・未成熟targetの指摘 |
| 正式metricsと再現記録 | 比較不能な条件、再現性の不足 |
| 仮説と変更点 | 仮説・実装・評価の不一致と修正案 |

### 主に確認する内容

- 日付と銘柄の分割、labelの利用可能時刻、学習・検証境界。
- 補完、標準化、特徴量選択、early stoppingのfit範囲。
- 同じ評価日・銘柄でのbaseline比較と、欠損・重複・coverage。
- スコアを見た後に変更した期間、target、metric、候補選択。
- seed・依存関係・artifact hash・再試行の記録。
- Holdout、ログ、cache、Memory、Diagnosticsからの情報混入。

完了条件は、各指摘に参照箇所と影響があり、確認済み・未確認を分けて返せること。Reviewerがholdout labelを自由に読む必要はない。保護された数値の開示はGateの規則に従う。[評価とHoldout](evaluation-and-holdout.md)

Reviewerの新規threadと共通memoryの扱いは、[Codex実行基盤](codex-runtime.md)に従う。

## 7. `experiment-analysis`

### 目的と担当

Evaluator AgentがFixed Evaluatorの結果を読み、仮説がどの程度支持されたか、どこが不安定かを分析する。

### 入出力

| 入力 | 出力 |
|---|---|
| 正式metrics、日付別スコア、baseline差 | 測定された変化の説明 |
| 評価版、対象日付・銘柄、期間別結果 | 比較可能性、特定期間への依存 |
| 計算資源、入力検査、失敗log | 運用上の制約と異常 |
| 仮説と親実験 | 支持・不支持・判断不能、次の小さな仮説 |

### 手順と完了条件

まず比較対象のデータ、split、scorer、coverageが揃っているかを確認する。その上で平均だけでなく期間別成績、baselineとの差、予測欠損、計算資源を確認する。日付別の金融スコアを独立標本として扱った有意性や、実際の売買収益率と誤認させる説明を作らない。

完了条件は、分析の根拠が正式artifactへ追跡でき、事実と解釈が分離され、次に何を測れば疑問が解けるかが分かること。採点結果を書き換えたり、解釈に都合のよい日付を再選択したりしない。

指標の優先順位は[データと評価指標](data-and-metrics.md)、不確実性と多重試行は[評価とHoldout](evaluation-and-holdout.md)で定める。

## 8. `research-memory`

### 目的と担当

実験の原記録を維持しながら、次の研究に必要な情報を短く取り出す。Research、Evaluator、将来のMeta-Researchが同じ記録契約を使う。

### 入出力

| 入力 | 出力 |
|---|---|
| 閲覧権限付きの実験・文献artifact | 個別実験のdigestと索引 |
| 正式結果と解釈、レビュー | 条件付きの教訓、根拠実験ID、反例 |
| 現在の研究仮説 | 関連する少数の記録と選択理由 |
| Skill・データ・評価の版 | 記憶の適用範囲と有効性の状態 |

### 手順と完了条件

失敗した実験も残し、要約から元のコード・予測・metricsへ戻れるようにする。一回の成功や失敗を恒久ルールへ昇格させず、暫定の知見と再現済みの知見を区別する。情報が古い、利用されない、条件が変わった場合は検索対象から退避できるようにし、原記録は消さない。

完了条件は、digest・教訓・原記録の対応があり、閲覧範囲が保持され、根拠のない断定が増えていないこと。sealed情報を要約すれば公開してよいとは扱わない。Holdoutの詳細、Reviewerの制限資料、確証評価から得た情報も同じアクセス区分を引き継ぐ。

MLEvolverのContext Foldingは、個別の試行を短く保持し必要時に詳細を参照する設計の参考になる。ただし、論文の成績をNumerai上の性能改善の保証にはしない。[論文](https://arxiv.org/html/2611.28244v1)・[Registryと研究記憶](registry-and-memory.md)

## 9. `numerai-model-upload`

### 目的と担当

Numerai公式のモデルアップロードSkillを参考に、昇格対象となった成果物の形式と実行環境を確認し、Deploymentを支援する。投稿を行う実行主体は、研究sessionとは別のcredentialを持つadapterとする。

上流のSkillは、自己完結した`predict(live_features, live_benchmark_models)`の構築、Python/runtimeの照合、入力indexに整合する出力、コンテナでの検査、remote validationや割当を説明している。[Numerai公式Model Upload Skill](https://github.com/numerai/example-scripts/blob/master/numerai/agents/skills/numerai-model-upload/SKILL.md)

### 入出力

| 入力 | 出力 |
|---|---|
| Gateの適格判定と対象artifact hash | 同一成果物であることの検査 |
| 前処理、特徴量順序、学習済みモデル | 自己完結した推論bundleの候補 |
| 利用可能runtime、依存関係、推論上限 | 適合検査と代表入力での推論記録 |
| 投稿先model IDと許可された操作 | remote処理ID、validation・割当・提出の状態 |

### 本プロジェクトへの適合条件

調査した上流Skillには`era`の参照と、最終学習にtrainとvalidationを使う手順も含まれていた。この部分は、v6の`date`と内部のSealed Holdoutを使う本プロジェクトへ無変更では適用しない。

sealed期間のlabelを再学習に取り込まない。昇格審査後に再学習したモデルは、同じハイパーパラメータでも別の重み・artifactになる。Gateが認めた成果物と同一であると装わず、その学習データと再評価の扱いを別途記録する。

また、runtimeの固定tagを過去の例からコピーせず、利用可能な環境を確認して採用版を保存する。入力schema、予測index、ネットワーク不要の推論、必要パッケージを検証する。上流の具体的なモデル表現に関する推奨を、全モデルに一律で強制する仕様にはしない。[Model Uploads](https://docs.numer.ai/numerai-tournament/submissions/model-uploads)

完了条件は、適格なartifactについて実行環境との整合とremote状態が確認できること。upload IDを受け取っただけで完了にしない。timeout時には既存処理を照合し、無条件に再送しない。詳細は[Numerai連携](numerai-integration.md)を参照。

## 10. `live-performance-review`

### 目的と担当

Live Monitorが取得した事実から、提出・実行の状態と、将来リターンが成熟した後の予測性能を分析する。定期取得や正常性の数値判定はPythonが行い、Codexは解釈を補助する。

### 入出力

| 入力 | 出力 |
|---|---|
| model version、artifact hash、round | どの成果物の結果かを特定した報告 |
| 提出受理、推論状態、所要時間 | 提出欠落・実行失敗・資源超過の分析 |
| 暫定/確定の区別があるlive score | 成熟した期間での性能比較 |
| そのroundのscore設定とbaseline | 比較条件と解釈の限界 |

### 手順と完了条件

まず提出が成立したか、対象モデルの推論が成功したかを確認する。その後、成熟したscoreと未確定scoreを分けて分析する。target期間が終わっていない値の上下だけで研究方針やモデルの切替を繰り返さない。

ライブ情報を次の研究に利用した時点で、その期間は既に研究側へ露出した情報になる。後からsealed期間の名前を付けて未使用評価へ戻すことはしない。

完了条件は、モデル版・round・成熟状態に結び付いた報告と、問題の原因、次に必要な調査が示されること。ステーキング量や提出モデルを自動変更する権限は、この分析Skillに含めない。[Numerai連携](numerai-integration.md)・[評価とHoldout](evaluation-and-holdout.md)

## 11. `meta-research`

### 目的と担当

将来の独立Codexセッションが、研究方法そのものの変更案を作る。初期対象は、仮説選択、prompt、記憶検索、実験手順、Skillの構成とする。

### 入出力

| 入力 | 出力 |
|---|---|
| 研究runの失敗・成功・資源消費 | 改善する問題の具体化 |
| 現在の手順・Skills・memory snapshot | 小さな変更候補と変更差分 |
| 固定した研究能力評価課題と予算 | 同条件の比較計画と結果 |
| 未使用の確認課題 | 採用・棄却・追加検証の提案 |

### 手順と完了条件

比較する方法に対して、開始モデル、データ、LLM設定、検索・レビュー・再試行を含む総予算を揃える。研究で得たモデルの性能だけでなく、成功した試行の割合、再現性、費用、無駄な再試行、情報境界を守れたかを評価する。

最初は変更案とshadow比較を行い、採用した版は次のrunから適用する。実行中のrunへ新しいSkillを混ぜて比較条件を変えない。固定評価器、分割、Holdout制限、予算上限を、自分の変更案を採点している間に編集させない。

完了条件は、改善案に根拠があり、同予算の比較と未使用課題での確認を経て、採用判断に必要な情報が揃うこと。Meta-Research用の評価課題も繰り返せば過学習し得るので、モデル昇格用Holdoutとは別に管理する。[Meta-Research設計](meta-research.md)

## 12. 上流Skillsを取り込むときの手順

Numerai公式の実験設計Skillには、調査時点でv5.3、Ender20、BMC、複数roundの反復を前提とする指示が残っていた。本プロジェクトのv6、初期の小さなモデル、固定予算、Holdout設計へ適合させる必要がある。[公式Experiment Design Skill](https://github.com/numerai/example-scripts/blob/master/numerai/agents/skills/numerai-experiment-design/SKILL.md)

導入時には次の情報を記録する。

1. 元のリポジトリ、ファイルパス、取得したcommitとライセンス。
2. 対応するデータ版、target、評価指標、runtime。
3. このプロジェクトで変更した手順と理由。
4. 入出力schema、終了条件、予算、必要なtoolとcredentialの範囲。
5. toy課題や代表入力での検証結果。
6. 採用したSkillの版、hash、適用開始run。

上流を更新しただけで稼働中の手順を自動置換しない。差分を確認し、固定評価との整合を検証してから次のrunへ適用する。変更で不具合が起きた場合に、旧版へ戻せるようにする。

## 13. 実装へ進むときの確認事項

最初の実装で優先するのは、`numerai-research`、`ml-experiment`、`experiment-analysis`、`financial-ml-review`と、原記録を残す最小の`research-memory`である。提出とライブのSkillsは、評価基盤とremote状態管理が成立してから有効にする。`meta-research`の自動採用は、その後の段階とする。

Skillファイルを作るだけで完了にせず、各Skillの入力不足、出力不正、期限超過、正式artifactの欠落、許可されないデータ要求が、期待する状態として返ることを確認する。確認済み仕様、設計提案、未実装の区別を、実際のSkillsと[実装計画](implementation-plan.md)でも維持する。
