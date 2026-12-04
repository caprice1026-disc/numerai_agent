# 固定LightGBM baselineを再現する

この計画は `PLANS.md` に従って更新する。Phase 2の時点規則とデータ隔離の受入前に実データを研究に流さない。

## 目的

同じsnapshot、分割、特徴量、seedを使い、小さなCPU LightGBMの予測を再現する。候補モデルと同一の日付・銘柄を固定scorerに渡せるようにし、学習時間とメモリを測定する。

## 進捗

- [x] (2026-12-05) 固定設定とbaselineの学習・予測を実装した。
- [x] (2026-12-05) 合成データで2回の予測一致と資源計測を確認した。
- [ ] Phase 2のゲート成立後、固定した実データとfoldで再現性・許容差を実測する。

## 発見

ローカルにWindows版Python 3.10.9、LightGBM 4.7.0があり、依存は `requirements.lock` に固定した。公開データの一部は取得したが、過去時点のlabel利用可能時刻と隔離が未確定である。

## 判断の記録

2026-12-05。固定学習回数、単一スレッド、seedを使い、early stoppingを導入しない。試行ごとの測定結果に応じて後から許容差を定め、理論上の一致を仮定しない。

## 結果と振り返り

作業中。合成データの成功だけで実データ上の再現性を完了扱いしない。

## 背景と配置

`models/baseline.py` に固定モデル処理を置く。`contracts/dataset.py` はsnapshotのキー・列・hash、`evaluation/split.py` は明示時刻に基づくfold、`evaluation/scorer.py` は日付別Numerai Corrを検査する。これらは異なる責任を持つ。baselineは同じfoldに対して比較される固定参照モデルである。

## 作業手順

数値featureのリストと順序、target、seed、学習回数を受け取り、LightGBMの他の設定は固定する。学習対象と予測対象の列・行を検査し、日付と銘柄を残した予測表、学習条件、時間と最大メモリを返す。データ取得、Holdout参照や外部提出を行わない。固定scorerと組み合わせ、同じ対象キーで比較する。

## 実行手順

リポジトリ直下で `.venv/Scripts/python.exe -m unittest discover -s tests -v` を実行する。実データ検証の具体的な手順は、Phase 2でsnapshotとlabel時刻が固定された時に追記する。

## 検証と受入

同じ合成データとseedから2回実行して予測が同じであり、列順の不一致と非有限targetを拒否する。実データでwall-clockとpeak RAMを記録し、再実行の予測・score差を測って許容差を採用する。試行budgetを外側で強制できるまで本格研究は開始しない。

## 再実行と復旧

学習関数は入力を更新せず予測を返す。同一データを再度処理できるが、後のrunnerは実行IDを先に発行し、再開時の重複を制御する。

## 証拠

Windowsの合成データで同じ入力とseedによる2回の予測は完全一致した。固定50回の学習と単一スレッド、非定数の予測、経過時間、プロセス開始以来のpeak working setを確認した。このpeak値は学習処理だけに限定したメモリではない。最初のWindows試験ではprocess handleの型指定不足でメモリ取得に失敗したため、Win32 APIの引数・戻り型を明示して再試験した。

実データの形式確認として、hashを固定したtrain先頭row groupの数値feature 100個で50日・147292行を学習し、別の1日・3965行を予測した。2回の最大予測差は0、学習と予測にそれぞれ約2.74秒、2.55秒、process全体のpeakは634580992 bytesだった。`feature_country` は文字列のため対象から除外した。再実行は `python -m orchestrator.data_smoke`。これは読み込みと再現性の試験であり、当時のlabel公開時刻を検証したfoldや成績ではない。Phase 2の受入条件は引き続き未達。

## インターフェースと依存

`models.baseline.train_predict` は学習と予測のDataFrame、順序付き特徴量名、target名、seedを受け取り、予測表、保存可能なLightGBMモデル、時間・資源記録を返す。`lightgbm==4.7.0` とpandasを使用する。

固定baselineの既定値は15葉。合成の候補比較に限り、同じ学習処理へ明示的に7・15・31葉を渡せる。詳細は `builder-runner.md` を参照。

変更記録（2026-12-05）: 合成データ試験とWindowsメモリ計測の修正を記録した。

変更記録（2026-12-05）: 実データ断片の形式と再現性のsmoke結果を追加した。
