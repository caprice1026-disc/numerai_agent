# Live Monitor

`monitoring.live.read_round(api, model_id, round_number, expected_tickers=None)` は認証済み NumerAPI から対象モデルとラウンドの状態を読み取り、提出の選択状態、件数、round target、score configuration、スコア記録を整理する。`record_round` は既存の提出台帳に同じ観測を重複なく記録する。送信や再送、モデルの切り替えは行わない。

`not_observed` は取得結果に選択済み提出が見つからなかったことを示し、提出の欠落を断定しない。件数の一致は個別銘柄の一致を保証しない。スコアの `resolved_record` は該当記録の状態を表し、最終日の値や score configuration との対応は未確認のまま残す。応答は同時点のスナップショットではなく、過去スコアの取得範囲にも上限がある。

実アカウントの読み取りは対象ラウンドに選択済み提出を観測しない状態で確認した。提出やスコアが存在する実応答、定期実行、通知は未検証または未実装。合成応答のテストは `python -m unittest discover -s tests -p test_live_monitor.py -v` で実行できる。

個々の提出要求に対応する観測には、既知の遠隔IDとラウンドを確認する機能を使う。[遠隔IDからの再照合](../.agent/numerai-remote-reconciliation.md)

[設計文書](../docs/numerai-integration.md)を参照。
