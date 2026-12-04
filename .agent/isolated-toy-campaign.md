# 合成研究試行を隔離runnerと採点器に接続する

この計画は `PLANS.md` に従い更新する。

## 目的

合成データを使い、予算予約、試行登録、ネットワークなしの学習job、ホスト側の固定採点、artifact保存を一つの復旧可能な処理に接続する。検証ラベルを学習コンテナに渡さない。実データ・本番研究・Holdoutの隔離証明とは区別する。

## 進捗

- [x] (2026-12-05) 信頼した固定imageを使う合成試行とコマンドを実装した。
- [x] (2026-12-05) 実Dockerで完了、再実行、終了後の回復とartifact欠損を試した。
- [ ] SDKの役割分担と合成試行を接続した。実データ境界とLLM使用量の確定は残る。詳細は `agent-toy-loop.md`。

## 発見と判断

既存の合成campaignはホストで学習し、Docker runnerは独立して試験していた。これらを同一trialへ結び付ける。公式推論imageにはentrypointがあるので、同じimageからentrypointを外した派生imageをnetworkなしで構築する。実行imageは呼び出し側が固定IDで指定する。

## 手順と受入

ホストで合成データを時点分割し、学習labelと検証featureだけを入力に置く。登録済みattemptをrunnerで実行し、候補・baseline予測をホストのscorerで照合する。結果とモデルをhash付きartifactとして保存し、予算とtrialを終了させる。再実行は既存containerの状態を照合して結果を回収し、二重学習しない。Docker試験では終了直後のcontroller障害と成果物破損も確認する。

## 実行と復旧

派生imageは、ローカルtagが期待する固定image IDを指すことを `docker image inspect` で確認し、`docker build --network none --build-arg BASE_IMAGE=numerai-predict-local:phase7 -f docker/toy-runner.Dockerfile -t numerai-toy-runner:local docker` で構築する。BuildKitは `sha256:...` をFROMのローカルimage IDとして解釈しなかった。`python -m orchestrator.isolated_toy <出力先> <派生image ID>` で実行する。container作成・実行の状態が不明なら自動再送せずrunnerの照合規則に従う。

## 制限

実labelの隔離、hostによるbind mount書き換えの防止、Codexへの接続、LLM予算、正式な研究・昇格は未実装。出力には合成データのみを使用する。

## 結果

最初の実行ではコンテナ内の学習は成功したが、予測CSVのUTC日時文字列をscorerが受理せずに止まった。ホスト側でUTC日時に変換し、scorerの既存契約と整合させた。修正後の合成試行では80銘柄のbaseline Corr約0.9531、反転候補約-0.9531となった。失敗時のrunとcontainerは証拠として残した。

実Docker試験で学習後・採点前にcontrollerの例外を注入し、再実行でcontainerの開始時刻が変わらず、結果の回収・採点・保存を完了した。検証CSVにtargetがないこと、再実行のcache、artifact欠損の検出も確認した。予算のwall-clock使用量は実測できていないため、予約した全枠を保持する。
