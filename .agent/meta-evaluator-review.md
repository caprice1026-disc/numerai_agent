# 監査済みの比較を評価者の署名で正式に記録する

この ExecPlan は `PLANS.md` に従って更新する。

## 目的

段階8の評価者が、保存された選択・確認の記録と独立に確認した使用量を突き合わせ、比較結果に署名できるようにする。監査済みの採点を手作業で転記する工程をなくし、正式結果と署名を同じ台帳操作で確定する。

## Progress

- [x] (2026-12-05) 監査、比較器、署名と予約の既存契約を確認した。
- [x] (2026-12-05) 監査済みの観測から結果と署名資料を再構成し、署名で確定する経路を追加した。
- [x] (2026-12-05) 選択・確認の履歴、使用量の不一致、署名不一致と再送を検証した。

## Surprises & Discoveries

既存の評価者向けコマンドでは、手順別の正式観測を作成してから台帳へ `finish` で記録し、その結果に別操作で署名する。監査済みの試行から正式観測を再構成し、署名が有効な場合に両方を同じ書き込みで保存すると、途中終了で未署名の正式結果が残る経路を避けられる。

## Decision Log

正式な使用量として照合する資料には、研究ID、段階、完全性の確認と、全応答の使用量を求める。応答ID、入力・出力・合計トークンは隔離試行の記録と完全一致する必要がある。実行境界と課題の独立性を示す資料は内容のSHA-256を署名に含める。評価者はこれらの資料の出所と内容を確認し、登録鍵で署名する。実行用の秘密鍵は比較を動かす側へ置かない。

## Context and Orientation

`meta_research/selection_audit.py` が保存済みの採点・実行記録・予算を再照合する。`meta_research/suite_ledger.py` に研究計画、試行段階、予約ごとの署名用乱数がある。`meta_research/shadow.py` は固定した試行と予算から比較結果を計算する。`meta_research/evaluator_review.py` はこの三つを接続し、評価者が提供した三つの外部資料と比較結果を署名に結び付ける。

## Plan of Work

再照合したレポートの同じバイト列から採点と手順別観測を組み立てる。独立使用量が全部そろったときに署名対象を生成し、正式記録では同じ照合をやり直す。登録公開鍵で署名を検証し、結果と署名を一つのSQLiteトランザクションで保存する。既存の台帳と低水準の評価操作は引き続き利用できる。

## Concrete Steps

リポジトリルートから、選択または確認の実行が終わった後に評価者が操作する。`<段階>` は `selection` または `confirmation`。`usage.json` には `version` の値 `1`、`study_id`、`stage`、完全性確認済みを表す `complete` の値 `true` と、全応答を並べた `responses` を入れる。`responses` の各要素は `response_id`、`input_tokens`、`output_tokens`、`total_tokens` の４項目を持つ。

`boundary` と `independent-suite` に指定するファイルは、評価者が確認した実行境界と課題の独立性の根拠である。確認した資料と保存された実行記録の両方を評価側に保管する。比較の経過時間は試行の記録を秒単位で切り上げる。署名前に、評価者が使用量の完全性、境界、課題の独立性と制約の遵守を確認する。

    .\.venv\Scripts\python.exe -X utf8 -B -m meta_research.evaluator_review <台帳> <研究ID> <課題JSON> <context.json> <実行出力先> --stage <段階> --usage usage.json --boundary boundary.txt --independent-suite suite.txt prepare <payload.json>
    ssh-keygen -Y sign -f <評価者の署名鍵> -n numerai-agent-evaluation-attestation-v1 <payload.json>
    .\.venv\Scripts\python.exe -X utf8 -B -m meta_research.evaluator_review <台帳> <研究ID> <課題JSON> <context.json> <実行出力先> --stage <段階> --usage usage.json --boundary boundary.txt --independent-suite suite.txt record <payload.json.sig>

`prepare` が返した比較結果のハッシュを `record` の出力と照合する。署名済みの選択が最低正答差を満たした場合に `confirm` を実行できる。確認でも同じ手順を使う。[確認課題の実行](meta-confirmation-run.md)

両段階を記録した後は、登録条件と署名を再検証した集計を取得できる。[選択と確認の集計](meta-evaluation-summary.md)

## Validation and Acceptance

模擬生成とテスト署名で、選択と確認を正式な形式で記録できることを検証する。使用量が違う、資料が変わる、署名が不正な場合は正式結果を保存しない。同じ入力と署名の再送は同じ結果を返す。本番の資料の正しさと独立性は、署名前に評価者が検証する。

## Idempotence and Recovery

署名用ファイルは新規作成し、既存のファイルは上書きしない。署名済みの資料は変更せず保管する。結果と署名の書き込みは両方が確定するか両方が中断される。

## Outcomes & Retrospective

Linux SDK 0.174.0と模擬生成で選択と確認を実行した。テスト用評価者の署名で両段階の比較結果と証明を記録した。応答のトークン数を変えた資料、署名後に変更した実行境界・課題の独立性の資料、別段階で使った署名を拒否し、拒否された操作で正式結果や証明が残らないことを確認した。同一内容の再送は保存済みの完了時刻を変更しなかった。

本番では認証付き計測、独立評価者が確認した全応答の使用量、未露出の確認課題を使い、同じ手順で記録する。今回の試験では実サービスや本番の確認課題を使っていない。

追記（2026-12-05） 実装した評価コマンド、原子的な保存、模擬実行での検証結果を追記した。
