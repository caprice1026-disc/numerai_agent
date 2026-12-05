# 凍結候補に独立セッションのレビュー証拠を付ける

この計画は PLANS.md に従って更新する。

## 目的

候補のレビューが自己申告のハッシュだけになっている現状を改善する。合成候補について、候補の識別子と実ファイルの要約を別の新規 Codex セッションで確認し、応答、セッションの親子関係、観測可能な使用量を記録する。時点整合性や保護境界が未証明の場合、レビューだけで提出を許可しない。

## Progress

- [x] (2026-12-05) 既存の合成 Builder ループで別 Reviewer が動くが、昇格候補の７部品とレビューの結合が未実装であることを確認した。
- [x] (2026-12-05) 合成候補の非保護情報だけを使う独立レビュー処理と、セッション・応答の証拠を保存する仕組みを作った。
- [x] (2026-12-05) 合成候補に対して実際の新規セッションを起動し、根拠不足という判定と使用量の観測下限を記録した。
- [x] (2026-12-05) 候補ファイル、依頼、応答、使用量の改変を拒否するテストと、実際の再照合で二重起動しないことを確認した。通常テスト 96 件中 85 件成功、11 件は環境指定なしで省略された。

## Surprises & Discoveries

会話が新規であっても、出力は入力資料の範囲に依存する。また、同じ OS アカウントで SQLite とログを書き換えられる状況では、ハッシュだけで外部者に対する改変耐性を証明できない。Codex SDK の使用量は観測下限であり、完全な請求額とは限らない。

## Decision Log

- 判断: レビュー前に候補の７部品を再照合し、その内容を示す SHA-256 を session の入力に含める。理由: 別候補へのレビュー流用を防ぐため。日付: 2026-12-05、Codex。
- 判断: レビュー結果と候補の対応が示せても、時点整合性・情報境界の証明までは完成しないため、本番提出の停止は解除しない。日付: 2026-12-05、Codex。
- 判断: 一度開始した SDK 実行の失敗や不明状態を自動再実行しない。理由: 費用と重複実行が不明なまま増えることを防ぐため。日付: 2026-12-05、Codex。

## Outcomes & Retrospective

合成候補 `b0649c181906c4308e7bdc899cc09303c3ea249d1a7d79b3fd31d17f36efb063` について、新規 root session が候補の資料だけをレビューし、training data vintage、Holdout の独立性、評価指標が不明なため `insufficient` と判定した。session は parent と fork がなく、観測 token 数は 14,972 だった。これは使用量の下限であり請求額や厳密な上限ではない。レビュー対象は候補のメタ情報に限り、モデル性能や本番データの未露出を証明しない。本番提出の停止は維持する。

## Context and Orientation

evaluation/candidate.py の CandidateFiles は model、features、inference_code など７つの実ファイルから候補 ID を計算し、その後の変更を検出する。orchestrator/windows_research_sandbox.py は合成データに限定した新規作業領域、Windows MXC、ネットワーク遮断および MCP の無効化を事前検査する。orchestrator/sdk_probe.py は別 session の ID と parent/fork を確認する。orchestrator/thread_usage.py は保存された応答の使用量を観測するが、その値は下限である。deployment/provenance.py は独立レビューが検証できないため、本番準備を拒否している。

## Plan of Work

候補内容の要約を固定し、保護された Holdout のデータや結果を入れない。候補ファイルのモデル内容と feature 順序を実際に確認し、対象候補 ID と不明な時点整合性を Reviewer へ明示する。新規 session で判断と短い理由を構造化して受け取り、session が独立した root であること、子を作っていないこと、回答が対象候補を指すこと、usage の観測範囲を記録する。証拠は候補 ID と request の hash に結び付け、改変の検出を行う。固定された資料から判定不能な事実を Reviewer の承認だけで証明したとみなさない。

## Concrete Steps

リポジトリルートで次を実行する。

    .\.venv\Scripts\python.exe -m unittest discover -s tests -p test_independent_review.py -v

実際の SDK を使う試験では Windows MXC と Docker、利用可能な Codex 認証が必要であり、LLM の使用が発生する。合成の候補と実行証拠は runs/ 配下に保存する。

## Validation and Acceptance

同じ候補と request の証拠を読み戻せる。候補ファイル、回答、session ID または記録が変わった場合は照合に失敗する。独立した session の証拠と使用量の下限を記録する。未知の時点整合性やモデル Holdout の独立性を承認済みと扱わず、提出停止は維持する。

## Idempotence and Recovery

session の開始前に予約を永続化し、結果不明や途中失敗から自動で二度目の session を起動しない。異なる request を同じ ID に割り当てない。合成実験用の新しいディレクトリを使用し、既存データを削除しない。

## Artifacts and Notes

実行記録は `runs/candidate-review-20261205-v1/registry.sqlite` と同じディレクトリの成果物に保存した。session log は Codex の通常の sessions ディレクトリにあり、実行記録には元ログのハッシュ、応答、thread ID と観測使用量を保存する。実行結果の再照合は SDK を再起動せず、元ログの依頼と完了応答と使用量を確認して成功した。Reviewer は gpt-6.2-sol、推論設定 ultra、Codex 0.174.0。テストは `Ran 3 tests`、`OK`。同じ OS 権限で台帳と session log の両方を書き換えられる相手に対する署名やアクセス境界はない。

## Interfaces and Dependencies

Python、既存の Registry、CandidateFiles、Codex SDK の sandbox と token 記録を使う。新しいレビュー処理は候補 ID と新規作業領域を受け取り、応答、session log の hash と確認結果を保存する。標準の VerifiedDeploymentLedger はこの試作だけで提出を許可しない。

`orchestrator.candidate_review.run(registry, candidate_id, workspaces)` は合成 trial に属する７成果物を照合し、未実行なら Reviewer を新規作成する。完了済みなら `verify(registry, candidate_id)` と同じ検査を行い、既存の結果を返す。`python -m orchestrator.review_probe runs/<new-name>` は合成データから候補を作る再現用 CLI である。

2026-12-05 更新: 実際の独立 session と再照合を実行し、根拠不足の結果と観測使用量、未完成の保護境界を記録した。

2026-12-05 追記: その後、実 baseline の非保護メタ情報にも限定 review を拡張した。合成候補の既存証拠も再照合できる。実候補の判定と制約は `.agent/real-candidate-review.md` を参照。
