# 検証、過学習対策、Sealed Holdout

調査基準日：2026-12-05（JST）

状態：固定scorerと明示時刻による分割器を合成データで試験し、既露出の実データで技術採点も実施した。合成ファイルを使った限定的なアクセス制御を確認済み。保護された実 Holdout の運用は未検証。

## 1. 検証の目的

自律エージェントは、人間が手作業で行う場合より多くの候補を試せる。その分、Research Validationに偶然合う候補を見つける機会も増える。探索で上がった成績と、未使用データへ一般化した成績を区別する必要がある。[The Probability of Backtest Overfitting](https://www.davidhbailey.com/dhbpapers/backtest-prob.pdf)

この研究ラボでは、以下を通常のPythonプログラムが管理する。

- データの分割と利用可能時刻。
- 評価対象の日付・銘柄集合。
- 固定された数値採点器。
- 試行回数、実行予算、Holdout照会予算。
- 成果物の凍結と昇格条件。
- 評価結果の保存範囲と閲覧範囲。

EvaluatorのCodexサブエージェントは、正式な採点結果を解釈し、次の検証や原因を提案する。数値を書き換えたり、評価対象を都合よく変更したりする権限は持たせない。構成全体は[アーキテクチャ](architecture.md)、指標の定義は[データ・評価指標](data-and-metrics.md)を参照。

## 2. 4段階の評価データ

| 段階 | 用途 | 反復利用 | 管理条件 |
|---|---|---|---|
| Training | モデル・前処理の学習、内部early stopping | 可 | 各fold時点で利用可能な情報に限定 |
| Research Validation | 仮説、パラメータ、モデルの比較 | 可 | 試行と選定履歴を記録 |
| Sealed Holdout | 凍結した候補の限定的な確認 | 制限 | 未使用cohort、照会予算、独立評価器 |
| Live Evaluation | 提出後に生じる結果の観察 | 時間の経過とともに取得 | 暫定・確定、round、モデル版を保持 |

これは**本プロジェクトが設ける評価上の役割**であり、Numeraiがそのまま4種類の秘密ファイルを配布しているわけではない。公開validationの一部を研究エージェントから隠すことと、世界の誰もアクセスできない非公開データであることは異なる。

Research Validationの指標を見て特徴量、学習回数、モデル、seed、アンサンブルを選べば、その期間に適応している。これは研究として許容するが、独立テストと呼ばない。early stopping用の区間はTraining fold内部へ置くか、初期は学習回数を固定する。

## 3. 日付単位で分割する

Numeraiの同じ日付には多数の銘柄行がある。日付をまたぐ金融予測を検証するため、同じ`date`の全銘柄を同じfoldへ割り当てる。ランダムな行分割では、学習と検証へ同じ市場状態の情報が混ざる。[Numerai Data](https://docs.numer.ai/numerai-tournament/data)

scikit-learnの`TimeSeriesSplit(gap=...)`におけるgapはサンプル数である。複数銘柄を並べた表へ`gap=60`を直接適用しても、60営業日の隔離にはならない。日付グループで分割する層を作るか、情報区間に基づく専用splitterが必要である。[TimeSeriesSplit公式reference](https://scikit-learn.org/stable/modules/generated/sklearn.model_selection.TimeSeriesSplit.html)

fold manifestには、学習日、評価日、除外日、除外理由、適用した時間規則を保存する。日付文字列の辞書順や未確認のindex順に依存せず、データの型と意味を確認する。

## 4. Purged Walk-Forwardを時点整合性で定義する

### 4.1 管理する時点

| 項目 | 意味 |
|---|---|
| `feature_as_of` | 特徴量が表す情報時点 |
| `label_start` | targetが参照するリターン区間の始まり |
| `label_end` | その区間の終わり |
| `label_available_at` | labelが学習に利用可能になった時刻 |
| `training_cutoff` | foldで再現する学習時点 |
| `prediction_as_of` | 予測を生成したとみなす時点 |

これらはData Adapterが管理する意味上の契約である。すべてが公式Parquetの既存列であるとは限らない。

学習行は、少なくとも次を満たす必要がある。

`label_available_at <= training_cutoff`

そのうえで、学習labelの参照区間と検証対象の情報区間が重なる行をpurgeし、公開遅延や必要なbufferを適用する。対象のtarget、取引日の定義、データ公開時刻を確認して規則を版管理する。

### 4.2 60営業日だけを数えればよいとは限らない

公式資料はJupiterの60日targetを60D2Lとして説明し、リターンlagとデータ処理遅延を区別している。targetが60営業日を見ることと、60営業日経過時点でそのlabelが学習可能になることは同一ではない。[Scoring](https://docs.numer.ai/numerai-tournament/scoring)、[Definitions](https://docs.numer.ai/numerai-tournament/scoring/definitions)

公式[hello notebook](https://github.com/numerai/example-scripts/blob/master/numerai/hello_numerai.ipynb)には、最終学習日から`BDay(60)`までのvalidationを除く例がある。これは出発点として有用だが、厳密な公開時刻まで含む検証規則の証明ではない。また、[Models](https://docs.numer.ai/numerai-tournament/models)の8/16era purgeや156era区切りの説明は、旧v4/v5の参考情報として記載されている。

したがって、「60日だから12era」「昔の例が16eraだから常に16era」と固定しない。日時とlabel区間で条件を計算する。

### 4.3 前後どちらの情報を除くか

過去だけで学習するwalk-forwardでは、検証期間の後に学習データを置かない。この場合、前後双方に学習区間があるPurged K-foldと同じ形でembargoを機械的に追加する必要があるとは限らない。

重要なのは名称ではなく、どのfold境界で、どの情報の重なりと公開遅延を除くかである。参考となる[mlfinlabのcross-validation interface](https://github.com/hudson-and-thames/mlfinlab/blob/master/mlfinlab/cross_validation/cross_validation.py)にはlabel区間に基づくpurgeの説明があるが、公開部分にはstubが含まれるため、利用可能な完成実装としてそのまま採用する前提は置かない。

### 4.4 前処理にも同じ時間制約を適用する

- 補完、標準化、特徴量選択はTraining fold内でfitする。
- target encoding、モデルのstacking、ensemble weightも学習処理として扱う。
- 内部early stopping用データにも時間順序と必要なpurgeを適用する。
- 外部特徴量を追加する場合は、当時公開済みの値か、後日改訂された値かを区別する。
- 最新ファイルに値があることを、過去の学習時点で既知だった証拠にしない。

## 5. 未成熟targetの扱い

現行v6資料では、未成熟targetはnullとして説明される。対象を凍結する前に、選んだ target の成熟状況を確認する。凍結した対象に欠損があれば、採点を停止する。[Numerai Data](https://docs.numer.ai/numerai-tournament/data#targets)

ここには2種類の除外がある。

1. **現在も未成熟**：そのtargetを使う採点はまだできない。
2. **現在は成熟済みだが、fold当時は未成熟**：今日の採点には使えても、その過去foldの学習には使えない。

日付内のtargetが定数で相関を計算できないケース、予測が定数になったケース、特徴量の欠損は、それぞれ異なる理由として記録する。エラーを無条件にスコア0へ変換しない。

学習・採点ともに、除外された日付と件数をmanifestへ残す。候補ごとに異なる対象集合で得た平均値を、その差を示さず比較しない。

Holdout では、固定データ全体で最後にラベルが公開された時刻を UTC で記録し、根拠資料の SHA-256 を独立レビューの署名対象に含める。採点と再照合は登録時刻より前に保護データへ進まない。[公開時刻の検証](../.agent/phase-6-holdout.md#ラベルを使える時刻の固定)

## 6. 複数の市場レジームで評価する

初期は年・半期など、事前に固定した連続期間ごとの結果を保存する。その後、過去情報だけで定義できる高低ボラティリティやトレンド状態などを補助分析へ加える。

設計条件は以下とする。

- 成績を見てから有利な期間境界を選ばない。
- 最悪期間、期間ごとのbaselineとの差、評価日数を併記する。
- 外部市場系列を使う場合は、出典、時刻、計算窓を固定する。
- レジーム検出器自体を学習する場合も、評価対象の未来情報をfitへ使わない。
- 「すべての相場で勝つ」といった未検証の結論を置かない。

期間ごとの情報は採否判断を支えるが、後から最も良かった期間だけを主目的へ切り替えるためには使わない。

## 7. Sealed Holdoutの照会を管理する

### 7.1 初期案

初期PoCでは、1つの研究campaignで選んだ1候補を、未使用cohortへ1回照会する方式を候補とする。これは統計的に万能な回数ではなく、反復適応を抑える運用上の初期案である。

照会前に次を凍結する。

- 学習済みモデルとそのhash。
- 特徴量、前処理、推論時の乱数条件。
- neutralizationとensemble比率。
- 欠損時の処理と出力schema。
- 評価器、対象集合、合格条件。

同じ成果物の再照会には保存済みの結果を使う。モデルや前処理を変えた場合は別候補・別照会とする。インフラ障害で結果を受け取れなかった場合も、処理済みかを照合してから再実行する。

### 7.2 合否だけでも情報は増える

Holdoutを使い回して、失敗するたびに修正すると、その期間は研究用validationになる。合否だけを返す方式でも適応は起こる。これはadaptive data analysisにおけるHoldout再利用の問題と関係する。[Generalization in Adaptive Data Analysis and Holdout Reuse](https://arxiv.org/abs/1506.02629)

この研究ラボの初期案は、同論文の高度な再利用手法を実装したという主張ではない。以下の露出履歴を追跡し、限られた照会にとどめる。

| 記録対象 | 理由 |
|---|---|
| cohortと実際の日付範囲 | 名前を変えただけの再利用を防ぐ |
| model hashと親モデル | 過去のHoldout結果を受けた改良かを追う |
| 照会予約・開始・完了・返却情報 | 並列処理やtimeout時の重複照会を防ぐ |
| 返した合否・集計・詳細の種類 | 研究側へ何が露出したかを残す |
| 記憶や文書への転載先 | 後のagentが結果を再取得する経路を把握 |

合否の返却は評価環境で行う。評価者の承認、現在の露出履歴、保存予測からの再採点、固定条件による判定が一致する完了済みの照会を対象とする。評価台帳に照会ごとの返却許可を記録してから、`version`、`candidate_id`、`decision`（`pass` または `fail`）を含む JSON を作る。研究側へ渡すのはこのファイルだけとし、採点の詳細、失敗箇所、照会や公開の記録は評価側で管理する。[合否の返却手順](../.agent/holdout-research-feedback.md)

### 7.3 Holdoutの更新

新しいcohortには、予測後に成熟した未露出の将来期間などを使う。前のcohortとのlabel区間の重複も確認する。期間がずれたことだけで独立性が得られるとはみなさない。

過去のHoldoutを研究用に開放する場合は退役済みと記録し、以後の確証評価へ使わない。以前に見た全期間Diagnosticsへ含まれていた期間も、新規のsealed期間として再利用しない。

## 8. アクセス制御を実行環境へ置く

### 8.1 公開データの再取得を考慮する

Holdoutファイルを研究ディレクトリから外しても、同じtargetをWebやAPIから再取得できるなら封印にはならない。公開データから内部Holdoutを作る場合には、研究側に渡す情報とネットワーク経路を制限する必要がある。

本プロジェクトでは次を提案する。

- 研究セッション全体へ、許可されたTrainingとResearch Validationの情報だけを渡す。
- 文献取得は事前取得資料または管理されたretrieval brokerを利用する。
- 広いWeb調査は別の文献調査セッションで行い、許可した文献artifactを戻す。
- Holdout label、提出credential、全Diagnostics結果を研究環境へ置かない。
- Registryの全量保存領域と、agentが検索する研究用ビューを分ける。

Codexサブエージェントの会話を分けるだけでは、ファイルやcredentialの隔離にはならない。runtime上の権限継承と実際の制約は[Codex実行基盤](codex-runtime.md)で扱う。

### 8.2 ログ・記憶にも同じ境界を適用する

保護対象は元のtargetファイルだけではない。次もHoldout情報の流入経路になる。

- 評価ログとエラーメッセージ。
- 共有cache、結果ファイル、Notebookの出力。
- Reviewerへ渡す全診断資料。
- LLM Wiki、成功・失敗の教訓、検索index。
- Meta-Researchが読む研究成績。

ReviewerとMeta-Researchへは、その役割に必要な範囲のartifactを渡す。独立セッションを作るだけで、共通のmemoryやファイルから結果を再取得できなくなるわけではない。[実験台帳と記憶](registry-and-memory.md)、[メタリサーチ](meta-research.md)

### 8.3 推論と正解を持つ採点を分離する

Holdoutでは、登録済みデータのハッシュを照合し、日付・銘柄キーと特徴量の列だけを推論用に読み込む。キーを凍結した銘柄集合と照合してから隔離推論へ渡す。隔離推論の入力は指定列に限り、DataFrame の付随属性は書き出さない。信頼側の固定評価器は、候補と基準の予測を照合し、チェックポイントを保存してからラベル列を読み込む。生成されたPythonやpickleを、正解labelを持つ採点プロセスで実行しない構成にする。

採点前の検査は次を含む。

1. 日時・銘柄キーの完全一致。
2. 重複がなく、必要な全行を含むこと。
3. 予測が有限値で、必要な列・型を満たすこと。
4. 採点対象の日付とtargetが契約どおりであること。
5. scorer、split、modelのhashが申請時と一致すること。

## 9. 公式Diagnosticsの扱い

Model Uploadsはvalidation上の自動Diagnosticsを生成する。内部Holdoutを含む全期間の結果を研究側が読めば、集計値だけでもその期間へ適応できる。[Model Uploads](https://docs.numer.ai/numerai-tournament/submissions/model-uploads)

したがって、繰り返す研究ではResearch Validationだけをローカル採点する。公式Diagnosticsの実行と取得はGate側で管理し、内部Holdoutを含む結果をResearchへ無制限に返さない。

公式診断へ任意の日付を含めた場合に、サービスがどの期間を実際に採点するかは、実装時の応答schemaとcoverageで確認する。送った範囲だけが独立評価されると未検証のまま仮定しない。[Numerai連携](numerai-integration.md)

## 10. 実験回数と多重検定

### 10.1 数える範囲

実験開始前にtrial IDを発行し、成功した結果だけを台帳へ追加する方式を避ける。以下も探索の履歴として保存する。

- パラメータ、特徴量、target、seedの選択。
- モデル構造、loss、前処理の変更。
- ensemble比率やneutralizationの探索。
- 中断、失敗、途中棄却、再試行。
- 途中で見た評価結果を受けた方向転換。

インフラ再試行と新しいモデル候補は別の種類として識別するが、どちらも予算消費と処理履歴を残す。単なる成功モデル数では、探索の規模を表せない。

### 10.2 補正指標の位置付け

PBOとDeflated Sharpe Ratioは、多数の候補から選ぶことによる見かけの成績の上昇を扱う参考研究である。ただし、DSRをNumeraiの相関スコア列へそのまま適用し、実際の取引収益率の有意性が証明されたとは扱わない。[PBO論文](https://www.davidhbailey.com/dhbpapers/backtest-prob.pdf)、[DSR論文](https://davidhbailey.com/dhbpapers/deflated-sharpe.pdf)

初期実装で優先するのは、選択履歴の保存、主目的の事前固定、同じ評価集合での比較、独立な照会の制限である。複数候補を確証評価する場合は、候補群を先に凍結し、個々の検定が妥当な条件で多重検定補正を選ぶ。適応的探索へ補正係数を後付けするだけで、漏洩が解消したとはみなさない。

## 11. 時系列依存と不確実性

日付ごとの銘柄行は同じ市場の影響を受け、60営業日先のtargetは隣接日付間で期間が重なる。銘柄行数を独立標本数として標準誤差を計算しない。

候補とbaselineの**同日スコア差の系列**を保存し、時間依存を扱うblock bootstrapやHAC等を検討する。block長、lag、期間長、定常性の仮定によって解釈が変わるため、研究の初期段階で根拠なく固定しない。[archのtime-series bootstrap](https://bashtage.github.io/arch/bootstrap/timeseries-bootstraps.html)、[statsmodelsのHAC reference](https://www.statsmodels.org/stable/generated/statsmodels.stats.sandwich_covariance.cov_hac.html)

期間別の平均差、不確実性、悪化期間を併記する。細かな小数点の改善だけで昇格させず、実行費用・coverage・再現性と合わせて判断する。

## 12. 昇格条件と検証基盤の受入確認

昇格の数値閾値は、基準実験を測定してから定める。現段階では次の条件を固定プログラムで判定する方針を決める。

| 項目 | 昇格前に確認する内容 |
|---|---|
| 再現性 | 凍結artifactと環境で予測・採点が再現する |
| 時点整合性 | fold時点で利用不能なlabelや前処理が混ざらない |
| coverage | baselineと同じ対象を採点している |
| 研究選定 | campaignの探索予算と選定条件を満たす |
| Holdout | 未使用範囲への照会条件と返却範囲を満たす |
| 推論可能性 | 想定環境の時間・メモリ・出力契約を満たす |
| ライブ投入 | 目的のモデル枠・データ版・roundへ提出できる |

実装段階では、評価基盤の具体的な故障を検出するために、日付境界のlabel重複、未成熟label、ID欠落・重複、候補による評価コード変更、Holdout再照会、停止後に残る子プロセスなどを意図的に与える。これらの一部は合成データと分離環境でテスト済みだが、実データの時点整合性や実Holdoutの情報境界は未検証であり、「リークがない」と認証したものではない。詳細は `.agent/` の各計画を参照する。

特徴量専用の Docker 推論と、その出力を使う別の固定 scorer を合成データで試験し、`IsolatedHoldoutScoring` から照会台帳と採点証拠へ接続した。`HoldoutScoring` は同じプロセスで推論と採点を行う旧試作で、照合付き提出台帳ではその証拠を受け付けない。いずれも、研究者とホストの OS 権限分離や実 Holdout の未露出を証明していない。

候補 ID に結び付けた新規 Reviewer session は合成候補と実データの技術 baseline で試験済み。Reviewer は限られた候補メタ情報から、データの時点整合性や Holdout の独立性の根拠が不足すると判定した。提出ゲートが要求する本番用独立レビューは未完了。

信頼側の担当者が隔離設定に独立評価者の公開鍵を登録してから、照会を予約する。評価者は候補、照会、基準モデル、固定採点と隔離設定、証拠資料のハッシュに署名する。採点側は登録済みの鍵で署名を検証してから保護データを読み込み、同じ承認を使って採点を再開する。提出準備では採点receiptの承認情報を先に照合する。本番の証拠資料と評価者の独立性は運用で確認する。[独立レビューの検証手順](../.agent/holdout-independent-review.md)

ラベル期間の始点と終点が、対応する予測期間の境界より前にある cohort は登録を拒否する。照会と提出の前には、登録時の露出履歴に入っていた記録が現在の台帳と一致することを確認する。後発の露出記録も含め、日付またはラベル期間が重なる cohort は使用を止める。[Holdout の実装計画](../.agent/phase-6-holdout.md)

評価環境は、提出準備を再検証してから証明を発行する。提出担当者が受け取る証明は、提出先と候補、採点資料とパッケージのハッシュで構成する。ラベルと予測を用いた採点値の再計算は評価環境で行う。[署名付き引き渡し](../deployment/README.md#提出準備の引き渡し)

公開ラウンド1413で、固定候補の予測を受付中に保存した。将来の採点に使うには、対象ラベルが成熟した後に確定した入力版と同一の銘柄・日付を照合し、評価環境と比較条件を確立する必要がある。[実行記録](../.agent/prospective-live.md)

同じラウンドで、既露出の同じ学習分割から作った15葉の基準モデルと7葉の比較候補の予測を固定した。銘柄集合、モデルの来歴、採点コードと依存版をレシートに含めた。ラウンド確定後に対象日と全銘柄の検証ラベルが一致すれば、同日 CORR の差を記録できる。単日の比較は将来の観測として扱う。[比較予測の実行記録](../.agent/prospective-pair-1413.md)

## 関連文書

- [データ・評価指標](data-and-metrics.md)
- [研究ループ](research-loop.md)
- [実験台帳と記憶](registry-and-memory.md)
- [Codex実行基盤](codex-runtime.md)
- [Numerai連携](numerai-integration.md)
- [実装計画](implementation-plan.md)
