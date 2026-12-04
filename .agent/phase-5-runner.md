# 隔離された学習jobを予約して復旧する

この計画は `PLANS.md` に従って更新する。正式な研究ループ開始はPhase 2の情報境界とbudgetの強制が成立してから行う。

## 目的

許可された入力だけを渡したコンテナでjobを実行し、controllerの再実行時には既存jobの状態を照合して重複実行を防ぐ。タイムアウト時はコンテナの停止を要求し、実際の状態を確認する。

## 進捗

- [x] (2026-12-05) Docker 29.8.2の非root・network none・読み取り専用入力を合成データで確認した。
- [x] (2026-12-05) 固定したコンテナ制約、事前予約、開始・再開・終了の照合を実装した。
- [x] (2026-12-05) 正常終了、timeout、終了後の再接続、異なる設定による名前衝突を実Dockerで検証した。
- [ ] 信頼済みimageのcontainer内監視でcontroller停止後の期限を強制した。残りは予算・agent・scorerの本番結合とhost・Docker daemon障害時の復旧検証。

## 発見

Docker CLIは権限のないsandboxからはdaemonに接続できなかったが、権限を与えた環境でDocker Desktopを起動した後は利用できた。コンテナのネットワーク遮断は、同じhost上のCodexのアクセスを制御しない。

## 判断の記録

2026-12-05。Docker container名を事前にattemptへ保存し、DB上で開始状態へ遷移してからcontainerを作成する。開始済み記録に対応するcontainerが見つからない場合は、実行済みか不明なので自動で再作成しない。containerの設定に識別hashを付け、違う内容の同名containerを使わない。

## 結果と振り返り

作業中。コンテナだけでは研究agent全体の漏洩防止もLLM予算の制御も完成しない。

## 背景と配置

`registry/store.py` はattemptと外部job IDを保存し、`orchestrator/container_runner.py` はDocker CLIで当該jobを作成・確認する。containerはホストとは別のprocess名前空間とファイルシステムを持つ。研究で扱う許可済み入力のみをread-onlyでmountし、ネットワークなし、非root、資源制限付きで起動する。

## 作業手順

imageを固定し、入力ディレクトリ、command、CPU・RAM・wall-clock上限を検証する。事前予約されたattemptの状態とDocker上のcontainer名を照合し、存在すれば識別hashと実状態を検査する。予約から開始権を得た呼出しだけが `created` containerをstartする。再開時の `created` は開始済みか不確かな状態として自動実行せず、`running` は待機、`exited` は結果を回収する。timeoutでは停止・状態の再確認を行い、成功したと決めつけない。launch前後に失敗した場合も履歴を残し、containerの存在を照合する。

## 実行手順

リポジトリ直下で `.venv/Scripts/python.exe -m unittest discover -s tests -v` を実行する。Dockerの実地試験は起動済みdaemonとローカルimageを使用し、合成データと一時DBのみを使う。確認用containerは状態を照合した後に削除する。

## 検証と受入

既存containerの再接続で2回実行しないこと、異なる入力条件で同じcontainer名を拒否すること、期限超過でコンテナが停止状態になったことを実測する。信頼済みimageの期限監視を有効にしたときはcontroller停止後もコンテナ内で期限を強制し、再接続後の状態を確認する。host・daemon停止時は別途確認する。

## 再実行と復旧

DBの予約とDockerの状態を先に照合する。開始済み記録のcontainerが存在しなければ自動再送せず、不明な状態として報告する。停止済みcontainerは調査と回収後まで保持する。

## 証拠

合成入力のみをread-only mountしたcontainerで、外部接続の失敗と保護pathが見えないことを確認した。Docker 29.8.2、ローカルpython imageで、runnerの正常出力、再実行時の同一結果、終了直後の障害から二重起動せず回収、異なる同名containerの拒否、timeout後のexitedを確認した。Windows Python 3.10ではDockerの8桁以上の小数秒を直接読めず、精度を6桁に正規化してから再試験した。

公式Numerai Python 3.13 imageでは、pids上限32のまま数値ライブラリが大量のスレッドを作り `libgomp: Thread creation failed` となった。OpenMP、OpenBLAS、MKL、NumExprを1スレッドに固定し、書き込み可能な一時領域を設けて再試験したところ、runner経由の公式predict.pyが合成データで正常終了した。

入力hashは起動前に計算するが、read-only bind mountはhost側の書き換えを防がない。入力を実験中に不変にするOS権限は未実装。入力には保護対象を含めないことが前提。

期限監視を既定で有効にし、呼出側が明示した信頼済みimage IDのみを使用する。containerのPID 1は限定されたcapabilityを持つ監視用processで、実行コードはUID 65534・capabilityなし・no-new-privilegesの子processとして実行する。監視用Pythonは `-I` で起動し、imageの書き込み可能volumeと動的loaderの上書きを拒否し、healthcheckを無効にする。子から監視processへのSIGKILLが拒否されること、controllerを強制終了しても期限後にcontainerがexit code 124で終了し、再接続後にinterruptedとして台帳に記録されることを実Dockerで確認した。監視processに使用するPython実行ファイルは信頼済みimageの内容に依存するため、imageの審査とIDの固定が必要。旧runnerの照合には `enforce_deadline=False` を明示できるが、controller停止時の期限強制はない。daemonやhost自体の障害からの復旧は未検証。

## インターフェースと依存

`orchestrator.container_runner` は標準ライブラリのsubprocessとDocker CLI、既存の `Registry` を使用する。job IDを一意に予約し、imageはローカルに存在する不変IDを指定する。

変更記録（2026-12-05）: 起動権の競合と復旧時の二重実行を避けるため、再開時のcreatedは手動照合が必要な状態とし、実Dockerの結果と制限を記録した。

変更記録（2026-12-05）: 公式runtimeとの結合試験により数値ライブラリのスレッド数と一時領域を固定した。

変更記録（2026-12-05）: 信頼済みimage内での期限監視と権限分離を追加し、controller強制終了後の停止・再照合を実測した。
