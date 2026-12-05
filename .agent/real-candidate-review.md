# 実候補の限定的な独立レビューを記録する

この計画は PLANS.md に従って更新する。

## 目的

段階6に向け、固定済み実候補の非保護メタ情報と既知の証拠不足を、新規の独立 Codex session で確認する。これは限定的な資料レビューであり、時点整合性、Holdout の独立性、モデル性能、提出可否を証明しない。提出ゲートは閉じたままとする。

## Progress

- [x] (2026-12-05) 現在の合成専用 review と実候補の来歴を確認した。
- [x] (2026-12-05) 実候補について非保護の限定資料だけを作り、既存の session 証拠と再照合に接続した。
- [x] (2026-12-05) 個別テスト、既存合成レビューの再照合と実候補の独立 session を実行した。

## Surprises & Discoveries

実候補には７部品と package の照合記録があるが、未露出 Holdout、データ vintage、正式性能評価が欠ける。既存 review は合成 trial のみを受け付け、判断も `insufficient` と `reject` に限定している。session 使用量は観測下限であって厳密な上限・請求額ではない。

## Decision Log

- 判断: 実候補の試行定義は未検証の申告と明示し、値を選択して資料化する。理由: 内部パス、資格情報、保護データを渡さず、申告を証明済みと誤解させないため。日付: 2026-12-05。
- 判断: 既存の合成候補の request と証拠形式は維持し、実候補は限定された別の kind とする。理由: 過去のレビューの再照合を壊さないため。日付: 2026-12-05。
- 判断: review では承認を選べず、送信 gate に接続しない。理由: 独立 session の意見は未証明のデータ境界や評価を置き換えないため。日付: 2026-12-05。

## Outcomes & Retrospective

実候補の独立 session は学習データの公開時点、Holdout の独立性、性能証拠が不明・未提供として `insufficient` と回答した。応答、使用量、session log と候補の再照合に成功した。観測 token 数は 16,088 の下限で、確定請求額や厳密な上限ではない。これらの資料だけでは提出を承認できない。既存の合成候補 review の再照合も成功した。

## Context and Orientation

`orchestrator/candidate_review.py` は７部品、候補 ID、新規 session の request・response・親子関係・使用量の観測下限を照合する。`runs/real-frozen-baseline-20261205/registry.sqlite` は実候補と固定した trial の定義を持つ。`orchestrator/windows_research_sandbox.py` の sandbox は合成用であり、実 Holdout の境界ではない。今回渡す資料には保護データ、重み本体、認証情報を入れない。

## Plan of Work

同一 trial の７部品を照合する既存処理を再利用し、指定 kind の実 baseline だけを受け付ける。限定された target、特徴量数、元データ期間の不確かさと Holdout 不足を明記する。候補の実体から作った hash、feature、runtime と trial 定義の hash を request に結び付ける。実 session は既存の予約・再実行防止・ログ検証を使う。

## Concrete Steps

`python -m unittest discover -s tests -p test_independent_review.py -v` で合成・実候補の要約と改変拒否を確認する。実 registry の候補を一度だけ review し、保存された session の request、response、独立性、使用量の観測下限を再検証する。実行環境に必要な SDK 認証、Windows MXC、Docker を使う。

## Validation and Acceptance

既存合成候補の証拠と互換性を維持する。実候補は関連する７部品の実体と同一 trial を検証し、未知や申告を既知の証明として扱わない。誤った kind、異なる候補、改変された定義または部品を拒否する。採用判断は生成せず、結果を deployment の許可に使わない。

## Idempotence and Recovery

開始前に attempt を保存し、失敗または状態不明なら自動再起動しない。成功済みの同一 request はログを再検証して返す。既存の実データや成果物を削除しない。

## Artifacts and Notes

結果は `runs/real-frozen-baseline-20261205/registry.sqlite` の `candidate-review:<candidate_id>` attempt に保存した。session log は Codex の sessions にあり、記録に hash がある。workspace は `runs/real-candidate-review-20261205/workspaces/` に作成した。最初の起動コマンドは Python の module 探索パス不足で import 前に終了し、attempt と workspace を作っていない。探索パスを設定してから１回だけ session を開始した。個別テスト3件と実データ、Docker、公開 API を含む統合テスト108件は成功した。SDK の終了時に未閉鎖 stream の ResourceWarning が2件出た。

## Interfaces and Dependencies

既存の Python、Registry、CandidateFiles、Codex SDK、sandbox および session log を用いる。`candidate_review.run` と `verify` のインターフェースは維持する。
