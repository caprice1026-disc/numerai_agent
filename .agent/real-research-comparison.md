# 既露出の実データで固定 baseline と候補を比較する

この計画は PLANS.md に従って更新する。

## 目的

段階3〜5の実データ接続を進める。以前に固定した baseline のモデル・予測・入力と完了済み Docker job を照合し、同じ snapshot、学習・検証行、特徴量、seed、評価器で `num_leaves=7` の候補を `num_leaves=15` の baseline と比較する。現在取得した既露出期間を使う予備研究であり、過去時点の公開証拠、未露出 Holdout、昇格または将来成績の証明ではない。

## Progress

- [x] (2026-12-05) 固定 baseline の実行、保存物と候補の許容範囲を確認した。
- [x] (2026-12-05) baseline の実体・job・入力を検証し、同条件の候補を予算付き Docker job で実行した。
- [x] (2026-12-05) 実データの同じ銘柄・日付の差を固定 scorer で計算し、成果物と制約を記録した。

## Surprises & Discoveries

前の baseline は同じ seed の２回でモデルと予測が一致した。旧 train 部分の公開時点や過去の改訂は未確認であり、train と validation を時系列で分けても正式な point-in-time 検証にはならない。

## Decision Log

- 判断: 既存 baseline を再学習せず、完了 job と登録 artifact、入力 snapshot と設定を照合して使う。理由: 比較の baseline を動かさず同じ対象に結び付けるため。日付: 2026-12-05。
- 判断: 唯一の変更を LightGBM の `num_leaves` 15 から 7 に固定する。理由: モデルの複雑さを下げる明確な仮説を、同じ実験条件で試すため。日付: 2026-12-05。
- 判断: 評価対象は既露出期間として明示し、実行結果から自動昇格や提出を行わない。理由: 未露出の評価と公開時点の裏付けが欠けるため。日付: 2026-12-05。

## Outcomes & Retrospective

67,168 訓練行、45,725 検証行、12 日の同一対象で、baseline の日別 CORR の平均は約 0.000865、候補は約 -0.002662、候補から baseline を引いた平均差は約 -0.003527 だった。候補が上回った日は３日、baseline が上回った日は９日。既露出の短い１期間での予備結果であり、統計的な優劣や将来成績を示さない。候補の学習・推論時間は約 1.224 秒、process peak RSS は約 428 MB。結果による自動昇格や提出は行っていない。

## Context and Orientation

`runs/real-research-baseline-20261205/` の Registry と保存済み入力・モデル・予測は先の技術試験に由来する。`contracts.dataset.load_snapshot`、`orchestrator.real_research_probe.split_exposed`、`models.baseline.train_predict`、`evaluation.scorer.score` と Docker runner を使う。候補に validation label を渡さない。Registry の可視性は OS 分離ではない。

## Plan of Work

旧 Registry を読み取り専用で開き、完了済み attempt の fingerprint と登録 artifact を再検証する。snapshot から訓練・検証を再構築して旧 Docker 入力と一致すること、固定 worker と baseline コード・設定、image が一致することを検査する。旧 baseline 予測と対象を変更しないまま、同じ入力で固定の候補 worker を１回起動する。日付ごとの paired CORR、平均差、使用量と artifact を新しい Registry に登録し、途中で不明な場合は自動再送しない。

## Concrete Steps

`python -m orchestrator.real_research_comparison <baseline-directory> <new-directory> <image-id>` を実行する。事前にローカル固定 snapshot と信頼済み Docker image を用意する。固定 baseline・候補のファイルと入力を改変した試験ケースで拒否を確認する。

## Validation and Acceptance

baseline の source trial、job、source files、予測・モデルの hash と、訓練・検証入力が元 snapshot と一致する。候補が validation target を受け取らず、両方の予測と target のキーが完全一致する。同じ scorer を使用し、各日付と平均差を保存する。成績にかかわらず実データ評価の制約を明示する。

## Idempotence and Recovery

baseline Registry は読み取り専用、保存済み job は再起動しない。新規 output directory のみ許可し、資源予約済み attempt を記録する。結果不明や失敗は手動照合とし、自動で新たな job を作らない。

## Artifacts and Notes

`runs/real-research-comparison-20261205/` の Registry、報告、２モデルと２予測に保存した。５成果物の hash と候補 job の完了を再照合した。別途ホストの LightGBM 4.7.0 で保存済み２モデルから同じ検証 feature の予測を再計算し、各保存予測の最大絶対差が 0 であることを確認した。コンテナは Python 3.13、LightGBM 4.5.0、ネットワークなし、1 CPU、4 GB、120 秒。実行全体の wall-clock は不明として予約を維持した。旧 baseline job の結果は再照合のみで再起動していない。入力設定と既存予測の改変を拒否する試験を含め、実データ・Docker・公開 API の統合テスト111件が成功した。SDK 終了時に stream の ResourceWarning が２件出た。

この最初の比較の試行定義は candidate worker、固定 scorer と baseline の証拠を hash で保存するが、比較 controller 自身の source hash を開始時には記録していない。Git のコミットと source を後から参照できても、開始時の hash を記録した証拠とは同一視しない。以後の新規試行では controller と関連コード、候補に渡す入力の hash も定義に記録するよう修正した。

## Interfaces and Dependencies

既存の baseline、scorer、Registry、budget、Docker runner、pandas、NumPy を使う。出力は Git 対象外の runs/ に保存する。
