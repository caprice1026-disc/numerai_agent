# 実研究の固定証拠をメタ研究へ渡す

この計画は PLANS.md に従って更新する。

## 目的

段階8に向け、既露出の実データ研究結果を、元の入力・完了 job・成果物と固定 scorer の再計算で照合し、研究方法の開発に使える限定 snapshot として出力する。これは未使用 suite、同予算比較、独立 Holdout や自動採用の代わりにはならない。

## Progress

- [x] (2026-12-05) 既存 shadow 比較と直近の実研究 trial の証拠および不足を確認した。
- [x] (2026-12-05) baseline と候補の実体・入力・完了 job、score と資源記録を読み取り専用で検証し、限定要約を固定した。
- [x] (2026-12-05) 実記録の再照合と、再計算結果の不一致に対する拒否を試した。

## Surprises & Discoveries

直近 trial は候補 worker と scorer の hash を記録したが、比較 controller の開始時 hash は持たない。wall-clock は確定していない。研究対象は既露出である。これらを後から完全な証拠として扱えない。

## Decision Log

- 判断: モデル・予測の hash と job の input fingerprint に加え、保存予測から固定 scorer を再計算する。理由: 自己申告の成績だけをメタ研究の証拠にしないため。日付: 2026-12-05。
- 判断: 元データ、銘柄、モデル内容、ローカルパスを要約に入れず、必要な集約と hash と明示的な制約だけを出す。理由: 開発資料を必要な範囲に限定するため。日付: 2026-12-05。
- 判断: 正式な suite の未露出性、予算完全性、比較 controller の実行時 hash は未検証のまま記録する。理由: hash と再計算はそれらの証明にならないため。日付: 2026-12-05。

## Outcomes & Retrospective

保存された実 trial の baseline と候補の入力、各 Docker job の spec、５成果物、保存モデルによる予測、日別 score と予算予約を再照合した。要約は既露出の 12 日についてのみ扱い、controller の開始時 hash と wall-clock は未確認とした。これはメタ研究用の開発資料であり、正式比較、同予算の保証、未使用 suite、モデル昇格の証拠ではない。

## Context and Orientation

`orchestrator.real_research_comparison.verified_baseline` は元の固定 baseline のコード、入力、成果物、完了 job を照合する。`evaluation.scorer.score` はターゲットと二つの予測のキーを一致させる。候補の trial、Docker 入力・出力と５ artifact は `runs/real-research-comparison-20261205/` に保存されている。`meta_research.shadow.compare` は完全な使用量と独立性を証明できず、候補を自動採用しない。

## Plan of Work

対象の candidate Registry を read-only transaction で読み、試行条件、baseline 由来、候補 worker、同一入力、保存 artifact と成功 attempt を照合する。完了済み Docker job の fingerprint を再計算し、新規 job を起動しない。元 snapshot の検証ラベルと二つの予測から日別 score を再計算し保存済み report と完全一致させる。モデルのテキストを読み、予測との対応を確認する。予算予約と不明な wall-clock、識別可能な source hash、検証上の限界を含む最小要約を新規ファイルに保存する。

## Concrete Steps

`python -m meta_research.research_evidence <baseline-directory> <comparison-directory> <new-output-file>` を実行する。ローカル snapshot、完了済み trial、対応 Docker image が必要。ユニット・実データ試験で改変と不完全な証拠を拒否する。

## Validation and Acceptance

モデル・予測・score・入力・job・baseline の不一致を拒否し、既存 trial を変更したり job を再起動したりしない。出力には実績がなく不明な費用、非独立な対象、未知の controller hash を明示する。格納場所や個別の銘柄・target を出さない。

## Idempotence and Recovery

入力は read-only、出力は `x` モードで新規作成して上書きしない。失敗時は結果を採用せず、既存ファイルや job を削除しない。

## Artifacts and Notes

結果は Git 対象外の `runs/meta-research-evidence-20261205.json` に保存し、ファイル SHA-256 は `ff8db13c8f55497fc0870ac993f1195fe8f62ed4e73569757667ec80c8d1b97c`。実データでの個別テスト２件では、要約が未確認事項を保持することと、再計算した score が異なる場合に失敗することを確認した。既存 job は再起動せず、両 Registry は read-only で開いた。実データ・Docker・公開 API を含む統合テスト113件は成功し、SDK 終了時に stream の ResourceWarning が２件出た。

## Interfaces and Dependencies

Python、NumPy、pandas、LightGBM、固定 scorer、既存 Registry と Docker runner を使う。出力は Git 対象外の runs/ に置く。
