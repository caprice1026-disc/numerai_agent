# 既露出の実データで固定 baseline と scorer を試す

この計画は PLANS.md に従って更新する。

## 目的

段階3に向け、既に研究に使った固定 train 部分だけで、訓練期間と後続検証期間を分けた LightGBM と公式 Numerai Corr の実データ接続を試す。同じ固定 baseline を２回学習し、予測と日別 score の再現性を測る。取得版の過去時点での提供を確認できないため、正式な時点整合バックテスト、未露出 Holdout、性能や昇格の証明ではない。

## Progress

- [x] (2026-12-05) 保存された 2003〜2004 年 snapshot、既存 baseline・scorer・Docker runner を確認した。
- [x] (2026-12-05) データと期間、resource 上限を固定し、ラベルを検証推論入力から取り除いた実行を実装した。
- [x] (2026-12-05) ２回の学習と予測・scorer、成果物の整合と再現性を実データで確認した。

## Surprises & Discoveries

Numerai の[公式データ説明](https://docs.numer.ai/numerai-tournament/data)は特徴量を対象時点の属性として説明する一方、現在取得したファイルが過去の各日時に公開されていたことや改訂がなかったことは証明しない。この snapshot は以前に研究で使用済みであり、未露出の Holdout には使えない。

## Decision Log

- 判断: 2003-01〜06 を学習、2004-01〜03 を検証にし、その間を使わない。理由: 60営業日 target の重複を避ける意図で長い間隔を取るが、個別市場の営業日や label 利用時刻の証明にはしない。日付: 2026-12-05。
- 判断: 同じ seed と設定で baseline を２回訓練し、差を測定する。理由: 再現性を仮定せず実測するため。日付: 2026-12-05。
- 判断: 検証ラベルは host の固定 scorer にのみ渡し、Docker 推論側には渡さない。理由: 不要なラベル参照を避けるため。研究者から host を保護する OS 境界ではない。日付: 2026-12-05。

## Outcomes & Retrospective

訓練 67,168 行、検証 45,725 行、12 日の試験で、同じ条件の２モデルは hash が一致し、予測の最大絶対差は 0 だった。日別 CORR の平均は約 0.000865 だったが、既露出の１期間だけであり性能・将来成績・正式バックテストを示さない。２回の学習・予測時間は約 1.375 秒と 1.166 秒、各時点のプロセス通算 peak RSS は約 428 MB と 437 MB。実行全体の wall-clock は確定せず予算の予約を維持した。検証入力に label がないことと、５成果物の hash、完了済み attempt を再照合した。

## Context and Orientation

`contracts/dataset.py` が snapshot の hash と型、キー、列順を検証する。`models/baseline.py` は seed、50 rounds、1 thread の LightGBM を用い、`evaluation/scorer.py` が date・ticker の完全一致を要求して公式 CORR を計算する。`orchestrator/container_runner.py` は固定 image、ネットワークなし、1 CPU、メモリと wall-clock 上限で job を起動する。`orchestrator/budget.py` と Registry が予約と attempt を記録する。

## Plan of Work

既存の train 部分と features.json を hash 検証し、small の数値100特徴量を元の列順で使う。訓練・検証を固定した日付で選択してキーと期間を記録する。信頼できる固定コードを Docker 入力に配置し、訓練ラベルと検証 feature のみ渡す。同一条件の２モデルと予測、時間・メモリを記録する。host では検証 target と各予測をキー照合して score を計算し、成果物の hash と環境・制約を Registry に保存する。

## Concrete Steps

`python -m orchestrator.real_research_probe runs/<new-directory> <trusted-image-id>` で一度だけ実行する。既存出力は拒否し、状態不明や失敗で自動再実行しない。fixed snapshot とローカル Docker image が必要。

## Validation and Acceptance

検証入力には target や label を含めず、予測と target のキーを完全一致させる。２回の各モデル・予測の hash、最大予測差、日付別 CORR、使用時間、ピークメモリ、snapshot とコードの hash を残す。未来性能、独立 Holdout、時点整合性、モデル改善を主張しない。

## Idempotence and Recovery

新規出力ディレクトリのみ許可し、上書きしない。job 起動前に資源を予約する。失敗や実行状態不明は既存 attempt を調べ、別名で自動起動しない。

## Artifacts and Notes

結果、モデル、予測、registry は Git 対象外の `runs/real-research-baseline-20261205/` に保存した。同じディレクトリでの再実行は起動前に拒否された。ネットワークなし、1 CPU、4 GB、120 秒の Docker job で実行した。画像は `sha256:2800bce042b00ae15272b321529d45b3c3ab12ebd16bdcca8c90da58fac6a057`。期間・欠損の境界を含む個別テスト１件と、実データ・Docker・公開 API を含む統合テスト109件が成功した。SDK 終了時に stream の ResourceWarning が２件出た。

## Interfaces and Dependencies

Python、pandas、LightGBM、numerai-tools、既存の Registry、Docker runner、scorer と予算台帳を使う。実候補や既存 snapshot の内容を変更しない。
