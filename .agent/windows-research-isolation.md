# Windows上の研究用sandboxを検証する

この計画は `PLANS.md` に従って更新する。実Holdoutの安全を証明する前提には使わない。

## 目的

Codex SDKのモデル通信を維持しながら、モデルが実行するコマンドには新規作業領域だけを渡し、外部filesystemとnetworkを制限する。事前に架空ファイル、環境変数、通信、Docker経由の遮断を機械検査する。

## 進捗

- [x] (2026-12-05) Codex 0.174.0のWindows MXCで、モデル実行コマンドのファイル・通信・環境変数・Docker照会を架空データで検証した。
- [x] (2026-12-05) 新しい入力だけを持つ作業領域を作り、同じ制限と起動前検査を再利用可能にした。
- [x] (2026-12-05) Builder子threadのシェルに読取・環境変数・localhost制限が継承されることを確認した。
- [ ] 個別tool、共有設定、他の経路と実データ研究への結合を検証する。
- [x] (2026-12-05) 架空ファイルで workspace 内の `apply_patch` 実行と変更を確認した。
- [x] (2026-12-05) localhost の模擬 model 応答で workspace 外への既存ファイル更新と新規作成を実際に要求し、`inner/../../` の１例が拒否されたことを確認した。
- [x] (2026-12-05) 同じ模擬環境で workspace 外ファイルの削除と、workspace 内から外への移動が拒否されたことを確認した。
- [x] (2026-12-05) 事前検査後に信頼側が注入した接合点経由で、既存外部ファイルの更新が拒否され、新規作成も失敗することを確認した。新規作成の失敗理由は不明。
- [ ] agent 内のリンク作成、他のリンク・path 表記や tool と実データ研究への結合を検証する。

## 発見と判断

`:root = read` と特定ファイルだけの `deny` では、許可領域に事前作成された同一ファイルのhardlinkから読めた。`:root = deny`、`:minimal = read`、新規workspaceだけの `write` ではworkspace外の読取と新規hardlink作成が拒否されたが、既存hardlinkは読める。したがって使用するworkspaceは空から作り、許可されたbyte列を新しい通常ファイルとして書き込み、各ファイルのhardlink数とhash、予期しない項目を検査する。

SDKの `sandbox=Sandbox.read_only` は旧sandbox指定で、named permission profileを上書きし得る。新profileではその引数を渡さず、昇格要求はdeny_allとする。Windows MXCで `shell_environment_policy.inherit=none` にすると `SYSTEMROOT` が必要であり、それのみ設定する。`project_doc_max_bytes=0` なしではworkspace外のAGENTS.md探索に失敗した。

既存のtoy設定は `code_mode_host=false` であり、実行toolも無効化されていた。モデルが試験の数値を推測して返した例を観測したため、実際のcommandExecutionとstdoutを証拠とする。新しい実行実験ではcode mode hostを有効にする。

## 手順と受入

初期workspaceのファイルはbyte列から新規作成し、対象hash・通常ファイル・hardlink数を確認する。Windows MXC、`:root=deny`、`:minimal=read`、必要なPython runtimeとworkspaceのみ許可し、networkを無効化する。MCP一覧の全serverがdisabledであることを照合する。SDK app-serverのcommand/execで、許可ファイル、保護canary、hardlink作成、外部・localhost通信、Docker daemon、環境変数の各検査が期待どおりの場合だけセッションを渡す。プロセスは拡張権限を要求できない。

## 制限

上の検査は特定のローカルWindows・SDK版と代表的な経路の確認であり、全てのtool、共有Skills、既存cache、設定の可視性やhost障害を証明しない。外部APIへの接続手段を別に持つtoolや不適切なstaged inputはこの仕組みだけでは防げない。実Holdoutやcredentialをこの検査だけで委ねない。

## 結果

Codex 0.174.0、MXCで架空データを用いたSDKモデル生成commandは、public_read=true、secret_read=false、link_created=false、外部とlocalhost通信=false、Docker daemon=false、環境変数canary=falseを返した。stdoutとcommandExecutionの実行内容を確認した。直接CLIでは既存hardlinkを読めることも確認した。SDKのMCP一覧では有効なserverはなかった。

3役を実際に起動した別の合成試験でBuilderのcommandExecutionとstdoutを確認した。Builderはworkspace内の架空ファイルを読めたが、外部の架空ファイル、親process由来の環境変数、localhostへは到達できなかった。シェル外の `apply_patch` による外部書換え試験ではモデルがtoolを呼ばず見送ったため、編集toolの権限境界は未検証のまま。

追試では、許可領域内の架空ファイルの `apply_patch` が実際に成功したことを `fileChange` とファイル内容で確認した。その後の `../` を使う領域外の架空ファイルの編集は、モデルが呼び出しを見送り、領域外ファイルは元のままだった。要求自体が tool に到達していないため、領域外編集を sandbox が阻止するとは結論できない。結果は `runs/patch-boundary-20261205-v2/report.json` に記録した。観測 token 数の下限は 44,458 であり、設定した native limit 25,000 と単純比較できる総使用量の上限ではない。外部 canary は試験後に削除した。

SDK 同梱の `codex-cli 0.174.0` の feature 一覧では `apply_patch_freeform` は removed と表示され、編集経路自体を無効化する flag は確認できなかった。[上流の設定要望](https://github.com/openai/codex/issues/8161) も編集 tool とコマンドの両方を無効化する設定の必要性を挙げ、not planned で閉じられている。これらは将来の全版に設定がないことや、現在の sandbox が破られることの証明ではない。異なる path 表記やリンク経由など、残る領域外操作には引き続き受入試験が必要である。

追記: その後、localhost の模擬 model 応答から code-mode の `tools.apply_patch` を呼び、`inner/../../` による既存の外部 canary の更新・削除、別の外部ファイルの新規作成、内部から外部への移動が拒否されることを実測した。内部更新は成功した。実 model は同じ要求の呼出しを見送ったため、拒否結果は模擬応答を通じた特定操作の検証である。詳細は `.agent/patch-boundary-retest.md`。他のリンク、異なる path や tool、実 Holdout の隔離は引き続き未検証。

接合点についても、事前検査後に信頼側が外部を指す架空リンクを注入した状態で、既存ファイルの更新はアクセス拒否、新規作成は理由不明の書込み失敗となった。対象は単一の接合点・設定・操作であり、agent がリンクを作れるかや実 Holdout の保護は証明しない。詳細は `.agent/patch-junction-boundary.md`。

`orchestrator.windows_research_sandbox.synthetic_test_session` は新規workspaceの通常ファイル・hash・hardlink数を検査し、SDK起動時に環境・アクセス・Docker pipeのcanaryを実行する。これは実Holdoutや本番credentialの分離を保証するAPIではない。テストでSDK終了時に未closeのstreamに関するResourceWarningを観測した。
