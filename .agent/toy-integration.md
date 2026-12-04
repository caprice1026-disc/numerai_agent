# 合成データで研究部品を縦に接続する

この計画は `PLANS.md` に従って更新する。実データを使う自動研究の開始条件は、この試験とは別に満たす。

## 目的

台帳・予算・時点分割・baseline・固定scorer・artifact保存を合成データの1試行で接続し、再実行が二重学習を起こさないことを確認する。実研究に先立ち、部品間のデータ形式と失敗記録を検証する。

## 進捗

- [x] (2026-12-05) 合成データの有限1試行とartifact・metricsの保存を実装した。
- [x] (2026-12-05) 成功時の再実行、途中失敗、完了後の回復、欠損artifactの検出を試験した。
- [ ] Codexの3役、独立review、隔離runnerと実予算を接続する。

## 発見

部分実装はそれぞれ試験済みだが、同じ試行IDに結び付く全工程としては未検証。Dockerのネットワークなし環境とCodexへの接続を両立するbrokerも未実装。

## 判断の記録

2026-12-05。ここでは作成した架空データだけを使う。1回分の予算を事前予約し、異常時は原因と状態を残す。中断したrunning試行は自動で再実行せず状態不明として扱う。

## 結果と振り返り

作業中。完了してもCodexを使った実研究やHoldout分離の証明にはならない。

## 背景と配置

`orchestrator/toy_campaign.py` は既存の `Budget`、`Registry`、`split_fold`、`train_predict`、`score`、`store_file` を使用する。各trialは開始前に登録し、予測と正式metricsを内容hash付きartifactに残す。

## 作業手順

明示的な合成label期間と利用可能時刻を使って過去と将来の日付を分ける。固定baselineを学習し、検査用の別予測と同じ対象で採点する。正規JSONとParquetを一時領域からartifact storeへ保存し、完了後に台帳状態を更新する。既に成功している試行はartifactの存在とhashを確認して結果を返す。開始前の予約が欠落した状態は自動で回復し、実行中のattemptは無断で再学習しない。

## 実行手順

リポジトリ直下で `.venv/Scripts/python.exe -m unittest discover -s tests -v` を実行する。合成campaignは `.venv/Scripts/python.exe -m orchestrator.toy_campaign runs/toy-campaign` で実行する。出力先はGit管理外にある。

## 検証と受入

最初の実行で試行、予算、分割、モデル、予測、正式metricsの証拠が残る。同じ出力先での再実行は同じ結果を返し、新しいattemptや学習を作らない。失敗と異常artifactは見過ごさない。

## 再実行と復旧

出力先は実行専用で他のファイルを削除しない。running中にcontrollerが停止した場合はunknownとして止め、後続の隔離runnerによる外部job照合を使うまで再起動しない。

## 証拠

合成データの80銘柄・1評価日でbaseline Corrは約0.9531、符号を反転した検査予測は約-0.9531だった。再実行は同じ保存済み結果を返した。実験上の金融成績ではない。5件の統合試験で失敗・完了後の回復・開始前の回復・artifact欠損を検証した。

接続時、splitterが指定target名を扱わず、UTCの日付をscorerが拒否する不整合を検出した。splitterにtarget名を渡せるようにし、scorerはUTCの日付を同じ暦日として受け入れるよう修正した。

## インターフェースと依存

`orchestrator.toy_campaign.run(directory)` は合成試行を実行する。既存のPythonモジュールと `requirements.lock` の依存を使う。

変更記録（2026-12-05）: 合成試行の実行・回復結果と、部品間のtarget・日付形式の修正を記録した。
