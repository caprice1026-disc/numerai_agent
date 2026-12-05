# Experiment RegistryとResearch Memory

状態：詳細設計案。表・型・状態名は契約策定の入力であり、DBや検索処理の実装済み仕様ではない。

関連：[研究ループ](research-loop.md)・[評価とHoldout](evaluation-and-holdout.md)・[Skills](skills.md)・[メタ研究](meta-research.md)

## 1. 二つの責務を分ける

**Registryは何が起きたかの正本、Memoryは次の研究で何を参照するかの索引**とする。正本の数値を読みやすい要約で置き換えない。

| 領域 | 保持するもの | 更新方針 |
|---|---|---|
| Experiment Registry | 全試行、コード・データ参照、正式metrics、使用量、判断 | 元記録を保持し、追加・訂正を追跡 |
| Artifact store | モデル、予測表、ログ、manifest等 | 内容hash付きで保存し参照 |
| Experiment digest | 各試行の短い要約と元記録への参照 | 元の版を残して更新可能 |
| Lesson catalog | 条件付きの教訓、根拠、反例 | 暫定・再現・失効等の状態を管理 |
| Codex Skills | 再利用可能な実行手順 | Gitの版と検証記録で管理 |
| 固定policy | 評価、データ境界、予算、昇格の規則 | 研究エージェントの自己変更対象外 |

Memoryの整理によって、実験の証拠まで消えないようにする。Research Agentが参照できる情報の範囲はRegistry全体より狭い。

## 2. 初期の保存構成

初期は**SQLiteを単一のPython writerから更新する構成**を提案する。エージェントや学習プロセスが直接DBを書き換えず、構造化した結果を提出し、Orchestratorが検査して保存する。

| 保存対象 | 初期の選択 | 理由 |
|---|---|---|
| 台帳・関係・状態・usage・判断 | SQLite | 1つのcontrollerから一貫して更新しやすい |
| コード・文書・手順Skill | Git | commitと差分、親候補を追跡できる |
| 大量の予測・日付別metrics | Parquet | 表形式の数値と型を保存する |
| モデル・実行ログ等 | hash付きartifact | DBとGitを巨大なバイナリで埋めない |
| digest・lesson | JSON/Markdown + DB索引 | 人間とエージェントの双方が参照できる |

実行時のDB、モデル、予測、データ本体、秘密情報を公開ソースリポジトリに入れる設計ではない。リポジトリにはschema、操作コード、公開可能な設計資料を置く。具体的なartifact保存先とバックアップは実装時に決める。

コードは、棄却したtrialも到達可能なcommit参照または不変snapshotを持たせる。commit hashだけを書いて参照を失う運用は、後のcleanupで再現できなくなるため避ける。研究内の最良候補は `research_best_experiment_id`、実際のライブ運用候補は `live_champion_experiment_id` 等の別参照で表現し、失敗候補を削除して作らない。

選出台帳は研究の `research_winner` を研究単位で、ライブの `live_champion` をモデル枠単位で記録する。現在値はそれぞれの履歴の末尾を参照する。更新には現在のイベント ID を指定し、選んだモデルと根拠のハッシュを履歴へ残す。[採用台帳の実装](../.agent/model-selection-ledger.md)

## 3. 記録の単位と関係

```mermaid
flowchart TD
    C["Campaignの固定条件"] --> R["Runの環境・予算"]
    R --> E["Experimentの仮説・候補"]
    E --> J["Job attemptとusage"]
    E --> A["Artifactと正式metrics"]
    E --> D["判断とreview"]
    E --> M["Digestと教訓"]
    M --> A
```

Experimentは複数の親を持てるようにする。初期の改良は1つの親で十分だが、将来のアンサンブルでは複数親が必要になる。単なる同時刻の作業と、親候補からの派生を混同しない。

Runにはharness・Skills・memoryの固定snapshotを関連付ける。進行中に新しい教訓を参照する場合も、各trialが実際に取得したlessonの版を記録し、入力を追跡できるようにする。

## 4. 型付きスキーマの提案

以下は実装言語に依存しない契約案である。ID形式、必須項目、enumは `contracts/` の実装時に統一する。日時はtimezoneを持つ形式で保存し、実行日時とデータが表す時点を区別する。

### 4.1 CampaignSpec

| フィールド | 型の案 | 意味 |
|---|---|---|
| `campaign_id`, `spec_version` | string | 研究条件の識別子と版 |
| `dataset_snapshot_id` | string | 固定データmanifestへの参照 |
| `target_id` | string | `target`の別名ではなく明示target |
| `feature_set_ref` | ArtifactRef | 特徴量名・順序・型・前処理の定義 |
| `split_spec_ref`, `scorer_ref` | ArtifactRef | 分割と採点の固定仕様 |
| `primary_metric`, `aggregation` | string / object | 主指標と集約方法 |
| `expected_universe_ref` | ArtifactRef | 期待する評価日時・銘柄集合 |
| `baseline_ref` | ArtifactRef | 同条件の比較対象 |
| `regime_spec_ref` | ArtifactRef | 事前定義した期間・市場局面 |
| `search_space_ref`, `budget_ref`, `gate_policy_ref` | ArtifactRef | 変更可能範囲、予算、昇格条件 |
| `created_at`, `frozen_at` | datetime | 登録・凍結時刻 |

### 4.2 ExperimentRecord

| フィールド | 型の案 | 意味 |
|---|---|---|
| `experiment_id`, `run_id`, `campaign_id` | string | trialと所属 |
| `parent_experiment_ids` | list[string] | 派生元。アンサンブルは複数可 |
| `hypothesis_id`, `hypothesis_ref` | string / ArtifactRef | 事前仮説 |
| `action` | enum | 新規案、改善、修正等 |
| `state`, `outcome` | enum | 進行状態と結果区分 |
| `code_commit`, `code_snapshot_ref` | string / ArtifactRef | 実行したコード |
| `configuration_ref`, `dependency_lock_ref` | ArtifactRef | 設定と依存 |
| `seeds` | list[integer] | 宣言した乱数条件 |
| `agent_input_snapshot_ref` | ArtifactRef | 使用した指示・資料・記憶の版 |
| `created_at`, `frozen_at`, `completed_at` | datetime / null | 段階の時刻 |
| `previous_attempt_id` | string / null | 修正・復旧の対応 |
| `metrics_ref`, `analysis_ref`, `review_ref` | ArtifactRef / null | 正式結果と解釈・reviewを別に保存 |
| `decision_id` | string / null | 最終判断への参照 |

入力を凍結した後のコード・設定変更は別trialとして識別し、元trialとの関係を残す。同じsnapshotの障害復旧だけを同一trial内の別attemptとする。論文やREADMEを読んだ後に仮説を訂正しても、当初の仮説を後から書き換えて成功を予言していたことにはしない。

### 4.3 JobAttemptとAgentSession

| フィールド | 型の案 | 意味 |
|---|---|---|
| `job_id`, `attempt_id`, `experiment_id` | string | 実行の識別 |
| `stage`, `executor_kind` | enum | 訓練・推論・採点・agent等 |
| `external_job_id`, `environment_id` | string / null | 外部実行との照合 |
| `idempotency_key` | string | 同じ開始要求の識別 |
| `started_at`, `ended_at`, `exit_code` | datetime / integer / null | 実際の実行結果 |
| `resource_receipt_ref`, `usage_ref` | ArtifactRef / null | CPU/GPU、RAM、token、費用 |
| `root_session_id`, `parent_session_id`, `child_session_id` | string / null | 実際のCodex親子関係 |
| `reviewer_session_id` | string / null | fresh sessionのreview |
| `role`, `model_configuration_ref`, `runtime_ref` | string / ArtifactRef | 役割とモデル・SDK/runtime |
| `failure_kind`, `failure_ref` | enum / ArtifactRef / null | エラー分類と証拠 |

role名は実際に子セッションが作られた証明にはならない。実行イベントとthread/session IDを保存し、検証できた範囲を記録する。

### 4.4 ArtifactRef

| フィールド | 型の案 | 意味 |
|---|---|---|
| `artifact_id`, `kind` | string / enum | モデル、予測、metrics、ログ等 |
| `storage_ref` | string | 保存先の参照。秘密値を埋め込まない |
| `content_hash`, `hash_algorithm` | string | 内容同一性の確認 |
| `schema_version`, `media_type`, `size_bytes` | string / integer | 形式と大きさ |
| `producer_job_id`, `input_artifact_ids` | string / list[string] | 生成元と入力の系譜 |
| `visibility_scope`, `exposure_tags` | enum / list[string] | 閲覧範囲と由来する保護情報 |
| `created_at`, `finalized_at` | datetime / null | 作成と完了 |

hashは内容同一性を確認するものであり、内容の正しさや作成者を自動で保証するものではない。信頼する評価器の実行receiptと書込み境界を併せて記録する。

### 4.5 MetricsReport

| フィールド | 型の案 | 意味 |
|---|---|---|
| `evaluation_id`, `experiment_id` | string | 採点照会と対象候補 |
| `prediction_ref`, `evaluation_spec_ref` | ArtifactRef | 採点した内容と条件 |
| `scorer_version`, `dataset_snapshot_id`, `split_version` | string | 再現条件 |
| `expected_rows`, `observed_rows`, `coverage_valid` | integer / boolean | 入力集合の適格性 |
| `per_date_metrics_ref` | ArtifactRef / null | 日付別Corr等 |
| `baseline_comparison_ref` | ArtifactRef / null | 同じ日付での差 |
| `aggregate_metrics` | map[string, finite number or null] | 集約値 |
| `metric_status` | map[string, enum] | valid / unavailable / invalid等 |
| `ineligibility_reasons` | list[string] | 未成熟、分散0、欠損等の理由 |
| `evaluation_layer` | enum | research / sealed / live等 |
| `completed_at` | datetime / null | 完了時刻 |

JSON数値へNaNやInfinityを混ぜず、欠測値は `null` と理由で表す。数値0は有効に計算された0としてのみ使用する。未確定ライブscore、失敗job、未取得usageを0で埋めない。

### 4.6 DecisionとHoldout照会

Decisionには対象candidate、判断policyの版、参照証拠、結果、理由、判断主体、日時を記録する。LLMの推奨とPython Gateの判定は別レコードにする。

Holdout照会には `cohort_id`、対象期間manifest、候補全体のhash、照会回数、露出履歴、親候補、公開した情報の範囲を保存する。同じ期間の名前を変えて照会枠を増やさない。正式な詳細結果は保護されたビューへ保持し、研究側のMemoryへ混入させない。

## 5. 追記・訂正・再計算

状態変更をイベントとして残し、現在状態のビューはそこから更新する。初期は専用の大規模event-sourcing基盤を導入せず、SQLiteのtransaction内でイベントと現在状態を整合させる案とする。

1. trial開始前にIDと入力条件を登録する。
2. artifactは一時領域で生成し、検査・hash・完了manifestが揃った後に参照を確定する。
3. 既存artifactを上書きする場合は、新版として別IDを作る。
4. 採点不具合が判明したら、旧結果を残したまま無効化理由と再採点IDを付ける。
5. 新scorerでの結果を、旧scorerのCampaign順位へ無条件に混ぜない。

Git・DB・外部artifact storeを1つのtransactionにできるとは仮定しない。途中で停止して孤立したartifactや不足参照が生じた場合に、完了receiptから照合できるようにする。

すべての**試した候補の証拠**を保持する方針は、学習の全batchや全一時checkpointを無条件に永久保存する意味ではない。保存する証拠の範囲と容量を事前に決め、仮説・コード・設定・正式結果・失敗理由・再現に必要なartifactを失わないようにする。削除や保持期間の変更は、研究Agentの裁量では行わない。

## 6. 記憶の4層と固定ルール

| 層 | 内容 | 初期実装案 |
|---|---|---|
| Working Memory | 現在の仮説と実験計画 | run/trialごとの構造化入力 |
| Episodic Memory | 個々の実験と成功・失敗 | digest + Registry参照 |
| Semantic Memory | 論文、データ仕様、一般化可能な知識 | 出典と確認日付きMarkdown |
| Procedural Memory | 検証された実行手順 | Codex Skillsと版管理 |

固定policyはこの4層を管理する側に置く。使用頻度が少なくても、Holdout・予算・権限・採点規則を忘却対象にしない。

MLEvolverの「個別記録を保持し、必要部分を詳細取得する」という機構を参考にするが、金融用途で同じ効果が出るかは未検証である。研究でいうlessonとCodexの手順Skillの違いは[関連研究](research/related-work.md)に整理した。[MLEvolver原著](https://arxiv.org/html/2611.28244v1)

## 7. Experiment digest

各digestには、少なくとも次を含める。

- experiment ID、親、対象Campaign、元記録への参照。
- 何を変え、何を変えなかったか。
- 正式な主指標・baselineとの差への参照。
- 実行・評価の成否と重要な異常。
- 観測された事実と、まだ確かめていない解釈。
- 次に検証できる問い。

全履歴を1つの要約文へ吸収しない。選ばれた元実験のコード、設定、metrics、エラー情報へ戻れるようにする。数値は正本から表示し、LLMによる要約の転記間違いを正式結果に反映しない。

初期検索は、Campaign、target、モデル系統、変更要素、失敗種別、期間、適用状態による条件検索とする。必要に応じて全文検索を足し、embeddingや知識グラフは検索の不足を測ってから検討する。

検索条件、返したrecord IDと版、取得された詳細、token使用を記録する。これにより、後のメタ研究で記憶検索の変更を比較できる。

## 8. Lessonの構造とライフサイクル

| フィールド | 意味 |
|---|---|
| `lesson_id`, `version`, `summary` | 教訓の識別と短い内容 |
| `applicability` | data/target/model/regime/hardware等の適用条件 |
| `evidence_experiment_ids` | 支える実験 |
| `counterexample_ids` | 反例・矛盾した実験 |
| `status` | tentative / replicated / contradicted / invalidated / archived等 |
| `source_urls`, `verified_at` | 外部情報の根拠と確認日 |
| `last_used_at`, `selection_count` | 検索・利用状況 |
| `inactive_reason`, `supersedes` | 退避・改訂理由 |
| `visibility_scope`, `provenance_refs` | 閲覧範囲と由来 |

「この期間では正則化を強める変更がbaselineより改善した」という観測と、「正則化は常に強い方がよい」という一般論を分ける。1回の結果は通常 `tentative` であり、再現や反例の確認に応じて更新する。confidenceを数値化する場合も、LLMの自信を統計的確率として保存しない。

未使用のlessonは活動中の検索対象から退避できるようにする。退避は履歴の物理削除ではない。利用回数だけでなく、適用条件、反例、関連する市場局面も確認する。元の証拠が無効化された場合は依存するlessonも再確認する。

lessonから手順Skillへの昇格は、一般化できる操作、再現可能な入力と出力、失敗条件、必要権限が明確になった段階で行う。手順の版を変えた後は、次のRunから適用して検証する。[Skills](skills.md)を参照。

## 9. データ・target・scorer変更時の失効

v5のera/匿名IDに基づく教訓を、v6のdate/銘柄ID・Jupiter targetへ無条件に持ち越さない。具体的な変更点は[データと指標](data-and-metrics.md)、公式の現行契約は[Numerai Data](https://docs.numer.ai/numerai-tournament/data)を参照。

| 変更 | 必要な扱い |
|---|---|
| データsnapshot更新 | 指標比較の同一性を確認。旧snapshotの記録は保持 |
| target/予測期間の変更 | split・label成熟・lessonの適用条件を再検証 |
| 特徴量schema・順序の変更 | モデル・前処理・予測契約を再確認 |
| scorerやneutralizerの変更 | 結果を別版で記録し、比較条件を揃える |
| regime定義の変更 | 旧定義を保持し、結果を見て有利な分類にしたか追跡 |
| SDK/LLM/Skillsの変更 | Run版を分け、研究方法の比較を汚染しない |

旧記録は「誤り」とは限らず、「新条件への適用が未確認」であることも多い。`invalidated` と `out_of_scope` 等の適用範囲の違いを区別する。

## 10. HoldoutとMemoryのアクセス境界

Registry完全版と研究向けビューを分ける。Research・Builder・Evaluatorは、許可されたTrain/Research Validation由来の情報を参照する。Reviewerにも役割上必要な範囲を明示する。

閲覧制限は、元データだけでなくmetrics、図、ログ、digest、lesson、検索索引、共有cacheにも伝播させる。生成された要約は、元情報の権限より公開範囲を広げない。複数資料をまとめた要約は、それぞれの制限を引き継ぐ。

公開targetの再取得、全期間Diagnostics、他の候補のHoldout結果から推測できる経路も[評価とHoldout](evaluation-and-holdout.md)に従って管理する。合否だけ返す場合も、照会によって情報を得た事実は消さない。

LLMが持つ元々の知識まで完全に消去できるとは仮定しない。ここで保証する対象は、プロジェクトのデータ・履歴・ツールを通じた情報経路と、その露出記録である。

## 11. LLM Wikiとの関係

既存LLM Wikiは、出典付きの一般知識、関連研究、採用した設計判断をまとめる候補とする。個別trialの正確な数値・全予測・モデルartifactの正本はRegistryに保持し、公開可能なexperiment IDや資料参照で接続する。

Wikiへ同期する場合も、lessonの状態、確認日、適用条件、公開範囲を保持する。Holdout由来の教訓や秘密の実験成果を一般知識として公開しない。この文書の作成はWikiへの同期や公開を実装したことを意味しない。

## 12. 初期の受入条件

1. 任意のtrialからコード・データ・scorer・予測・metricsへ追跡できる。
2. `failed`、`invalid`、欠測、数値0を区別できる。
3. 棄却した候補と再試行も残り、最良候補だけの台帳にならない。
4. digestから元実験へ戻れ、lessonの根拠と反例を取得できる。
5. 新データ版やtarget変更時に、旧lessonが自動的な恒久ルールとして適用されない。
6. Holdoutの詳細が研究向け検索・要約・cacheへ流れない。
7. Controller再起動後に、完了済みjob・未完了artifact・予算を照合できる。

実装前に確定する保持期間、artifact保存先、schemaの必須項目は[未確定事項](open-questions.md)へ集約する。
