# 提出準備の署名付き引き渡し

この計画は PLANS.md に従って更新する。

## Purpose / Big Picture

提出担当者は、評価環境から受け取ったパッケージが検証済みの提出準備に対応するかを、自分の環境で確認できるようになる。受け取るのはパッケージと署名付きの証明で、評価用のラベルや台帳を共有する必要はない。

## Progress

- [x] 既存の提出ゲートと保護ラベルを使う採点照合を確認した。
- [x] 発行と受取検証を実装し、両方の CLI を試した。
- [x] 合成データで署名、パッケージ照合、発行後の露出の扱いを検証した。

## Surprises & Discoveries

`docs/numerai-integration.md` には、独立レビューと候補パッケージの照合を実装予定とする旧記述が残っていた。`VerifiedDeploymentLedger` には両方の照合が実装済みなので、引き渡し手順と併せて記述を直す。

既存の推論・SDK 用 Docker イメージには `ssh-keygen` がなかった。隔離推論と採点は既存の Docker 統合テストで確認し、受取検証にはホストの OpenSSH を使った。

## Decision Log

発行済みの署名は発行時点の提出準備の証拠として扱う。送信開始は既存の `claim_send` が採点、承認、パッケージと最新の露出記録を再確認する。発行者の公開鍵は事前に受取側へ登録し、独立レビュー用とは異なる署名用途を使う。

## Context and Orientation

`deployment/provenance.py` の `VerifiedDeploymentLedger` が隔離採点、独立レビューの署名、採点結果の再計算と候補パッケージを検証する。発行側はこの台帳と成果物にアクセスできる。受取側はパッケージ、正規化した JSON、OpenSSH 署名、事前配布された公開鍵を使う。正規化によって同じフィールドから毎回同じ署名対象のバイト列を作れる。

## Plan of Work

`evaluation/deployment_handoff.py` で、準備済みかつ遠隔 ID がない要求を発行対象にする。一つの SQLite 読み取りトランザクションで既存ゲートを再検証し、要求、モデル、ラウンド、候補および照会の識別子と固定資料の SHA-256 だけを返す。`deployment/handoff.py` では受取側が指定した提出先、署名、パッケージ本体を照合する。署名用途は `numerai-agent-deployment-handoff-v1` とする。

## Concrete Steps

リポジトリ直下で `./.venv/Scripts/python.exe -X utf8 -B -m unittest discover -s tests` を実行する。Docker が利用できる環境では PowerShell で `$env:NUMERAI_TEST_HOSTED = '1'` を設定して `./.venv/Scripts/python.exe -X utf8 -B -m unittest discover -s tests -p test_holdout_isolation.py` を実行する。

## Validation and Acceptance

合成の隔離採点から作った引き渡しを、保護された台帳やラベルを渡さずに検証する。別要求、改変されたパッケージ、信頼していない署名を拒否する。同じ引き渡しの検証が成功しても、後から露出を記録した要求の送信開始が拒否されることを確かめる。

## Idempotence and Recovery

証明の生成と受取検証は読み取り操作として繰り返せる。証明ファイルの出力先は新規ファイルとし、再発行を行う場合は別のパスを指定する。

## Artifacts and Notes

試験の鍵、ラベル、パッケージは合成の一時ファイルを使う。

## Interfaces and Dependencies

`build_handoff(ledger, request_id)` は署名対象の UTF-8 バイト列を返す。`verify_handoff(payload, public_key, signature, package_path, *, request_id, model_id, round_number)` は照合したフィールドを返す。Ed25519 の署名と検証に OpenSSH の `ssh-keygen` を使う。

## Outcomes & Retrospective

通常のテストは203件中175件成功、オプトインの28件をスキップした。Docker 統合テストは2件成功した。発行 CLI は保護台帳を読み取り専用で開き、直接呼び出しと同じ署名対象を生成した。合成台帳に露出を記録した後は再発行と送信開始が拒否され、受取側では発行済み証明の内容を照合できた。本番の OS 権限と鍵の配備、実ラベルの評価、実提出は引き続き確認が必要。
