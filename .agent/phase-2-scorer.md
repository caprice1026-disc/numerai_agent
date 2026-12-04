# 同じ日付と銘柄でNumerai Corrを比較する

この計画は `PLANS.md` に従って更新する。Phase 1の残課題は別計画で継続し、実データの研究利用は保護境界を確認するまで始めない。

## 目的

固定された日付・銘柄の正解と候補・baseline予測を比較し、欠損や異なる銘柄を黙って取り除かずに日付別Numerai Corrを算出する。syntheticな入力で検証でき、将来の実データ評価の根拠となる。

## 進捗

- [x] (2026-12-05) 採点と時間分割の設計文書、採用した公式関数の署名と実装を確認した。
- [x] (2026-12-05) 固定scorerと異常入力の試験を実装した。
- [ ] 明示時刻に基づくfoldの分割、対象キーhash、日付単位の除外理由、snapshotと明示的な欠損policyの検証を実装した。残りは採用するpolicyと実データの版・時点規則を含む完全なmanifest。
- [ ] 実データschemaとlabel時刻を確認し、研究側から保護期間へ到達できない実行境界を実証する。

## 発見

採用した `numerai-tools==0.4.3` の `numerai_corr` は内部でindexを照合し欠損行を許容する設定を持つ。事前の完全一致検証が必要。

## 判断の記録

2026-12-05。まず合成データで採点器を実装し、実データのtarget公開時刻を推測しない。予測とtargetの完全一致を先に検査し、同日で公式関数を呼ぶ。未来の評価期間を何らかの権限境界なしに取得して研究へ供給しない。

## 結果と振り返り

作業中。採点器単体の成功はPhase 2の完了やHoldout保護を意味しない。

## 背景と配置

`evaluation/scorer.py` は正解と2種類の予測を受け取る固定コードとする。キー `(date, numerai_ticker)` は評価日と銘柄を一意に特定する。公式関数は同一日に属する銘柄の予測とtargetの相関を算出する。候補とbaselineの日付別差を比較し、正式値をPythonから返す。

## 作業手順

欠損・不正な日付、重複キー、予測の欠落と余分な行、NaN・無限値、定数予測や定数targetを拒否する。入力を明示的キーで整列し、対象集合hashとscorer版を返す。日付別スコアと差、期間別平均を保存可能なJSON値にする。異なる並び順は同じキーに基づいて扱う。単体試験で公式関数の同一入力と一致することと異常を検証する。

## 実行手順

リポジトリ直下の仮想環境で `.venv/Scripts/python.exe -m unittest discover -s tests -v` を実行し、公式関数との一致と拒否条件が成功することを確認する。

## 検証と受入

同日全銘柄の予測と正解のキーが一致している場合だけ計算し、候補とbaselineを同一集合で比較する。データ取得・labelの利用可能時刻・権限境界・結果の保存といったPhase 2の他の条件は別途実装して試験する。

## 再実行と復旧

scorerは外部状態を変更せず同じ入力を何度でも評価できる。異常時は理由を返し不正な平均を作らない。

## 証拠

2026-12-05の公式関数の署名は `numerai_corr(predictions, targets, max_filtered_index_ratio=0.2, top_bottom=None)`。合成データについて、並べ替えた候補をキーで整列し公式関数と一致した。欠損行、余分な行、重複、NaN、無限値、無効な日付、定数予測を拒否する試験が通過した。

分割器は合成データでラベルの未公開と期間重複を除外し、同日の別銘柄を同じ評価区間に置いた。日時の正規化後の重複も拒否した。評価targetの欠損は自動除外せずscorerで拒否する。公式の実データから利用可能時刻を導く規則と保護境界は未検証。

分割結果には学習・検証の日付一覧と各キー集合のSHA-256を追加し、入力行の並びを変えても学習キーのhashが一致することを試験した。サンドボックス内のWSL一覧は失敗したが、権限を与えた環境ではDocker用WSLを確認できた。Docker Desktopを起動し、Docker 29.8.2で合成ファイルを使った非root・読み取り専用mount・network noneの試験が成功した。コンテナ内で研究用ファイルは見え、保護ファイルは見えず、外部IPへの接続は失敗した。この試験は学習jobの基本的な隔離の証拠であり、Codexセッション、broker、共有cacheやDiagnosticsを含む全体境界は未確認。

NumerAPIの一覧に `v6.0/features.json`、`v6.0/train.parquet`、`v6.0/validation.parquet` が存在した。取得した特徴量定義のSHA-256は `ee6c00bc9d5cb78aaab986630138512945301a3c588865ad61da5d0dea5ff634`、smallは101列で `feature_country` を含み、allは1040列、`target_jupiter_60` の記述があった。trainのParquet metadataは4,329,443行、22 row groupで、`date` と `numerai_ticker` と `feature_country` はstring、`target_jupiter_60` はfloat、`feature_intelligence_1` はint8だった。target公開時刻はまだ確認していない。

同じtrain metadataを再照合したところ、smallの101列はint8が100列、stringの `feature_country` が1列だった。最初のrow groupの日付範囲は2003-01-03〜2004-03-19、最後は2018-10-19〜2018-12-28。これはファイル全体のhashやlabel利用可能時刻を確認したものではない。

trainの最初のrow groupからキー、Jupiter 60、数値smallの100列を取り出し、`data/metadata/train-row-group-0.parquet` にローカル保存した。200,395行、103列、SHA-256は `c04e759ef10d37e888fcbcc10ca4ab01b2900062eec5f0c1325c22c651b6fef6`。これは部分snapshotのhashであり、元ファイル全体のhashではない。labelの公開時刻が未確定のため研究評価には使っていない。

`contracts.dataset.load_snapshot` でこの部分snapshotのhash、列順、型、キーを検証し、200,395行とtargetの欠損0件を確認した。この部分snapshotのsmall数値列は欠損を許可しないpolicyで通過した。実キャンペーンで使うpolicyと対象全体は未固定。

2026-12-05の公式APIでは、`dataset` にround 1380、1400、1413を指定しても、v6 trainとvalidationはそれぞれ同じobject path・ETagで更新時刻は2026-12-04だった。旧round指定だけでは当時のsnapshotと判断できない。対照的にliveはroundごとに異なるpathとETagで、更新時刻はそれぞれ2026-10-20 12:29 UTC、2026-11-17 13:06 UTC、2026-12-04 12:50 UTCだった。APIが現在返す値の観察であり、過去のlabel公開時刻の証明にはならない。`round_num` の引数は[NumerAPI公式実装](https://github.com/numerai/numerapi/blob/master/numerapi/base_api.py)を参照。

round 1413 liveを保存し、全ファイルSHA-256 `0fdbd5528a023c9f6fe296a83ac98a5e18e0510004c49184bf20c8a7eb69596f`、7026行、target各列が全行nullであることをmetadataで確認した。実データ予測の技術試験は `real-live-baseline.md` に記録した。

## インターフェースと依存

`evaluation.scorer.score(targets, candidate, baseline, spec_version)` はpandas DataFrameを受け取りJSON互換の辞書を返す。各表は `date`、`numerai_ticker` とそれぞれ `target`、`prediction` を持つ。`numerai-tools==0.4.3` と固定されたnumpy、pandas、scipyを `requirements.lock` から導入する。

変更記録（2026-12-05）: 合成データの検証結果を記録し、scorer部分の進捗を更新した。

変更記録（2026-12-05）: 時点指定の分割器とその制限を追記した。

変更記録（2026-12-05）: 実際のデータ一覧と取得した特徴量定義のhashを記録した。

変更記録（2026-12-05）: 学習用部分snapshotの取得と基本契約の検証を記録した。

変更記録（2026-12-05）: Docker Desktopを起動し、合成データによるコンテナ隔離試験の範囲を記録した。
