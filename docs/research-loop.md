# 研究ループと実行契約

状態：採用方針に基づく詳細設計案。Registry、SDKの役割確認、隔離runnerと、それらをつなぐ合成試行の一部は実装済み。本番研究の状態機械・情報境界・予算強制は未完成。

関連：[構成](architecture.md)・[Codex実行基盤](codex-runtime.md)・[評価とHoldout](evaluation-and-holdout.md)・[実装計画](implementation-plan.md)

## 1. 目的と初期範囲

Python Orchestratorが研究条件、実験状態、予算、停止、昇格を管理する。Research・Builder・EvaluatorはCodexのネイティブサブエージェントとして責務を分け、Reviewerは新しい独立Codexセッションにする。数値の正本は固定Python評価器が生成する。

小さなLightGBMと日付別Numerai Corrから始める方針は採用済み。固定したClassic v6.0 snapshot、CPU実行、明示的な `target_jupiter_60`、数値small setは具体化案であり、開始前に実仕様を確認する。同じfold・日時・銘柄の固定ベースラインと比較する。指標の意味、将来のNCORR追加、未成熟targetの扱いは[データと指標](data-and-metrics.md)に従う。

目的は、予算内で再現できる実験と検証を継続すること。反復するResearch Validationの改善、未使用Holdoutでの確認、ライブの将来成績はそれぞれ別の証拠として保存する。

## 2. 制御主体とエージェントの責務

| 担当 | 行うこと | 正式な出力 |
|---|---|---|
| Python Orchestrator | 固定条件を読む、予算予約、状態遷移、job照合、停止 | 実行命令とRegistryイベント |
| Research Agent | 許可された文献と過去実験から仮説を提案 | Hypothesis / ExperimentPlan |
| Builder Agent | 許可された変更範囲内でコードと設定を作る | コードsnapshot、BuildReport |
| Training Runner | 凍結したコードを制限付き環境で学習・推論 | モデル、予測表、実行receipt |
| Fixed Evaluator | 入力を検査し固定split/scorerで採点 | MetricsReport |
| Evaluator Agent | 正式な数値を解釈し、異常や次の疑問を示す | AnalysisReport |
| 独立Reviewer | 凍結した証拠を検査し、必要な再現確認を指示 | ReviewReport |
| Registry / Gate | 全試行を記録し、事前条件によって候補を扱う | 受理・棄却・昇格等のDecision |

エージェントは結果を提案し、Pythonがschemaと契約を確認して状態を進める。LLMが「合格」と書くだけでjobを開始したり、モデルを昇格させたりしない。Evaluator Agentによる分析はFixed Evaluatorの数値を変更しない。

Research→Builder→学習→採点には依存がある。初期は学習jobを1つずつ動かし、独立した文献調査やログ分析のみ必要に応じて並行する。サブエージェントを3役用意することと、常に3役を同時実行することは区別する。

## 3. 実験の単位

| 単位 | 意味 |
|---|---|
| Campaign | データ、target、目的関数、split、基準、探索範囲を固定した研究期間 |
| Run | 同じharness・Skills・memory snapshot・予算で進める実行単位 |
| Trial / Experiment | 事前に宣言した1候補の構成を比較する単位 |
| Job attempt | 実際の学習・推論・採点・再実行などの処理単位 |
| Evaluation request | 特定の予測artifactを特定の評価仕様で採点する照会 |
| Decision | 改善候補の選択、Holdout照会、昇格等の判断記録 |

1候補を事前固定した複数foldで学習する処理は、1trialと複数jobとして記録できる。内部でハイパーパラメータや特徴量を探索する場合は、その候補を子trialとして記録する。seedを見比べて選ぶ行為も探索である。同一入力を障害復旧のために再実行する場合は、元trialに関連付いた別attemptにする。

この分類は試行を追跡するためのものであり、各trialが統計的に独立であるという仮定ではない。詳しいスキーマは[Registryと記憶](registry-and-memory.md)を参照。

## 4. Campaign開始時に固定する条件

| 分類 | 固定する情報 |
|---|---|
| データ | snapshot、取得round、schema、利用可能時刻の規則、feature set |
| 目的 | 明示target、主指標、集約方法、改善を比較する日付集合 |
| 検証 | purged walk-forward分割、学習内の調整区間、regime定義 |
| 比較 | baselineのコード・設定・同fold予測 |
| 探索 | 変更可能なモデル範囲、依存ライブラリ、操作の種類 |
| 実行 | LLM/SDK/runtime、Skills版、memory snapshot、計算環境 |
| 予算 | 総時間、trial数、job数、再試行、並行数、LLM・計算資源 |
| 昇格 | candidate選択規則、Holdout照会規則、情報公開範囲 |

未確定の金額や期間を便宜的に埋めない。ベースラインの時間・メモリを測ってから有限の上限を決める。途中で主指標やsplitを変更する場合は新しいCampaignまたは明示的な契約改訂を作り、それまでの比較結果と混ぜない。

データの適格性、split、scorer、baselineを確認できない状態では研究反復を開始しない。採用版の不明な設定や、利用可能時刻が分からないlabelを黙って補うこともしない。

## 5. 通常の状態遷移

通常の進行は次の状態で表す。

`planned → building → training → scoring → analyzed → reviewed → recorded`

`recorded` は証拠と最終結果の保存が完了した状態であり、性能向上を意味しない。`outcome` と `decision` は状態から独立して持つ。

| 状態 | 入力・進入条件 | 完了条件と引継ぎ |
|---|---|---|
| `planned` | trial ID発行、仮説と変更範囲を登録 | 契約を検査し予算を予約 |
| `building` | Researchの計画、許可されたコードとデータ説明 | コード・設定・依存情報を凍結して登録 |
| `training` | コードhash、Train情報、runnerの制限 | 学習・必要な推論の成果物とreceiptを確定 |
| `scoring` | 予測表、評価spec、固定評価器 | ID・coverage・有限値を確認し正式metricsを保存 |
| `analyzed` | 正式metricsと公開可能な診断情報 | 事実と解釈を分けた分析を保存 |
| `reviewed` | frozen evidence bundle | 独立セッションの根拠付き指摘を保存 |
| `recorded` | 成否、数値、分析、reviewまたは未実施理由 | 全参照と予算実績を確定し次の候補へ |

失敗経路は、成功段階を偽装せず `recorded` に終端させる。例えば学習のOOMならmetricsは欠測であり、`analyzed` / `reviewed` を通ったことにはしない。途中状態、例外、skipした段階の理由をイベントに残す。

初期案は各有効trialを独立Reviewerへ渡す運用とする。review頻度は費用計測後に固定policyとして確定し、昇格候補のreviewを省略しない。レビューの有無を候補の成功・失敗に合わせて都合よく変更しない。

### 5.1 最小限の結果区分

| 区分 | 意味 |
|---|---|
| `success` | 契約どおりに実行・採点できた。性能改善とは別 |
| `failed` | コードや環境の障害で完了しなかった |
| `timed_out` | 外部の時間制限で停止した |
| `cancelled` | 利用者の停止、運用判断、予算管理によって中止した |
| `invalid` | 予測・データ・契約に違反し、比較可能な数値として受理できない |
| `inconclusive` | 実行したが、必要な証拠や確定値が不足して結論を出せない |

これらは設計上の候補語彙であり、実装済みenumではない。最終的な命名は契約定義時に固定する。

## 6. 段階間の契約

### 6.1 Research → Builder

Researchは、仮説の文章に加え、親実験、変更する要素、変えない評価条件、期待される比較、参照文献・実験IDを提出する。実装可能性と必要なデータを確認し、与えられていない財務情報や価格系列の存在を仮定しない。

初期は1候補で変える要素を絞る。複数要素を同時に変えた場合は、その組合せを評価した事実を記録し、個別要素の因果効果を断言しない。

### 6.2 Builder → Runner

コード、設定、特徴量の順序、補完等の前処理、依存lock、seed、入力・出力契約を確定する。Runnerは会話中の作業ディレクトリではなく、登録されたsnapshotを実行する。

Builderが評価器やsplit、予算、Registryを変更した場合は契約違反として受理しない。変更禁止を文章だけで表現せず、write可能な領域と実行権限でも保護する。別候補を同時に作る場合は別worktree/snapshotを使用する。

### 6.3 Runner → Fixed Evaluator

推論処理にはその評価層で許可された特徴量を渡し、採点に必要な正解は信頼側へ分離する。特にHoldoutでは、モデルを実行する環境にlabelを置かない。固定評価器は生成コードやpickleを読み込まず、受理可能な予測表だけを処理する。

日時・銘柄ID、期待行数、重複、型、有限値、coverageを検査する。候補の都合によって欠けた行や日付を除外しない。詳細は[評価とHoldout](evaluation-and-holdout.md)に従う。

### 6.4 Fixed Evaluator → Evaluator Agent

日付別・期間別metrics、同じ日付のbaselineとの差、検査結果、計算資源をartifact参照で渡す。Builderのstdoutから推測したスコアを正本にしない。出力には「観測した結果」「考えられる原因」「次に確かめること」を分けて記録する。

### 6.5 Evaluator → 独立Reviewer

Reviewerにはコードsnapshot、仮説、データとsplitのmanifest、正式metrics、再現手順を渡す。Builderの会話全体を継承せず、新規セッションを作る。共通のSkillsやMemoryによる影響もあるため、使用した設定と参照資料を記録する。

Reviewerは再現性、時点整合性、予測のcoverage、ベースライン比較、主張の根拠を確認する。重大な指摘があれば候補は昇格対象にしない。凍結後にコード・設定を修正した場合は、元trialを親とする新しいtrialとして再評価する。同じsnapshotを障害復旧のために再実行する場合だけ、同一trial内の別attemptにする。

## 7. 予算と停止

Orchestratorはjobを開始する前に予算を予約する。初期に管理する上限は次のとおり。

- Campaign/Runの総時間、trial数、job attempt数。
- 同時学習数、CPU数、メモリ、各jobの時間。
- Builderの修正回数、schema再生成回数、外部APIの再試行回数。
- LLMの使用量と費用見積り、外部計算資源の費用。
- Holdout照会枠と、公式Diagnosticsの取得範囲。

Research、親Codex、子エージェント、Reviewer、文献検索、分析、再試行も予算対象にする。usageを取得できなかった部分は0にせず未確定として保持する。累積usageの更新を受け取る場合は、同じ値を繰り返し合算しない。

SDK通知だけで厳密な金額上限を実現できるとは仮定しない。通知遅延と終了までの追加使用を考慮し、残予算の余裕とjob数・時間の外部制限を組み合わせる。具体的な観測APIは[Codex実行基盤](codex-runtime.md)で検証する。

停止時は新規jobを止め、Codex turnと関連する学習jobへ終了を要求し、実際の終了を確認する。streamを閉じたことだけを学習停止の証拠にはしない。

## 8. 失敗・再試行・再開

| 事象 | 処理方針 |
|---|---|
| Agent出力がschema不正 | 有限回の修正要求。失敗を記録して終了可能 |
| 学習コードの例外・OOM | 別attemptへ記録。修正は許可範囲と残予算内 |
| 予測に重複ID・欠損・非有限値 | 採点を拒否し、失敗理由を返す |
| 成績が改善しない | 有効な負の結果として保存。元コードを失わない |
| runnerとの接続切断 | remote job ID・実行環境・開始時刻を照合。即座に重複起動しない |
| Orchestrator再起動 | Registryとjob実態を照合して再開または終端 |
| artifactが途中まで書かれた | 完了manifestとhashが揃うまで採点対象にしない |
| Numerai側の処理がtimeout | remote IDを保存し成立済みか照合。無条件に再送しない |

各段階は `trial_id`、入力artifact hash、段階、attemptを対応付け、重複命令を識別できるようにする。jobを開始した後でreceipt保存に失敗したケースも想定する。外部処理を常に「厳密に1回」実行できるとは主張せず、照合・重複排除・再取得によって同じ効果の重複を避ける。

学習済みartifactと評価条件が同一なら、既存の正式結果を再利用できる。再実行を行った場合は元結果を書き換えず、結果の差と理由を記録する。

## 9. 最良候補の更新と昇格

Research Validationでの最良候補を更新する操作は、通常の探索内の選択である。候補ID、基準、比較結果を保存し、過去候補を削除しない。

保存済みの研究比較では、モデルと採点報告を照合し、同じ日付で測った平均 CORR 差から `research_winner` を記録する。ライブ側の採用は、別の履歴に運用担当者の署名付き判断を記録する。[採用台帳の実行記録](../.agent/model-selection-ledger.md)

ライブへ進む処理は別の状態遷移として扱う。

`candidate_frozen → holdout_checked → promotion_eligible → deployed → live_observed`

Holdout照会前に、モデル重みだけでなく前処理、特徴量、neutralization、アンサンブル、欠損処理まで固定する。初期案は、選んだ1候補を未露出cohortへ1回照会する運用とする。合否も情報であり、同じ期間を改名して再使用しても未露出には戻らない。

`promotion_eligible` は定義した条件を満たした記録であり、デプロイ完了を意味しない。提出方法・認可・remote状態の確認は[Numerai連携](numerai-integration.md)の責任とする。初期文書化段階では、ライブ提出やステーキングを実行しない。

## 10. 反復終了時に残すもの

各trialについて、少なくとも仮説、コード、設定、データ参照、評価条件、モデル・予測artifact、正式metrics、失敗情報、分析、review、使用量、最終判断を残す。これらを短い個別digestで索引化し、次のResearchが必要な元記録だけ取得できるようにする。

経験から得た教訓は、根拠と適用条件を伴う候補として記録する。1回の成功を即座に恒久的なSkillへ変換しない。運用方法は[Registryと記憶](registry-and-memory.md)、手順の版管理は[Skills](skills.md)を参照。

## 11. 初期実装の受入条件

1. ベースラインと少数の候補を、固定された条件で比較できる。
2. 実際のResearch・Builder・Evaluatorの子セッションと独立Reviewerを識別できる。
3. 成功・失敗・中断・棄却をすべて記録し、スコア欠測と0点を区別できる。
4. 故意の中断から、学習を重複起動せずに再開または終端できる。
5. 評価器、split、Holdout、予算の保護境界を研究側が変更できない。
6. 正式metricsの生成元と、コード・データ・評価条件を追跡できる。

これらは今後の受入条件であり、現在のリポジトリで検証済みの機能ではない。

## 12. 設計根拠

本ページの状態名と契約は本プロジェクトの設計案である。参考とした一次資料は、[autoresearchの実験指示](https://raw.githubusercontent.com/karpathy/autoresearch/master/program.md)、[RD-Agentの研究ループ](https://github.com/microsoft/RD-Agent/blob/main/rdagent/components/workflow/rd_loop.py)、[checkpointを扱う起動処理](https://github.com/microsoft/RD-Agent/blob/main/rdagent/app/qlib_rd_loop/model.py)。各研究から採る部分と採らない部分は[関連研究](research/related-work.md)に記録する。
