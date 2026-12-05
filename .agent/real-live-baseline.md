# 固定した実データでlive予測を作る

この計画は `PLANS.md` に従って更新する。

## 目的

現在利用可能な過去train部分snapshotで固定LightGBMを学習し、取得済みのラウンド1413のlive特徴量に予測を生成する。公式runtimeに近い固定Docker imageで実行し、キー・有限値・順位と成果物hashを確認する。過去時点のバックテストや提出、性能評価とは扱わない。

## 進捗

- [x] (2026-12-05) ラウンド別liveファイルのサイズ、更新時刻、異なる保存先を公式APIで確認した。
- [x] (2026-12-05) ラウンド1413 liveを取得し、7026行、対象ラベル列が全てnullであることをParquet metadataで確認した。
- [x] (2026-12-05) trainとliveのhash・feature順を固定して、networkなしの公式runtime派生imageで学習と予測を実行した。
- [x] (2026-12-05) 予測のキーと値、成果物と同じjobの再実行を検証した。
- [ ] controller障害中の実データjobの復旧を検証する。
- [ ] 実データの時点整合性とagentからのOS隔離、未露出Holdout、提出前の正式gateを確立する。

## 根拠と判断

NumerAPIの `dataset` は過去roundを指定してもtrain・validationについて現在の同じobjectを返し得る。2026-12-05に1380、1400、1413を指定して取得したv6 train・validationは各々同じobject pathとETag、更新時刻2026-12-04だった。round 1380の開始は2026-10-20、1400は2026-11-17であり、これだけでは当時のlabel公開を証明できない。一方liveは各roundでobjectが異なり、更新時刻も各roundの開始前だった。この観察は現在のAPI応答の検査であり、履歴保存全般を保証しない。

2026-12-05に[公式データ説明](https://docs.numer.ai/numerai-tournament/data)を再確認した。公式説明は特徴量を各時点で知られていた属性とし、v6の `target` を60営業日先の `target_jupiter_60` の別名としている。また未成熟の直近ラベルはnullとし、v6データの初回提供を2026-10-16としている。これは対象期間の解釈には役立つが、現在取得できる歴史ファイルの各値が過去の評価時点で実際に公開されていたことや、その後の改訂がなかったことの個別証拠にはならない。したがって、時点整合性の証明が必要な正式バックテストでは、取得済みの現在版だけから過去の公開時刻を補完しない。

ラウンド1413のliveは2026-12-03の特徴量、取得済みtrain部分は2003〜2004年。試行開始はround開始後であり、実績成績や当時の提出を再現したものではない。研究agentにデータを渡さない。実ラベルを推論側に渡さず、モデルの提出・stakeはしない。

## 実行手順と検証

取得済みtrain部分、features.json、liveのSHA-256、明示targetと100個の数値small特徴量、seed、runtime image IDを固定する。信頼側が入力を検証して学習targetとlive featureのみを分離し、既存runnerへ保存済みattemptで渡す。出力はmodelと順位予測。live対象キーと出力の完全一致、有限かつ0〜1の予測を検査し、Registryのhash付きartifactを保存する。再実行で同じjobを再起動しない。

## 再開・制限

jobの状態が不明なときは既存runnerの規則で照合し、無断で再送しない。bind mountのhost側書換え防止、agentとHoldoutの分離は未実装。label公開時刻や性能を推測しない。runtime imageは公式Dockerfileを元に構築したlocal imageで、公開済み公式imageとbit単位で同一ではない。

## 結果

train部分200395行と数値small 100列で学習し、ラウンド1413 liveの7026銘柄に順位予測を作成した。Python 3.13、LightGBM 4.5.0、cloudpickle 3.1.2を用い、公式 `predict.py` が返した日付・銘柄と順位はローカル推論と一致した。初回は学習・予測に約5.65秒、プロセス全体のpeak memory約758 MBだった。

独立した2回の実行でモデル、package、予測CSVのSHA-256はそれぞれ `40857dd77a7aaed9762df359f691cf3fab3b99ffa02142271ae0560407c4582d`、`b28b63dc03a5fb836f2b1a6cfdb7e8c3df7d007026f43159026f331b8edc2f81`、`e698c3b7330b1c2e4016c7229a3759ee3fea52b8bbbdbab6582d5b18aca72af5` と一致した。実行時間を含むreportは一致を要求しない。完了済みrunの再実行は保存したartifact hashを検証し、Docker jobを再起動しなかった。誤ったimage IDでの再実行は試行定義不一致として拒否された。

`python -m orchestrator.real_live_probe <出力先> <学習用派生image ID> <公式Dockerfileから構築した推論image ID>` で実行できる。固定された入力snapshotがGit外の `data/metadata/` に必要。これは提出実績でも、性能評価でもない。
