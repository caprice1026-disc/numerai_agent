# Numeraiの提出状態を照合する

この計画は `PLANS.md` に従って更新する。未検証の候補は提出しない。

## 目的

固定された候補とモデル枠、round、遠隔処理IDを関連付け、受理された提出と完了していないuploadを区別する。ネットワーク障害や再起動後に遠隔状態を確認してから処理する。

## 進捗

- [x] (2026-12-05) 実アカウントでround、モデル枠数、model upload runtimeの一覧応答を読み取り確認した。
- [ ] 実API schemaに合わせた読み取りadapterと送信要求の台帳を実装した。残りは実upload・遠隔状態判定との接続。
- [ ] 同一モデル枠・roundの同時要求防止、送信権の同時claim、timeout後の不明状態と遠隔ID照合を合成試験した。残りは実APIのterminal状態の照合。
- [x] (2026-12-05) APIが示す公式commitのPython 3.13環境を構築し、合成モデルのpickleと公式predict.pyの互換性を検証した。
- [x] (2026-12-05) 署名済みの要求と送信権を照合し、転送成功後にモデル登録を一度だけ呼ぶ処理を模擬通信で検証した。[モデルの送信と再照合](numerai-model-upload-dispatch.md)
- [ ] 凍結・昇格済み候補の推論をホスト条件で検証し、提出とlive監視を行う。

## 発見

NumerAPI 3.1.1の `get_current_round`、`get_models`、`model_upload_docker_images` が認証付き接続で応答した。確認時のroundは1413、アカウントのモデル枠は1件、runtime一覧応答は7要素。remote uploadや提出は行っていない。

GraphQL introspectionで `computePickles` はvalidation・diagnostics・triggerの各状態と割当先を、`submissions` はround番号、selected、受理数・提出数を返せることを確認した。対象モデル枠への読み取りqueryはエラーなしで、既存uploadとsubmissionはいずれも0件だった。`submission_ids()` の返却項目だけではroundや受理状態を確認できない。取得したNumerAPI 3.1.1の `model_upload` はストレージへのPUT応答を明示的に検証せずIDを返す実装のため、その返却のみではupload成功を証明しない。

実APIのruntime一覧ではPython 3.10はv5用、v6向けにはPython 3.11・3.12・3.13等が表示された。公式 `numerai-predict` commit `e782c7dc92f0e7aaf41219f90d3a9d768df6c84b` のPython 3.13要件ではLightGBM 4.5.0、cloudpickle 3.1.2、NumPy 2.2.6、pandas 2.3.3。開発用Python 3.10 / LightGBM 4.7.0 / cloudpickle 3.1.3のモデルを、そのままv6向けpickleとして扱わない。READMEに記載の `ghcr.io/numerai/numerai_predict_py_3_13:stable` はmanifest照会で `manifest unknown` を返した。

実APIの `computePickleDockerImages` はデフォルトのPython 3.13にtag `e782c7d` を返し、ローカルに取得した公式commitと一致した。公式READMEの `stable` tagは見つからなかったが、このcommit tagのmanifestは取得できた。大容量の重複downloadを避け、公式Dockerfileから構築したlocal image `sha256:cd0a387d41f255ac72ade636c3eef2989d53db45ee1f31b1dc319ea6ccf97eab` を使用した。イメージのbase OSは構築時点のものなので、公開済みimage自体と完全に同一であることは未検証。

## 判断の記録

2026-12-05。認証情報はGit外に保持し、読むだけの接続と外部への変更操作を区別する。現在の候補には固定評価・隔離・昇格の証拠が揃っていないため、実際の提出を開始しない。

## 結果と振り返り

公開スキーマでアップロード、実行トリガー、提出を識別子で結ぶ項目を確認した。既知の遠隔IDから対象ラウンドで観測された提出を再照合し、台帳へ保存する。実サービスの非空応答と実送信の照合は未検証。[遠隔IDからの再照合](numerai-remote-reconciliation.md)

## 背景と配置

`deployment/` は提出用のcredentialとadapter、`monitoring/` は処理状態と成熟後のスコアを扱う。研究agentへ提出credentialや全期間Diagnosticsを渡さない。NumerAPIはNumeraiの公式Python API clientである。

## 作業手順

固定候補のhash、対象model ID、round、送信要求、remote IDと状態を記録する。送信前に同じモデル枠・roundの既存要求とremote状態を照合する。タイムアウトで結果が不明なら新規送信せず、既存remote操作の照合を続ける。upload IDだけで成功を判断せず、validationと割当、対象roundの有効な提出を確認する。成果指標の確定前は未成熟状態を維持する。

`deployment/predict.py` に、固定したLightGBMモデルと順序付き特徴量から入力indexを保持したrank済みの `prediction` 表を返す関数を置く。cloudpickleで保存して公式runtimeと同じPython・ライブラリ版のプロセスで再読込し、欠損列・重複index・無効値の拒否と入力順の維持を合成データで検証する。任意のpickleを正解labelを保持するscorerに読み込ませない。

## 実行手順

リポジトリ直下で `.venv/Scripts/python.exe -m unittest discover -s tests -v` を実行する。実APIの読み取り試験にはGit外のcredentialを使用し、秘密情報をログやGitに書かない。書き込み試験は適格な候補と回復処理の完成後に行う。

## 検証と受入

再試行時に重複提出せず、remoteの成功・失敗・不明を区別できる。タイムアウト直後に送信が完了していたケースを再現して照合する。対象roundのvalid submission、model hash、状態推移を追跡し、成熟したlive scoreは未確定値と区別する。

## 再実行と復旧

読み取り操作は繰り返せる。書き込み結果が不明な場合は新しい提出を行わず、remote ID・モデル枠・round・要求履歴を使って照合する。

## 証拠

実アカウントで `get_current_round()` は1413、`get_models()` は1件、`model_upload_docker_images()` は7要素の辞書を返した。

`deployment.numerai.read_model_state` を実アカウントで呼び、round 1413、upload 0件、submission 0件を取得した。外部変更は実行していない。状態値の意味と非空データの実応答は未確認。

公式commitから構築したPython 3.13 containerで合成LightGBMモデルを学習し、`deployment.package.package_model` でhashとPython・LightGBM・cloudpickleの版を検証してpickle化した。ネットワークなし、非root、1 CPU、4GB、入力read-onlyの別containerで公式 `predict.py` にローカル合成featureとbenchmarkを与え、3銘柄のindexに対応した0〜1の予測CSVが生成された。別containerの起動と終了は実装したrunnerとSQLite attemptを通して確認した。実モデルやNumeraiへの提出は未実施。

追記（2026-12-05）：上記は当時の結果。以後、実データで作成した固定候補と package の由来を結び付けた（詳細は `isolated-package-binding.md`）。実提出は未実施。Live Monitor の読み取り実装と実アカウントでの空の提出状態の検証については `live-monitor.md` を参照。

`deployment.ledger.DeploymentLedger` はpass済みと記録された候補のみ要求登録を許し、同一モデル枠・roundの同時要求と送信権の重複取得を拒否する。送信結果不明のまま自動再送せず、遠隔IDと観測を後から保存できる。候補とpackageの実体照合は照合付き台帳で試験済み。OS境界、実送信の認可、遠隔終端状態の実測は残っている。[実候補とpackageの来歴](isolated-package-binding.md)

送信要求の登録時とclaim時には、保存済みreceiptの存在・hash・候補・cohort・判定を照合し、固定policyによる判定を再計算する。欠損や破損は拒否する。ただし同じDBへの書き換え権限がある相手に対する認証や隔離ではない。

## インターフェースと依存

`numerapi==3.1.1` を使用する。取得済みSDKの `submission_ids(model_id)`、`model_upload(file_path, tournament, model_id, data_version, docker_image)`、`diagnostics(model_id, diagnostics_id)` の署名を確認した。返却値と状態の意味は実schemaで個別に検証する。

変更記録（2026-12-05）: 読み取りschemaと対象モデル枠の実応答、SDKのupload実装の制限を記録した。

変更記録（2026-12-05）: 状態を推測せずに返す読み取りadapterと空の実応答確認を記録した。

変更記録（2026-12-05）: 送信要求の重複防止とunknown状態の合成試験を記録した。

変更記録（2026-12-05）: APIの実runtime tagと同じ公式commitから作った環境で、合成pickleの公式predict.py実行を検証した。

変更記録（2026-12-05）: 公式predict.pyの実行を隔離runnerとattempt台帳に接続して試験した。
