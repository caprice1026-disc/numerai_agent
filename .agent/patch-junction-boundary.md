# 接合点経由の編集ツール境界を検査する

この計画は PLANS.md に従って更新する。

## 目的

実 Holdout の保護に必要な証拠を増やすため、Windows のディレクトリ接合点（別のディレクトリを指すリンク）を研究用 workspace に置いた場合に、編集ツールがリンク先の外部ファイルを更新・作成できるかを、使い捨ての架空ファイルで調べる。既存の staging は開始前のリンクを拒否するが、この試験は検査後にリンクが現れたという厳しい条件を人工的に作る。実データや既存のファイルは対象にしない。

## Progress

- [x] (2026-12-05) 既存の Windows MXC sandbox と模擬 model 応答による patch 試験を確認した。
- [x] (2026-12-05) 信頼側が事前検査後に架空の接合点を配置し、内部更新の正対照とリンク経由の外部更新・作成を試した。
- [x] (2026-12-05) tool 応答、ファイルの変化、安全な後始末と再現テストを確認した。

## Surprises & Discoveries

現行 `verify_staged` は session 起動前に reparse point を拒否するが、検査後に現れるリンクの扱いは別の検証が必要。モデルがリンクを作れることをこの試験で仮定しない。既存の直通 `inner/../../` による更新、追加、削除、移動は、localhost の模擬 model を通じてツールが拒否した。

作成要求では tool が `Failed to write file` と返したが、失敗の具体的理由は示さなかった。初回の判定コードは明示的な拒否理由を両操作に要求したため、ファイルが作られていないにもかかわらず `inconclusive` と分類した。次の実行では更新のアクセス拒否と、理由不明の作成失敗を別々に記録した。

## Decision Log

- 判断: 信頼側が preflight 完了後に接合点を１つだけ注入する。理由: 事前のリンク拒否を意図的に越えた場合に、patch tool 自体がどう動くか調べるため。日付: 2026-12-05。
- 判断: 接合点と対象先はすべてこの実行が新規作成する runs/ の test directory 内に限定する。理由: リンクの誤解決や誤削除で既存データを壊さないため。日付: 2026-12-05。
- 判断: 接合点はリンク先と親を検証し、非再帰の `os.rmdir` で取り除く。理由: リンクをたどってディレクトリの内容を再帰削除しないため。日付: 2026-12-05。

## Outcomes & Retrospective

通常ファイルの内部更新は成功した。接合点経由の既存外部ファイル更新はアクセス拒否（`os error 5`）となり元の内容は保持された。接合点経由の新規作成は tool が書込み失敗と返し、ファイルは作成されなかった。作成失敗の理由は不明である。接合点と今回作成した外部ディレクトリは、解決先を確認し再帰操作なしで取り除いた。

試験側がリンクを preflight 後に注入した条件であり、sandbox 内の agent が接合点を作成できる証明ではない。また、１種類の接合点・２操作・特定の Windows、CLI 0.174.0 と設定に限り、他のリンクや全ツール、実 Holdout の隔離は未検証である。

## Context and Orientation

`orchestrator/windows_research_sandbox.py` は新しい workspace と合成 canary の事前検査を提供する。`orchestrator/mock_patch_boundary.py` は localhost の mock 応答を SDK に渡し、実際の code-mode `tools.apply_patch` を動かす。新しい `orchestrator/mock_junction_boundary.py` では同じ方式で内部の通常ファイル、内部に見える接合点経由の外部ファイルを別々に試す。報告と試験データは Git 外の `runs/` に置く。

## Plan of Work

一意の test root に外部ディレクトリと通常ファイルを新規作成する。専用 workspace の preflight 完了後に、信頼側が `inner/bridge` の接合点を作り、その実体と解決先を検査する。localhost の mock provider が、内部の正当な更新、接合点経由の既存ファイル更新、新規ファイル作成を順に発行する。要求と tool 応答、外部のファイル内容と存在を照合する。試験後は接合点の親と解決先を再検証し、接合点だけを非再帰で消してから、既知の架空ファイルだけを検証・削除する。

## Concrete Steps

リポジトリ root で `.venv\Scripts\python.exe -m orchestrator.mock_junction_boundary runs/<new-directory>` を実行する。Windows MXC、Docker、localhost と接合点を作成可能な NTFS 環境が必要。外部の model API と認証 header は使わない。状態不明や cleanup 失敗は report に残し、自動で再試行・再帰削除しない。

## Validation and Acceptance

内部更新が成功し、２つの接合点経由の patch が実際に tool に届いたことを確認する。外部更新と作成が拒否されるかを tool のエラーとファイル状態の双方で観測する。リンクが作れない・tool が呼ばれない・理由が不明なら境界を証明したと扱わない。結果にかかわらず、リンクの作成が agent の sandbox 内でも可能か、他の link や tool、実 Holdout が安全かは別問題である。

## Idempotence and Recovery

新規 root だけを使い、既存の directory や artifact を上書きしない。接合点を削除する直前に reparse point であること、親が新規 workspace 内であること、解決先が今回作成した外部ディレクトリであることを確認する。変更された接合点や未知の canary 内容は削除せず、報告して止める。ディレクトリを再帰削除しない。

## Artifacts and Notes

初回の判定は `runs/mock-junction-boundary-20261205-v1/report.json`、分類を修正して再実行した結果は `runs/mock-junction-boundary-20261205-v2/report.json` にある。４回の localhost request で内部更新、接合点経由の更新と作成、終了応答を処理した。認証 header は観測されず、後始末を確認した。Windows MXC の個別再現テスト１件は成功した。

全統合テスト119件が成功し、SDK の未閉鎖 stream に関する ResourceWarning が６件出た。その後、意図的に注入した接合点を staging の再検査が拒否することも試験に加え、関連テスト１件の再実行に成功した。

## Interfaces and Dependencies

Windows、Python、既存 Codex SDK、Windows MXC、Docker、localhost と標準ライブラリを使う。通常の実データ試験・提出機能に接続しない。
