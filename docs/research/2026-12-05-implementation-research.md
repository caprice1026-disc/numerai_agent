# Numerai × Codex 自己改善ML研究ラボ：詳細設計のための実装調査

> 保存版：本リポジトリを作成する前にまとめた2026-12-05の調査記録。本文の「今回未実施」は当時の調査範囲を指す。ユーザーがその後選択した方針と現在の有効な設計は、[設計判断](../decisions/README.md)および[文書一覧](../README.md)を参照。性能数値や外部仕様は当時の資料に基づく。

調査日：2026年12月5日（日本時間）

状態：一次資料・公開コード・ローカルCLI仕様の調査。以下の「提案」は未実装であり、性能検証済みの完成設計ではない。

## 1. 結論と採用する方向

ユーザーが選んだ構成は実現可能。最小構成は、Python Orchestratorが公式Python Codex SDKを使って研究セッションを管理し、Research・Builder・Evaluatorをネイティブのサブエージェントへ分担する形がよい。ReviewerとMeta-Researchはそれぞれ新規セッションを作る。固定Python評価器、実験台帳、予算、Holdout、昇格判定は研究セッションの外に置く。[S01–S04]

最初の研究課題は、Classic v6.0の明示的な `target_jupiter_60` を予測する小さなLightGBMとし、同じ検証日・銘柄で計算した日付別Numerai Corrの平均を比較する案を推奨する。これは研究ループを成立させるための初期目的関数であり、現在の報酬やライブの追加貢献を直接最大化する指標ではない。[S07–S11]

研究の簡潔さを保つため、autoresearchから変更範囲の限定・固定予算・ベースライン比較、RD-Agentから仮説と実験の処理契約、MLEvolverから実験ごとの要約と詳細記録の再取得を採用する。RD-Agent全体を導入することや、未確認のMLEvolverパッケージへ依存することは必要ない。[S19–S23]

## 2. 前回の説明から更新・明確化が必要な点

| 論点 | 今回確認した内容 | 設計への影響 |
|---|---|---|
| CodexをPythonで制御 | 公式 `openai-codex` SDKのstable版がある。対応runtimeを依存として固定する | Python SDKを第一候補にする。自作JSON-RPC clientは初期不要 |
| サブエージェント | 現行の役割定義は `.codex/agents/*.toml`。親のsandbox・承認・MCP設定を継承する | 役割ごとの文章だけではデータアクセスを分離できない |
| 独立Reviewer | 新しい `thread_start` を使う。resume/forkは履歴を継承する | 専用設定と凍結したレビュー資料を渡す |
| Numeraiのデータ | v6では `date`、`numerai_ticker`、明示的なJupiter 60日targetを扱う | 旧era・匿名ID前提を新設計へ持ち込まない |
| Numerai公式実験Skill | 確認した版にはv5.3・Ender20・BMCを前提とする指示が残る | v6、目的指標、予算、Holdout方針へ適合させて版管理する |
| SDKによる診断結果取得 | 実メソッドは `diagnostics(...)`。前回の `diagnostic(...)` は誤り | メソッド定義を基準にadapterを書く |
| 学習済みモデル投入 | SDKにも `model_upload(...)` が存在する | MCPだけに依存しなくてよい |
| MLEvolver | 論文と機構は確認。公式の実行可能なリポジトリは今回確認できなかった | 設計原理を参考実装する研究として扱う |
| MLEvolverのSkill | タスク固有の再利用可能な教訓 | Codexの手順パッケージであるSKILL.mdと分ける |
| 最大19.2%改善 | MLEvolver論文のKernelBench高速化指標に関する数値 | Numeraiの予測精度改善率として引用しない |

根拠：[S01–S03][S07][S14–S15][S23]。ドキュメント、サンプル、SDKに更新時期の差があるため、実装時には採用版と実際のschemaを固定する。

## 3. Codexの役割と通常プログラムの責任

### 3.1 役割の分担案

| 担当 | 実行方法 | 主な入力 | 主な出力 |
|---|---|---|---|
| Research Director | Python Orchestrator | 研究条件、台帳、予算 | 次の試行・停止・昇格の判断 |
| Research Agent | Codexサブエージェント | 文献、許可された過去実験、研究条件 | 仮説、根拠、変更する要素、期待する比較 |
| Builder Agent | Codexサブエージェント | 仮説と実験契約 | コード変更、設定、モデル候補 |
| Training Runner | 制限付きPython実行環境 | 凍結したコードと許可された学習データ | モデル、予測、実行記録 |
| Fixed Evaluator | 固定Pythonプログラム | 予測表、対象期間の正解、固定仕様 | 正式な数値・検査結果 |
| Evaluator Agent | Codexサブエージェント | Fixed Evaluatorの結果 | 解釈、異常の指摘、次の実験案 |
| Reviewer | 新しい独立Codexセッション | コードsnapshot、再現手順、正式評価 | 根拠付きの指摘、再現性・リーク判定 |
| Registry / Gate | Python | 不変の実験成果物、事前条件 | 履歴保存、候補選択、照会制限 |
| Deployment / Monitor | PythonとNumerAPI、必要時MCP | 合格した成果物、限定権限 | 提出状態、確定ライブ成績 |
| Meta-Research | 独立Codexセッション | 研究プロセスの履歴 | プロンプト・記憶検索・探索戦略の変更案 |

Evaluator Agentは数値を作らない。数値採点と解釈を分離することで、ユーザーの希望する三役分担と固定評価器を両立できる。

Research→Builder→評価には依存関係があるため、常に3者を同時実行する必要はない。文献調査、独立した候補、ログ分析など、独立した作業を並行化する。初期の学習ジョブは1つずつ動かす提案とし、時間・メモリを測ってから並列数を増やす。

### 3.2 現行Codexの接続点

公式SDKには `Codex` / `AsyncCodex`、`thread_start`、`thread_resume`、`thread.run(..., output_schema=...)`、turnのstream・interruptなどがある。`codex exec --json --output-schema` は単発実行の代替になる。[S01–S04]

現在の役割定義例は次の形。これは文書上の設定案であり、今回リポジトリへ導入していない。

```toml
# .codex/config.toml
[agents]
enabled = true
max_concurrent_threads_per_session = 3
```

```toml
# .codex/agents/evaluator.toml
name = "evaluator"
description = "固定評価器の結果を分析する"
developer_instructions = """
正式なmetrics artifactを参照して分析する。
評価器、分割、予算、昇格条件を変更しない。
欠損値や失敗を推定値で埋めない。
測定された事実と解釈を分けて返す。
"""
```

この並行数上限は親を除く同時子thread数であり、総実験回数や総費用の上限ではない。また、roleファイルに読み取り専用と書くだけでは独立したOS権限は作れない。[S03]

### 3.3 独立Reviewerの意味

新しい会話に、候補のコード、仮説、データmanifest、正式な評価結果、再現コマンドを渡す。Builderの会話全体や「このモデルを採用すべき」という主張は必要ない。

fresh threadでも共通のAGENTS.md・Skills・memory・MCPが再び見える場合がある。Reviewer専用の設定、参照資料snapshot、必要最小限の記憶を使う。これは会話履歴の独立性を高める設計であり、同じ基盤モデルの誤りを完全に独立にする保証ではない。`review/start` だけを呼ぶことや、API返却履歴を省略することは新規セッションの代わりにならない。[S01–S02][S05]

### 3.4 実際に分担したことを記録する

今回の調査環境のCLI `0.172.0-alpha.2` から、無認証・無推論でapp-server schemaを生成した。親thread ID、session ID、role、spawnを表す協調ツール項目が存在した。したがって「分担した」という文章だけでなく、実際の子thread生成を監査する設計が可能。

ただしこのalpha版を採用版に指定するものではない。公式文書と生成schemaにはイベント名の差もあったため、採用SDK/runtimeで実イベントと親子usageの取得範囲を小さく検証する必要がある。項目の存在はこの調査環境で生成したschemaによる確認であり、S05はapp-serverの一般仕様を参照している。[S05]

## 4. 最も簡単なモデル・目的関数から始める

### 4.1 最初のキャンペーン案

| 項目 | 初期提案 |
|---|---|
| データ | Classic v6.0の固定snapshot |
| モデル | CPUで実行する小さなLightGBM |
| 特徴量 | 公式small setの数値列。国の文字列列は最初は除外 |
| target | `target_jupiter_60` を明示 |
| 評価単位 | `date` ごとの横断面 |
| 主目的 | 日付別Numerai Corrの単純平均 |
| 主比較 | 同じfoldで学習した固定LightGBM |
| 探索範囲 | 正則化、木の深さ、特徴量選択などを狭く定義 |
| 初期の停止条件 | 固定した試行回数・総時間・再試行上限 |
| ライブ | オフライン評価基盤が安定してから、ステークなしで観察する案 |

公式 `hello_numerai.ipynb` も小さなLightGBM、数値small set、dateごとの採点を使用している。ただしチュートリアルのサンプリングや期間除外は、そのまま厳密な研究用の時点整合性を証明するものではない。[S08]

### 4.2 Numerai Corrの位置付け

Numerai Corrは単純なPearson/Spearmanではない。予測の順位・正規分布化、ターゲットの中心化、符号付き1.5乗を含む公式定義がある。初期は公式 `numerai_tools.scoring.numerai_corr` を版固定して利用する。[S09–S10]

初期目的関数の提案：

\[
J(m)=\frac{1}{|D|}\sum_{d\in D}\operatorname{NumeraiCorr}(\hat y_{m,d},y_d)
\]

`D` は実験開始前に固定された、評価可能なResearch Validationの日付集合。候補ごとに欠損行や不都合な日付を除外して集合を変えない。

正式結果には、日付別スコア、同じ日付のbaselineとの差、期間別成績、分散、予測の欠損・ID不一致、実行時間・メモリを保存する。平均だけが良くても、特定期間の悪化や不正なカバレッジを見落とさないためである。

Corrの平均/標準偏差を「score Sharpe」と呼ぶ場合も、売買損益のSharpeとは明確に分ける。予測順位だけから手数料後の運用収益率を算出したとは扱わない。

### 4.3 指標を増やす順序

1. 日付別Numerai Corrと固定baselineとの差を再現する。
2. 日付に対応するneutralizerを読み、公式NCORRを追加する。
3. 固定参照モデルへのneutral contributionを補助的に評価する。
4. ライブのNCORR・NMMCをround設定と確定状態付きで観察する。

NCORRは、任意のneutralization処理の後に通常のNumerai Corrを呼べば同じになるわけではない。現在の公式 `neutral_correlation` と `neutral_contribution` をそれぞれ利用し、入出力と版を合わせる。公式changelogには参照モデルの中立化に関する修正もあり、採点ライブラリの更新を無条件に混ぜない。[S10–S11]

現行v6資料にはNCORR/NMMCへの移行説明があり、旧roundの設定は保持される。報酬重みを研究コードに固定せず、実際のround score configurationを保存する。今回、認証付きのライブAPIで動作は確認していない。[S12]

### 4.4 公開ベンチマークの扱い

公式v6 notebookの参照列は `lgbm_jupiter_60`、結合キーは `numerai_ticker` と `date`。固定参照とのローカルcontributionは、変化するライブMeta ModelへのNMMCやライブNBMCと一致する保証がない。[S08]

現行v6の全benchmarkについて、各日付の厳密な学習履歴・OOF保証は今回確認しきれていない。初期の採否は同じfoldで学習する自前の固定baselineを主にし、公開benchmarkは補助に使う。[S13]

## 5. データを4段階に分ける具体的な意味

| 層 | 使う目的 | 研究側へ返す情報 | 管理方法の提案 |
|---|---|---|---|
| Training | 学習、内部early stopping | 学習に必要な範囲 | fold時点で利用可能なlabelのみ |
| Research Validation | 反復する候補比較 | 期間別の正式metricsと解釈可能な情報 | 試行・選択履歴をすべて記録 |
| Sealed Holdout | 凍結候補の最終確認 | 初期は限定した判定。詳細は保護された台帳へ | cohort、照会回数、露出履歴を管理 |
| Live Evaluation | 提出後の将来評価 | 確定/暫定を区別した成績 | model versionとroundを対応付ける |

4段階は、この研究ラボの評価上の役割である。Numeraiがそのまま4種類の秘密データファイルを提供するという意味ではない。公開validationの一部を内部Holdoutとして管理することと、世界から非公開なデータであることを区別する。

early stoppingや特徴量選択にResearch Validationを使えば、その期間もモデル選択に使ったことになる。初期はearly stopping用の区間を各Training foldの内部で確保するか、固定した学習回数を使う。

## 6. Purged Walk-Forwardと情報漏洩防止

### 6.1 行数ではなく日付と情報の利用可能時刻で分ける

Numeraiは同じ日時に多数の銘柄がある。銘柄行をランダムに分けるのではなく、同じ `date` の全銘柄を同じfoldへ置く。scikit-learnの `TimeSeriesSplit(gap=...)` はサンプル数のgapなので、多銘柄の表へ直接指定しても営業日のgapにはならない。[S07][S25]

各サンプルまたは日時に、以下の意味を持つ情報を対応付ける案とする。すべてが公式Parquetの既存列であると主張するものではなく、Data Adapterが明示的に管理する契約である。

- `feature_as_of`：その特徴量が表す時点。
- `label_start` / `label_end`：targetが参照する将来リターンの区間。
- `label_available_at`：そのtargetが学習に利用可能になる時刻。
- `training_cutoff`：foldで想定する学習時点。

学習へ渡す行は `label_available_at <= training_cutoff` を満たす必要がある。さらに、学習labelの参照区間と検証対象の情報区間が重なる行をpurgeし、必要な遅延・bufferを反映する。

公式資料はJupiterを60D2Lとして説明しており、target期間だけでなくreturn lagとデータ遅延を区別する。したがって「60日だから12era」や、単純なカレンダー日付差で全ケースを処理しない。[S12][S26]

### 6.2 公式サンプルから引き継ぐものと追加するもの

v6 hello notebookには、null targetの除外、validation種別の選択、最終学習日からBDay(60)を使う除外例がある。Models文書の8/16era purgeは旧v4/v5の説明と明記されている。どちらも、そのまま普遍的なv6の時点整合性ルールにはしない。[S08][S13]

追加する実装条件の提案：

1. 選択したtargetの公開時刻・営業日・lagの規則を確定する。
2. 過去時点で未確定だったlabelは、現在のファイルに値があってもそのfoldで学習に使わない。
3. 特徴量の補完・標準化・選択は原則各Training fold内でfitする。
4. targetを変更したら分割仕様を再検証する。
5. 同じ日時を二重採点しないよう、集約ルールを固定する。
6. 不明なavailabilityは推測で学習へ入れず、保守的除外または評価不能として記録する。

厳密なpast-only walk-forwardでは、通常のPurged K-foldにある「検証の後の学習区間」自体が存在しないfoldもある。purgeとembargoという用語だけをコピーせず、どの境界のどの情報を除外するかを仕様化する。[S27]

### 6.3 未成熟targetと特徴量の型

現行v6資料では未成熟targetはnullとされている。選択したtarget列を基準に除外する。ただしnullでないことは「過去の学習時点で既知だった」ことの証明ではない。[S07]

数値特徴量にも元値・欠損を保持するものがあり、全列をint8へ変換したり、全欠損をbinの中央値で埋めたりする処理は避ける。初期は数値small setを明示し、dtypeと欠損処理をモデルの契約として固定する。[S07–S08]

### 6.4 市場レジーム

最初は事前に決めた連続年・半期などの期間別評価を必須にする。その後、過去情報のみで定義できる高低ボラティリティ等のラベルを追加する。外部市場データを使う場合は時点整合性とデータ出典も追加する。

スコアを見てから都合の良い期間境界へ変更しない。市場レジームごとの成績は頑健性を判断する材料であり、全期間の値動きを知った状態で作る万能な相場分類ではない。

## 7. Sealed Holdoutを保つ仕組み

### 7.1 照会の制限

PoCの初期案は、1つの研究キャンペーンで選んだ1候補を、未使用cohortへ1回だけ照会する方式とする。これは統計的に万能な回数ではなく、反復適応を減らす保守的な運用案。

候補選択前に目的関数・合格条件を固定し、照会前にモデル重み、前処理、特徴量、neutralization、アンサンブル比率、欠損処理まで凍結する。同じ成果物の再実行は結果cacheで扱い、変更した成果物は別照会とする。

合否だけでも情報は漏れる。失敗後に同じ期間へ調整を繰り返せばResearch Validation化する。cohort名やバージョン番号を変えても、既に見た期間が新しく独立になるわけではない。期間の重複、親モデル、過去の結果、記憶への流入を台帳で追う。[S28]

更新には、予測後に新しく成熟した将来データなど、未露出の区間を使う。区間間のlabel重複も確認する。過去のHoldoutを研究用へ解禁する場合は「退役済み」と記録し、以後の確証評価には使わない。

### 7.2 アクセス境界

研究側のディレクトリからHoldoutを隠しても、同じ公開targetをネットから再取得できるなら封印にならない。今回の構成では次の境界を設ける提案とする。

- 研究セッション全体に、許可されたTrain/Research Validation情報だけを提供する。
- 任意のデータ取得を制限し、文献は管理されたretrieval brokerまたは事前取得資料から渡す。
- 広範囲なweb調査を必要とする場合は別の文献調査セッションを用い、許可した文献artifactのみ戻す。
- Holdout、提出用credential、全診断結果は別の実行環境に置く。
- Registryの完全保存領域と、研究エージェントが検索できるビューを分ける。
- ログ、共有cache、Reviewer資料、LLM Wiki、教訓の検索にも同じ閲覧範囲を適用する。

Codexのサブエージェントは親の権限を継承するため、この分離をroleの指示だけで済ませない。[S03]

### 7.3 予測と採点の分離

Holdout評価は、隔離した推論プロセスに特徴量だけを渡し、その出力の予測表を信頼側の固定評価器へ渡す構成がよい。固定評価器は正解を持つが、生成されたPythonやpickleを読み込んで実行しない。

採点前に、日時・銘柄キーの完全一致、重複なし、対象行数、有限値、予測列、評価可能な日付を検査する。欠損予測を黙って除外し、都合の良い行だけ採点することを防ぐ。

### 7.4 Numerai Diagnosticsも情報の出口になる

Model Uploadsはvalidationに対する自動Diagnosticsを作る。内部Holdoutを含む全期間の結果が研究側へ戻れば、集計値だけでも適応に使えてしまう。[S16]

反復研究ではResearch Validationだけのローカル採点を使い、公式Diagnosticsとその取得はGate側で管理する。すでに閲覧した全期間Diagnosticsに含まれる日時を、新規のsealed期間として扱わない。

## 8. 実験回数・多重検定・不確実性

大量試行から最良結果だけを選ぶと成績が上振れする。PBOやDeflated Sharpe Ratioは、この選択バイアスを扱う先行研究である。[S29–S30]

初期から導入する対策の提案：

1. 実験開始前にtrial IDを発行する。
2. ハイパーパラメータ、特徴量選択、seed選び、target選択、アンサンブル探索も記録する。
3. 失敗・中断・途中棄却・再試行を消さない。
4. Research Validationの改善を、独立な確証結果とは呼ばない。
5. 独立Holdoutに照会する候補数と条件を事前固定する。
6. 候補とbaselineの同日スコア差を保存する。

日次・週次の60日先スコアは相互に依存する。銘柄行数を独立標本数に使ったり、日付を独立とみなして通常の標準誤差を出したりしない。比較には日付別差の系列を用い、block bootstrapやHACなど、時系列依存を扱う推定を検討する。手法ごとの定常性・期間長・lag選択の前提を確認する。[S31–S32]

複数候補を確証評価する場合は、結果を見る前に候補群を凍結し、妥当な個別検定が成立する条件でHolm等の補正を検討する。適応的に作り続けた候補へ単純な補正を後付けして、すべての漏洩が解決したとは扱わない。

DSRをNumeraiの相関スコア列へそのまま適用し、投資収益率の有意性を証明したとすることも避ける。初期実装で優先するのは、照会設計と記録、同一期間比較、時間依存を考慮した不確実性の表示である。

## 9. 実験Registryと処理契約

### 9.1 最小の状態遷移案

通常の研究：`planned → building → training → scoring → analyzed → reviewed → recorded`

別の昇格処理：`candidate_frozen → holdout_checked → promotion_eligible → deployed → live_observed`

失敗・中断は状態として残す。モデルの改良採用とライブ投入を同じ操作にしない。

RD-Agentの実コードにも、仮説生成、実験化、実装、実行、feedback、recordの分離、checkpoint再開、反復数・総時間の制御がある。これを参考に、小さなPython状態機械として実装する案である。[S20–S22]

### 9.2 必須の記録

| 分類 | 保存する内容の提案 |
|---|---|
| 系譜 | run / trial / hypothesis ID、親実験ID、再試行元ID |
| 再現条件 | commit、dependency lock、seed、hardware、SDK/runtime |
| データ | dataset version、取得round、snapshot hash、feature set、target |
| 評価条件 | split version、scorer version、評価日時集合、regime定義 |
| 成果物 | model hash、prediction hash、正式metrics、ログ |
| 実行 | 状態、exit code、開始終了、CPU/GPU時間、peak RAM |
| エージェント | root/child/reviewer thread ID、LLM設定、Skills版、memory snapshot |
| 研究情報 | 仮説、変更点、結果の解釈、根拠、反例、次の疑問 |
| 判定 | 改善採用、Holdout照会、昇格、デプロイ、ライブround対応 |

正式metricsと、LLMの解釈は別フィールドにする。ログからLLMが読み取った推定値を正式スコアへ置き換えない。NaNや失敗は専用状態で表し、成功した0点と混同しない。

初期はSQLiteを単一のPython writerから更新し、大きな予測表はParquet、コードはGit、モデルはhash付きartifactとして参照する案が扱いやすい。役割ごとに別DBを書かせる必要はない。

### 9.3 予算と停止

Orchestratorが、試行開始前に総試行数、同時実験数、残り時間、修正回数、Holdout照会枠を確認する。LLMの指示に「予算を守る」と書くだけにしない。

Codexにはusageと中断のAPIがあるが、root threadのusageが全子threadを自動で合算することは今回確認できなかった。親子IDで記録し、累積値の重複加算を避ける。SDKのTurnHandleは自身のturn IDに対応する通知を扱うため、親のstreamだけで全子agentのusageを収集できるとは仮定しない。取得できなかった使用量は0にせず未確定として残す。使用量が後から届くため、観測値による停止だけで厳密な費用上限になるとは限らない。[S02][S05]

学習runnerには実行時間・メモリ・CPU数の外側の制限を置く。Codexのstreamを閉じただけで子学習processが停止したとは扱わず、interrupt、job停止、終了確認を行う。再起動時は実行IDと状態を照合し、同じ学習やアップロードを重複開始しない。

## 10. 研究記憶・Codex Skills・Meta-Research

### 10.1 MLEvolverから取り込む記憶の形

MLEvolverのContext Foldingは、各試行の短いdigestを保持し、必要な試行だけ元記録へ展開する方式。論文のSkill Deletionは5回連続未選択の教訓を活動中のカタログから外すが、実験履歴やstanding rulesは消さない。[S23]

今回の提案は、以下を分けること。

| 記憶 | 保存・利用方法 |
|---|---|
| 実験の証拠 | 不変のコード・予測・評価・ログ |
| 個別digest | 何を変え、どうなったかの短い索引 |
| 教訓 | 適用条件、根拠実験ID、反例、暫定/再現済みの区分 |
| 活動中の教訓 | 研究に必要な少数を検索して提示 |
| Codex Skills | 検証された実行手順を版管理 |
| 固定ルール | 評価・権限・予算の管理仕様。使用回数で削除しない |

市場やtargetが変わるため、未使用教訓は物理削除せず検索対象から退避できる設計がよい。初期はSQLiteの条件検索とMarkdown/JSONの索引で始め、必要性を測ってからembeddingや知識グラフを追加する。

LLM Wikiには、出典付きの一般化可能な知識と採用した設計判断を置く案が合う。巨大な予測表や全trialの数値正本はRegistryに置き、experiment IDでつなぐ。今回Wikiへの書込みは行っていない。

### 10.2 Skillsの役割

ユーザーが選んだ `numerai-research`、`ml-experiment`、`financial-ml-review`、`experiment-analysis`、`research-memory`、`numerai-model-upload`、`live-performance-review`、`meta-research` を維持する。

Codexのrole定義は `.codex/agents/`、再利用手順は `.agents/skills/` と分ける。[S03][S06]

Numerai公式Skillは参考にできるが、確認した実験設計Skillには旧データ・指標・無期限に近い反復方針が残る。上流のrevisionを記録し、データ仕様、終了条件、出力契約をこのプロジェクトへ適合させる。[S15]

### 10.3 Meta-ResearchもCodexで実施する

初期は研究プロンプト、仮説の選び方、記憶の検索、手順Skillの改善案を作らせる。評価器、分割、Holdout制限、予算上限を、その変更を評価されるエージェント自身の編集対象には入れない。

研究方法A/Bを比較するときは、データ、開始モデル、LLM設定、Skills、memory snapshot、検索・レビュー・再試行を含む総予算を揃える。モデル昇格用Holdoutとは別の小さな研究能力評価タスク群で比較する。メタ評価セットも再利用すれば過学習するため、最終確認用の未使用課題を分ける。[S24]

最初のメタ研究は変更案とshadow比較までとし、採用する版は次の研究runから有効にする。進行中のrunへ新しいSkillを随時混ぜない。

## 11. Numerai API・MCPの具体的な接続

### 11.1 役割分担

| 処理 | 最初の実装候補 |
|---|---|
| ファイル一覧・データ取得 | Python NumerAPI |
| 学習 | 自前Training Runner |
| 大量の反復採点 | ローカル固定Python評価器 |
| 公式診断 | GateからNumerAPIまたはGraphQL/MCP |
| モデル管理・状況確認 | Numerai MCP |
| 定期デプロイ | 決まった状態機械からNumerAPI/MCP adapter |
| ライブ監視 | Python。roundとmodel versionを保存 |

公式MCP endpointは `https://api-tournament.numer.ai/mcp`。公式導入スクリプトと手動設定が公開されているが、今回は実行していない。API keyのscopeは投稿・履歴・アカウント・staking等を分離できる。[S17]

Research側へ提出credentialは配布せず、Deploymentに必要なscopeだけを渡す案とする。MCPのupload toolを隠しても、任意GraphQLとwrite可能credentialがあれば同じ操作ができる可能性があるため、実際の認可も分離する。

### 11.2 SDKで確認できたメソッド

```python
# 呼び出し形の参考。今回実行していない。
diagnostics_id = napi.upload_diagnostics(
    df=validation_predictions,
    model_id=model_id,
)
result = napi.diagnostics(model_id, diagnostics_id=diagnostics_id)

upload_id = napi.model_upload(
    "predict.pkl",
    model_id=model_id,
    data_version="v6.0",
    docker_image=selected_runtime,
)
```

実メソッド定義は `base_api.py` / 公式API referenceで確認した。返るIDは完了証明ではない。remote IDを保存して、診断完了、validation、モデルへの割当、意図したroundへの提出受理を確認する。[S14]

SDKのdiagnostics queryには旧metric欄が残る。v6のneutral指標の取得は、実装時にMCP tools/listやGraphQL schema、実応答で確認する。アップロードがtimeoutした場合も無条件に再送せず、同じremote処理が成立していないか照合する。

### 11.3 ホスティングに合わせる条件

公式標準環境は1 CPU、4GB RAM、10分実行、インターネットなし。学習は自前環境で行う。`predict(live_features, live_benchmark_models)` の呼出と入力indexへ整合する出力を用意し、Python・依存ライブラリを対応runtimeへ合わせる。[S16][S18]

runtimeはAPIから利用可能なものを確認し、採用したimage・依存lock・特徴量順序を記録する。初期の小さなLightGBMを、代表的な1日分の全銘柄で推論検査してから昇格対象にする。

ライブ監視ではsubmission欠落・失敗・実行時間・データ版と、成熟した予測成績を分ける。60営業日先の結果が未確定な段階の上下だけでモデルを頻繁に切り替えない。[S12]

## 12. リポジトリへの対応付け案

既存の提案構成を維持し、役割定義と固定契約だけを追加する。

| 場所 | 役割 |
|---|---|
| `AGENTS.md` | 研究方針、役割、変更範囲 |
| `program.md` | 現在のcampaignの目的・仮説探索範囲 |
| `.codex/agents/` | Research / Builder / Evaluatorのrole |
| `.agents/skills/` | 再利用する研究手順 |
| `orchestrator/` | 状態遷移、予算、Codex adapter、job管理 |
| `research/` | 文献・仮説・実験計画 |
| `models/` | 研究エージェントが変更するMLコード |
| `evaluation/` | 固定splitter・scorer・予測検査 |
| `registry/` | schema、台帳操作、artifact参照 |
| `memory/` | digest、教訓、検索索引 |
| `deployment/` | Numerai API/MCP、提出状態管理 |
| `monitoring/` | 提出・実行・確定成績の監視 |
| `meta_research/` | 研究方法の候補変更と比較 |
| `configs/` | campaign、runtime、固定policyの版 |
| `contracts/` | Hypothesis / Experiment / Metrics / Reviewのschema |

本物のHoldout label、提出credential、完全な秘密評価ログを、研究用checkoutへ置かない。実験コードを複数workerが変更する場合は別worktree/snapshotを使い、1つの作業領域に複数writerを置かない。

## 13. 実装前に行う技術検証と合格条件

| 段階 | 小さな検証 | 合格条件 |
|---|---|---|
| 1. Codex制御 | toy課題で3roleとfresh Reviewer | 実spawn・別threadを確認、structured outputを受理 |
| 2. データ契約 | v6 schema、target、日付キーを確認 | 必要列・型・coverage・snapshotを固定 |
| 3. 分割と採点 | 境界例、重複ID、欠損予測、未成熟label | 不正入力を拒否し、公式scorerと整合 |
| 4. ベースライン | 小さなLightGBMを同条件で再実行 | 再現可能な指標、所要時間・RAMを把握 |
| 5. 研究ループ | 少数の限定実験と故意の中断 | 全trialが残り、再開で二重実行しない |
| 6. Holdout境界 | パス・ネット再取得・診断・memory経路を確認 | 許可しない情報が研究へ流れない |
| 7. 公式連携 | scoped keyでschema・診断・runtime確認 | 仕様差を解消し、remote状態を追跡できる |
| 8. ライブ | 凍結候補を提出して監視 | 提出成功と成熟成績を区別して記録 |
| 9. メタ研究 | 記憶検索等の変更を同予算で比較 | 固定suiteで再現し、未使用課題でも確認 |

これは今後の試験計画であり、今回すべての試験を実行したという意味ではない。計算予算を決めるためのbaseline計測と、リーク防止を確かめる境界試験を優先する。

## 14. 未確定事項と次の詳細設計への入力

| 未確定事項 | 今回の到達点 | 次に確定する方法 |
|---|---|---|
| 採用SDK/runtime版 | APIとローカルschemaを静的確認 | stable版をpinし小さな実行で確認 |
| childの使用量集計 | 観測APIあり、rootで全量取得の保証は未確認 | 親子付きの実行と請求/usage対応を確認 |
| v6 labelの利用可能時刻 | null、60D2L、遅延の存在は確認 | Data Adapterで公開時刻規則を検証 |
| 実際のHoldout期間 | 期間案はまだ固定していない | data coverage・成熟度・既閲覧履歴から決める |
| CPU/RAM/費用上限 | 初期モデルの方向は決定可能 | ユーザーの実行環境でbaseline計測 |
| v6 Diagnosticsのfield | 文書とSDKに更新差あり | GraphQL/MCP schemaと実応答を照合 |
| benchmark学習履歴 | v6全体のOOF保証は未確認 | 主比較は自前fold baselineで開始 |
| MLEvolver実装 | 論文のみ確認 | 小さな独自memory adapterとして設計 |
| Meta-Researchの採用基準 | 別suite・同予算比較を提案 | 初期研究ループの実績から閾値を事前設定 |

現時点で詳細設計へ進める内容は、責務分担、初期モデルと目的関数、データ/評価契約、Registry、Holdout照会の境界、記憶モデル、SDK/API adapter、段階的な検証計画。性能閾値や期間・金額を根拠なく固定する必要はない。

## 15. 調査範囲

実施：公式ドキュメント、論文本文、公開GitHubソース、NumerAPI/Numerai採点コードの確認。ローカルCodex CLI helpとapp-server JSON Schemaの無認証・無推論での確認。

未実施：Codex SDKによる実際のモデル呼出、サブエージェント起動の疎通実験、大規模Numeraiデータ取得、モデル学習、MCPの導入、認証付きDiagnostics、ライブ提出、ステーキング、ユーザーのリポジトリやWikiへの書込み。

## 出典一覧

全資料の確認日は2026-12-05 JST。GitHubのmain/masterとオンライン文書は変更され得る。実装で再利用する際はcommit/package/runtimeを固定する。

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
