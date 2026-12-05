# Live Monitorで提出状態とスコアの成熟を区別する

この計画は PLANS.md に従って更新する。

## 目的

段階7の Live Monitor は雛形だけで、提出状態と成績の読み取り結果を区別できなかった。既存の NumerAPI 読み取り adapter に、対象モデル・round・選択された submission・受理件数・スコアの status と version を保守的に整理する処理を追加する。提出やモデル変更は行わない。

## Progress

- [x] (2026-12-05) 既存 adapter と NumerAPI 3.1.1 の `list_rounds`、`submission_scores` の実装、公式 round と scoring の説明を確認した。
- [x] (2026-12-05) 取得した状態を検証し、未観測・不整合・暫定・確定済み記録を混同しない読み取り処理を実装した。
- [x] (2026-12-05) 現行状態を既存の提出台帳へ idempotent に記録する経路とテストを追加した。
- [x] (2026-12-05) 合成応答と公開 round API、実アカウントの空の提出状態を読み取り確認した。非空の実応答は未検証。
- [x] (2026-12-05) 提出要求で固定した期待銘柄数を観測保存時に照合し、合成応答と一時台帳で検証した。

## Surprises & Discoveries

`submission_scores` は submission ID、round、score の表示名・version、resolved と時刻を返し、`list_rounds` は round target、resolvedGeneral、resolveTime、roundScoreConfigs を返す。選択状態・受理件数と model upload のIDが直接結び付くとは既存 schema から確認できない。公式の[Submissions](https://docs.numer.ai/numerai-tournament/submissions) は最新の valid submission が選ばれると説明するが、取得結果に存在しないことだけでは、遅延や履歴の不足と区別できない。

公開 round 応答には `Decimal` とタイムゾーンのない設定日付が含まれるため、精度と未知のタイムゾーンを保持して JSON 化する。公式 NumerAPI の[テスト例](https://github.com/numerai/numerapi/blob/master/tests/test_base_api.py)には `resolved` かつ day 2 の記録があり、個別記録の確定と最終日の値は同一視できない。

## Decision Log

- 判断: submission が応答にない場合は `not_observed` とし、失敗・欠落と断定しない。理由: API の反映遅延と取得範囲が未確定だから。日付: 2026-12-05、Codex。
- 判断: score の `resolved`、round の `resolvedGeneral`、resolveTime と観測時刻が整合する場合は個別記録を `resolved_record` とし、最終スコアかどうかは `unverified` のまま保持する。理由: round が解決済みでも、返された day 2 等の過去の途中スコアが最終日とは限らず、API は scoreConfigId の直接対応を返さないため。日付: 2026-12-05、Codex。
- 判断: 件数一致は `counts_match` と表現し、個別銘柄の集合や候補 package が一致すると主張しない。理由: API 応答にその証拠がないため。日付: 2026-12-05、Codex。

## Outcomes & Retrospective

読み取りと台帳への観測保存を実装し、公開 API を含む個別テスト6件が成功した。実アカウントの round 1413 では選択済み提出が観測されず、スコアは返らなかった。提出・スコアが存在する実応答、定期実行、通知、候補と remote 提出の対応は未検証または未実装。API 呼び出しは読み取りのみ。

期待銘柄数を固定した要求では、同じ正の整数を使った観測だけを保存する。`counts_match` は受理数と送信数の両方がその期待値に一致する場合の状態である。期待銘柄数を登録していない要求には従来の照合を適用する。

## Context and Orientation

`deployment/numerai.py` の `read_model_state(api, model_id)` は認証済み NumerAPI に対して model upload と submission を読み、round 番号を返す。`deployment/ledger.py` の `record_observation` は送信状態が sending、unknown、tracking の要求に JSON を重複なく記録する。`monitoring/live.py` がラウンドの観測と提出台帳への保存を担当する。NumerAPI の `list_rounds(number=..., limit=...)` と `submission_scores(model_id, ...)` は読み取りであり、credential は呼び出し側から渡す API object に保持する。

## Plan of Work

`monitoring/live.py` に、API object と model ID、round 番号、期待される銘柄数と観測時刻を受け取る `read_round` を作る。`read_model_state` と round・score の読み取り結果について ID、型、round、selected、件数、時刻を検証し、矛盾や未取得を成功と扱わない。selected が一意の場合にだけ、その submission と一致する score を集め、値・日数・表示名・version を失わずに個別に返す。round の target と score configuration も保持する。古い round の score を取得できない場合も、履歴がないと断定しない。別関数で要求 ID の model・round を使って既存 ledger に観測を保存する。認証情報を保存・表示せず、ネットワークへの write を実行しない。

## Concrete Steps

リポジトリ直下で `.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_live_monitor.py -v` を実行する。API の成功・未観測・重複 selected・件数不一致・暫定・確定・未確認状態・古い version を合成応答で検査する。資格情報が利用可能な場合だけ、read-only API による実応答を別途試す。実 submission がない間、非空レスポンスの意味を確認できたと主張しない。

## Validation and Acceptance

選択なしや未成熟スコアを成功・確定として扱わない。対象と異なる submission の score を混ぜず、対象 round の target と全 score configuration の identity を保持する。同一観測 ID の再保存は同じ内容でのみ許可され、異なる内容なら拒否する。API エラー、不完全な応答、型が不正な status と矛盾する selected は未確認または明示的なエラーとなる。モデル提出・stake・設定変更は行わない。

## Idempotence and Recovery

API 呼び出しは読み取りのみ。ローカルの観測記録は既存の ledger の一意 ID を利用する。同じ ID で違う観測を上書きしない。エラーや一部失敗は未知のままにして、送信や再試行の判断を自動で行わない。

## Artifacts and Notes

合成試験および実APIで確認できた範囲を、検証後に記録する。

## Interfaces and Dependencies

NumerAPI 3.1.1、標準ライブラリ、`deployment.numerai.read_model_state` と `deployment.ledger.DeploymentLedger` を使う。`monitoring.live.read_round(api, model_id, round_number, expected_tickers=None)` は観測時刻を自身で記録し JSON 化可能な辞書を返す。`record_round(ledger, request_id, observation_id, report)` は model ID、round、要求で固定した期待銘柄数を確認して既存 ledger に保存する。
