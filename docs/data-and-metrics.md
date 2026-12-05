# データ契約と評価指標

調査基準日：2026-12-05（JST）

状態：一次資料で確認した仕様と、この研究ラボ向けの設計案。実データの限定的な学習と既露出期間の技術採点は実施済みだが、正式な時点整合バックテストや未露出 Holdout ではない。

## 1. 最初の実験契約

初期目的は、複雑な報酬最適化を導入する前に、同じ入力・同じ評価器で候補とbaselineを比較できる研究ループを成立させることである。

| 項目 | 初期案 |
|---|---|
| トーナメント | Numerai Classic |
| データ | v6.0の固定snapshot |
| target | `target_jupiter_60`を明示 |
| 特徴量 | `features.json`のsmall setから数値列を選択 |
| 最初のモデル | CPUで学習する小さなLightGBM |
| 評価単位 | 同じ`date`に属する銘柄の横断面 |
| 主目的 | 日付別Numerai Corrの単純平均 |
| 主比較 | 同じfold・日時・銘柄集合で学習・採点する固定LightGBM |
| 補助記録 | 期間別成績、baselineとの差、計算時間、メモリ、欠損・coverage |

**LightGBMと日付別Numerai Corrから始める方針は採用済み。** 具体的なデータ版、target、期間、パラメータ、閾値は実装前に確定する。この主目的は現在の報酬関数やライブNMMCと同じではない。公式の[hello notebook](https://github.com/numerai/example-scripts/blob/master/numerai/hello_numerai.ipynb)もsmall set・小さなLightGBMを使うが、チュートリアルの設定を研究上の最適設定とみなすものではない。

データ取得、fold作成、採点器の版を先に固定し、その後に正則化・木の深さ・特徴量選択などを狭い範囲で探索する。targetや評価指標を結果に合わせて変更した場合は、同じ研究条件の継続として扱わない。

## 2. v6データの確認結果

Classic v6.0「Unity」は2026-10-16公開として案内されている。データページには1,040特徴量、実銘柄識別子、Jupiter target、Signals v3.1と共有するneutralizerが記載されている。実装時には文書の記載だけでなく、取得したファイルのschemaを確認する。[公式データページ](https://numer.ai/data)

### 識別子と時点

| 要素 | v6で使うもの | 設計上の扱い |
|---|---|---|
| 時点のグループ | `date` | fold、採点、時系列集計の基準 |
| 銘柄識別子 | `numerai_ticker` | 同じ日付内で一意性を検査 |
| ローカルでの標準キー | `(date, numerai_ticker)` | 本プロジェクトが採用する複合キー |
| 公式ファイルのindex | 取得ファイルによる | 列・indexの意味を検証し、黙って位置結合しない |
| live提出の識別子 | 現行の提出schemaに合わせる | Data Adapterで変換し、対象集合の一致を確認 |

旧Classicの`era`列や匿名IDを前提にしない。公式Docsはv6のグループ列を`date`、銘柄列を`numerai_ticker`としている。[Classic Data](https://docs.numer.ai/numerai-tournament/data)

### 公開ファイル

以下は調査時点の[データページ](https://numer.ai/data)に掲載されていた名称。すべて`v6.0/`配下を想定するが、取得前にはAPIで存在を確認する。

| 用途 | ファイル |
|---|---|
| 特徴量・targetのメタデータ | `features.json` |
| 学習 | `train.parquet` |
| 学習用参照予測 | `train_benchmark_models.parquet` |
| 学習用中立化行列 | `train_neutralizer.parquet` |
| 検証 | `validation.parquet` |
| 検証用参照予測 | `validation_benchmark_models.parquet` |
| 検証用中立化行列 | `validation_neutralizer.parquet` |
| 検証予測例 | `validation_example_preds.csv` / `.parquet` |
| ライブ | `live.parquet` |
| ライブ用参照予測 | `live_benchmark_models.parquet` |
| ライブ用中立化行列 | `live_neutralizer.parquet` |
| ライブ予測例 | `live_example_preds.csv` / `.parquet` |

公開説明ではTrainingは2018-12-28まで、Validationは2019-01-04からである。このファイル境界はtarget期間の重複を自動で取り除くものではない。学習と検証の時点整合性は[検証設計](evaluation-and-holdout.md)で別に管理する。

## 3. 特徴量の型と前処理

現行Docsによると、v6の数値列には次の違いがある。

- 新規の1,017列は0〜4のbinを使い、特徴量・日付単位の欠損は中央binの2で表される。
- 復元された22列のSignals由来数値特徴量は元の値を保ち、欠損を含み得る。
- `feature_country`は文字列である。

出典：[Classic Data](https://docs.numer.ai/numerai-tournament/data)

このため、Data Adapterは次を満たす設計とする。

1. 実際のfeature listと列順をartifactに保存する。
2. 文字列country列を、初期の数値モデルへ混ぜない。
3. 全列のint8化や一律`fillna(2)`を行わない。
4. 欠損の扱いをモデル契約として明示する。LightGBMの処理に任せる場合も、その選択を記録する。
5. 補完・標準化・特徴量選択を学習する処理は、原則Training fold内でfitする。
6. 評価時だけ異なる特徴量や列順へ差し替わった場合は失敗として扱う。

全日付を一度にRAMへ読み込むことを前提にしない。列選択、Parquetのfilter、日付単位の読込・推論を使い、実験用のsamplingを行う場合はsample manifestを固定する。

## 4. targetの意味、成熟、利用可能時刻

現在の`target`は`target_jupiter_60`のaliasである。明示的な列名を保存するのは、将来aliasの指す対象が変わっても同じ実験を再現するためである。学習targetの選択は、ライブroundが採用する採点targetや報酬設定を変更しない。[Classic Data](https://docs.numer.ai/numerai-tournament/data)

Numerai の v6 資料では、リターンが確定する前に配布された検証行の target は null になる。採点対象を固定する前に、選択した target の公開状況を確認する。固定済みの Holdout で対象銘柄のラベルが欠ける場合は採点を拒否する。`0.5` は正当な target 値として扱う。[Classic Data](https://docs.numer.ai/numerai-tournament/data#targets)

学習用の利用可否と、採点用の利用可否は区別する。

| 判定 | 必要な条件 |
|---|---|
| 今日、ある過去日付を採点できるか | 選択したtargetが確定し、値と有効な採点対象がある |
| 過去の時点にそのlabelで学習できたか | そのfoldの学習時刻までにlabelが利用可能になっていた |

後者を判断するための`label_available_at`などは、公式Parquetに必ず存在する列と主張しない。必要な意味をData Adapterが管理する。60D2Lのリターンlagとデータ遅延の区別は[公式定義](https://docs.numer.ai/numerai-tournament/scoring/definitions)を基に、実装前に日付規則を確認する。

Holdout の採点設定には、対象全体のラベルが利用可能になった時刻と、その根拠資料のハッシュを `label_release` として登録する。採点と再照合は、その時刻に達してから固定の保護データを読む。[Holdout の実装計画](../.agent/phase-6-holdout.md#ラベルを使える時刻の固定)

日付内のtargetが一定で相関を定義できない場合は、採点不能として記録する。候補の成績を上げるための任意除外にせず、対象日付の確定時に適用するルールを決める。現在のv6が全0.5の未成熟placeholderを使うという仕様は、この調査では確認していない。

## 5. 再現用データmanifest

以下は本プロジェクトが管理する項目の提案であり、Numerai APIの返却schemaそのものではない。

| 項目 | 保存目的 |
|---|---|
| tournament / dataset_version | Classicと他大会、版の混同を防ぐ |
| round_idまたは取得対象round | どの公開時点を要求したかを残す |
| fetched_at / source_paths | 取得時刻と取得元 |
| ファイルhash / schema hash | 同名ファイルの更新を検知 |
| target column / horizon rule version | 学習問題と利用可能時刻の定義 |
| feature list / dtype / column order | モデル入出力の再現 |
| date・tickerの対象集合hash | 採点coverageの固定 |
| data_typeの扱い | 検証用以外の行が混入しないようにする |
| split manifest / sampling manifest | foldと軽量化条件の再現 |
| scorer package / revision | 採点ロジックの固定 |

`list_datasets(round_num=...)`や`download_dataset`は[公式NumerAPIソース](https://numerapi.readthedocs.io/en/latest/_modules/numerapi/base_api.html)で確認できる。ただし、特定の過去roundのすべてのファイルが永続的に再取得できることまでは保証しない。取得済みの実験snapshotは保存方針に従って維持する。

## 6. 初期目的関数：日付別Numerai Corr

Numerai Corrは、予測を同順位保持のrankに変換してGaussian化し、予測と中心化したtargetに符号付き1.5乗を適用した後の相関である。単純なPearson相関やSpearman相関で代用しない。[公式CORR定義](https://docs.numer.ai/numerai-tournament/scoring/correlation-corr)

実装では版を固定した`numerai_tools.scoring.numerai_corr`を用いる。各`date`の予測DataFrameとtarget Seriesを、キーの完全一致を検査してから渡す。[公式採点コード](https://github.com/numerai/numerai-tools/blob/master/numerai_tools/scoring.py)

候補モデル$m$の主目的を次のように定義する案である。

$$
J(m)=\frac{1}{|D|}\sum_{d\in D}\operatorname{NumeraiCorr}(\hat y_{m,d},y_d)
$$

ここで$D$は実験前に固定したResearch Validationの評価可能な日付集合とする。同じ日付を重複するfoldで複数回採点した場合の扱いも、先に決める。

baselineとの差は、まず日付ごとの差として保存する。

$$
\Delta_d=\operatorname{NumeraiCorr}(\hat y_{candidate,d},y_d)
-\operatorname{NumeraiCorr}(\hat y_{baseline,d},y_d)
$$

候補ごとに予測が欠けた日付や銘柄を黙って取り除かない。採点関数内部のindex filteringを、対象集合を決める機能として使わない。ローカルCORR計算に渡す予測は、契約上の有限値であれば提出用rankとは別形式でもよいが、外部提出時には所定の範囲・列・識別子へ変換する。

### 最低限残す評価結果

- 日付別スコアとbaselineとの差。
- 固定した年・半期などの期間別集計。
- 平均、分散、最悪期間、予測の欠損・定数化。
- 対象日付数、日付ごとの銘柄数、coverage差。
- 学習・推論時間、最大メモリ、失敗理由。
- dataset、split、model、scorerの各版。

平均/標準偏差をscore Sharpeと呼ぶ場合も、投資損益のSharpeとは区別する。60営業日先の重複するtargetによる時系列依存を無視して、単純に年率換算や有意性の主張をしない。

## 7. 指標を増やす順序

| 段階 | 指標 | 追加するデータ・複雑さ |
|---|---|---|
| 1 | CORRと固定baselineとの差 | 予測とtarget |
| 2 | NCORR | 対応する日付・銘柄のneutralizer |
| 3 | 固定参照へのneutral contribution | 参照モデル予測とneutralizer |
| 4 | ライブNCORR・NMMC等 | round設定、提出ID、確定状態 |
| 将来 | Churn・モデル間相関・推論費用を含む選択 | 時間をまたいだ提出履歴と複数目的の選定規則 |

### NCORR

公式`neutral_correlation`は、rankとGaussian化の後にneutralizerで中立化し、targetとの相関を計算する。**通常のNumerai Corrの1.5乗は適用しない**。`feature_neutral_corr`とも異なるため、名前が似た関数の置換や手作りの前処理で一致したとみなさない。[公式採点コード](https://github.com/numerai/numerai-tools/blob/master/numerai_tools/scoring.py)

neutralizerは別ファイルとして取得し、日付・銘柄に対応付ける。公式hello notebookはメモリ負荷を抑えるため日付単位で読む。研究ラボも同じ方針を参考にし、列名、行数、重複、欠損、対象集合を検査する。[hello notebook](https://github.com/numerai/example-scripts/blob/master/numerai/hello_numerai.ipynb)

### Neutral contribution

公式`neutral_contribution`は予測と参照モデルを同じneutralizerに対して処理する。公式0.7.2の修正では、rank・Gaussian化後の参照モデルにも中立化を適用するようになった。同じ予測と参照モデルのcontributionは、丸め誤差を除いて0となる。[公式CHANGELOG](https://github.com/numerai/numerai-tools/blob/master/CHANGELOG.md)

これを固定参照モデルに適用した値は、独自の補助評価として名前と参照モデルを記録する。ライブNMMCそのものと同じラベルにしない。

## 8. baselineと公開benchmark

初期の主比較は、同じfoldで学習する自前LightGBMを使う。モデル設定・seed・特徴量・学習期間・前処理をbaseline artifactとして固定する。baselineまで毎回更新すると、研究中の改善量を比較できなくなる。

公式v6 notebookでは`lgbm_jupiter_60`を固定参照として用い、`numerai_ticker`と`date`で結合している。ノートブックは、この固定参照によるcontribution評価がライブNMMC/NBMCを再現するものではないと説明している。[hello notebook](https://github.com/numerai/example-scripts/blob/master/numerai/hello_numerai.ipynb)

現行v6の全公開benchmarkについて、各日付の厳密な学習履歴・OOF保証は今回確認しきれていない。Models文書にある過去のv4/v5向けwalk-forwardレシピを、v6の全ファイルへの保証として用いない。[Models](https://docs.numer.ai/numerai-tournament/models)

公開benchmarkを補助に使う場合は、次を記録する。

- 参照列名とファイルhash。
- 結合の一意性と対応しなかった行。
- benchmarkがある日付とない日付。
- 主比較とは異なるcoverageで集計しているか。
- 参照の学習情報について確認済みの範囲。

## 9. 報酬とround設定

調査したv6資料では、NCORR/NMMCへの移行と、round 1393に関連する`8 × NCORR + 32 × NMMC`の説明がある。一部の文言には移行予定の表現が残るため、その数式を全roundへ適用する実装にはしない。今回の調査は、認証付きライブAPIの実応答との照合を含まない。[Scoring](https://docs.numer.ai/numerai-tournament/scoring)

運用時には、各roundのscore configurationに基づき、指標名・version・target・採点期間・lag・報酬対象か・重みなどを保存する。raw neutral scoreとcanonical companionを同一系列として混ぜず、未確定・欠落を0で埋めない。[NumerAPIのround取得実装](https://numerapi.readthedocs.io/en/latest/_modules/numerapi/base_api.html)

最初の目的関数をCORRにすることは、研究基盤を単純にするための段階的選択である。将来NCORR等を主目的へ移す場合は、変更理由・評価期間・過去の探索との関係を新しいcampaign契約として残す。

## 10. 実装前の確認事項

1. 実際のv6ファイルで、明示的targetとsmall feature setが存在すること。
2. 日付型、銘柄キー、index、`data_type`の対応。
3. labelの成熟と利用可能時刻の規則。
4. 採用するLightGBM・numerai-tools・NumerAPIの版。
5. 同じ少量の固定入力に対する公式関数と評価器の整合。
6. 実行環境に収まる学習・採点方法。

確認が済むまで、数値の合格閾値や「このCORRなら稼げる」という判断は置かない。再現可能な測定を先に作る。

## 関連文書

- [Numeraiの概要](numerai-overview.md)
- [検証とHoldout](evaluation-and-holdout.md)
- [Numerai連携](numerai-integration.md)
- [実験台帳と記憶](registry-and-memory.md)
- [未決事項](open-questions.md)
