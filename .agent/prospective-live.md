# ラウンド受付中に固定候補の予測を保存する

この ExecPlan は `PLANS.md` に従い、進捗と検証結果を更新する。

## 目的

段階2・6・7に向け、実ラウンドの受付期間中に、固定候補が公開のライブ特徴量から出した予測を保存する。後から候補、ラウンド、入力、予測、記録時刻を照合できるようにする。対象モデルは過去データで作成した既存の技術 baseline とする。

## Progress

- [x] 公開 API でラウンド1413が受付中であることと既存の候補・パッケージ・Docker イメージを確認した。
- [x] 公開データと固定候補を使い、ラベルを含まない Docker 入力から予測を作った。
- [x] ローカル保存と再照合、締切・日付・銘柄の不一致、ラベル混入と記録ハッシュ不一致の拒否を検証した。
- [x] (2026-12-05) 固定候補を全特徴量と公式ベンチマークで再実行し、予測とローカルホスティング条件を検証した。

## Surprises & Discoveries

以前のラウンド1413の予測は技術試験だった。今回、現行ラウンドと受付・初回採点・解決予定を公開 API から取り、取得したファイルとの日付一致を検査できる。候補の固定はラウンド開始後である。

## Decision Log

- 日付は公開の `dataDatestamp` と照合する。対象ラベル列の存在と、配布された target 列がすべて null であることを確認する。
- 受付終了と初回採点の早い方を保存時刻の上限とし、推論前後に確認する。記録の作成時刻にはローカル UTC を使う。SHA-256 を追記したコミットについては、GitHub が記録する push 時刻を別途確認できる。
- 予測は登録済みパッケージを既存のネットワークなし Docker イメージで実行する。固定候補１件を対象とする。確定後の単日採点は [別工程](prospective-corr.md) で扱う。

## Outcomes & Retrospective

2026-12-05 05:00:38 UTC に、ラウンド1413（データ日2026-12-03、`target_jupiter_60`）の7,026銘柄について結果を保存した。公開 API の受付終了は同日12:00 UTC、初回採点予定は12月10日16:00 UTC、解決予定は2027年3月3日16:00 UTC。取得したすべての target 列は null で、Docker にはキーと固定特徴量だけを渡した。予測は以前の技術試験と同じハッシュだった。試行は正式な比較採点と別に保管する。

ローカル出力は `runs/live-before-close-1413/`。予測、Parquet、モデル、DB の実体は Git 管理外。保存した記録 `receipt.json` の SHA-256 は `f80195423aae414918a2fc116a151ca5dff6045d6191bd1a45d39166396386fe`。このハッシュだけを Git に記録し、後日の照合に使う。

保存先を直接再照合し、別の一時ディレクトリに移したコピーも読み取れた。コピー内の予測に改行を追加すると照合が失敗した。誤った記録の SHA-256 も拒否した。実データ・Docker・公開 API を含む回帰テストは119件成功、Windows MXC の任意テスト3件は省略した。

## 全特徴量と公式ベンチマークでの推論

2026-12-05 09:46:13 UTC に公開 API でラウンド1413を指定し、`v6.0/live_benchmark_models.parquet` を取得した。取得前後のラウンド情報が保存済みの受付記録と一致した。7,026銘柄の行インデックスと銘柄・日付の順序も、保存済みライブ特徴量と一致した。既存の試験は100特徴量とベンチマークのキーだけを Docker に渡していた。今回の再現試験ではラベルを除いた1,040特徴量すべてと公式ベンチマーク値 `lgbm_jupiter_60` を渡した。[Numerai v6.0 データ](https://numer.ai/data/v6.0)

公式ソースの `predict.py` を含む固定のローカル派生イメージ `sha256:cd0a387d41f255ac72ade636c3eef2989d53db45ee1f31b1dc319ea6ccf97eab` を使用した。イメージのスクリプトの SHA-256 は保存済み公式ソースと一致した。Docker から、1 CPU、メモリ上限3,999,997,952バイト、追加のスワップなし、ネットワークなし、読み取り専用ルートを読み戻した。実行UIDは65534で、インターフェースはループバックのみだった。実行上限は10分とし、実測はコンテナ全体で6.429801秒、cgroup のピークメモリは175,513,600バイトだった。推論プロセスの最大RSSは265,314,304バイトであり、cgroup の計測とは集計範囲が異なる。終了コードは0で、OOM は発生しなかった。すべての行を照合し、予測CSVの SHA-256 は受付中の保存結果 `e698c3b7330b1c2e4016c7229a3759ee3fea52b8bbbdbab6582d5b18aca72af5` と一致した。Numerai ホスト側の本番実行は未確認。[Numerai Predict の実行コード](https://github.com/numerai/numerai-predict/blob/e782c7dc92f0e7aaf41219f90d3a9d768df6c84b/predict.py)・[公式のホスティング条件](https://docs.numer.ai/numerai-tournament/submissions/model-uploads)

`runs/official-runtime-1413/` に測定用のスクリプト、公開ベンチマーク、試行台帳、検証結果を保存した。初回はカーネルがメモリ上限をページ単位に丸めたため、推論開始前の上限検査で停止した。失敗行を残し、4 GB 以下のページ境界を指定して別の試行として再実行した。`attempt-2/receipt.json` の SHA-256 は `35c4671d5cd9347fb45aac33dcbcf35d0ac0828a8abd8f2bfc97605505017e20`。公式ベンチマークファイルの SHA-256 は `54284a0653b0e45fac753a9a9b2069bb8e3cef5bfd4fa461824615dcd09d8fa4`。初回の予測記録と今回の測定記録はそれぞれ保持する。

## 手順と検証

リポジトリ直下で `python -m orchestrator.prospective_live run <open-round> runs/real-frozen-baseline-20261205 <candidate-id> <package-sha256> runs/<new-directory>` を実行する。候補IDとパッケージのハッシュは `isolated-package-binding.md` に記録済み。仮想環境、公開 Numerai API、既存 Docker イメージが必要。`python -m orchestrator.prospective_live verify runs/live-before-close-1413 --receipt-sha256 <sha256>` は登録済みファイルと完了記録を読み直す。ネットワークと Docker は再照合に不要。検証環境は `python -m unittest discover -s tests -p test_prospective_live.py -v` で確認する。

出力先は新規ディレクトリに限定する。試行を登録してから公開データを取得し、既存 runner の期限つき予約で推論する。失敗・中断から自動で再試行しない。正式な評価にはラベルの成熟、取得版の確定とキー照合、独立した保護境界が必要である。
