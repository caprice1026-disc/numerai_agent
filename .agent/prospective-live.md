# ラウンド受付中に固定候補の予測を保存する

この ExecPlan は `PLANS.md` に従い、進捗と検証結果を更新する。

## 目的

段階2・6・7に向け、実ラウンドの受付期間中に、固定候補が公開のライブ特徴量から出した予測を保存する。後から候補、ラウンド、入力、予測、記録時刻を照合できるようにする。対象モデルは過去データで作成した既存の技術 baseline とする。

## Progress

- [x] 公開 API でラウンド1413が受付中であることと既存の候補・パッケージ・Docker イメージを確認した。
- [x] 公開データと固定候補を使い、ラベルを含まない Docker 入力から予測を作った。
- [x] ローカル保存と再照合、締切・日付・銘柄の不一致、ラベル混入と記録ハッシュ不一致の拒否を検証した。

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

## 手順と検証

リポジトリ直下で `python -m orchestrator.prospective_live run <open-round> runs/real-frozen-baseline-20261205 <candidate-id> <package-sha256> runs/<new-directory>` を実行する。候補IDとパッケージのハッシュは `isolated-package-binding.md` に記録済み。仮想環境、公開 Numerai API、既存 Docker イメージが必要。`python -m orchestrator.prospective_live verify runs/live-before-close-1413 --receipt-sha256 <sha256>` は登録済みファイルと完了記録を読み直す。ネットワークと Docker は再照合に不要。検証環境は `python -m unittest discover -s tests -p test_prospective_live.py -v` で確認する。

出力先は新規ディレクトリに限定する。試行を登録してから公開データを取得し、既存 runner の期限つき予約で推論する。失敗・中断から自動で再試行しない。正式な評価にはラベルの成熟、取得版の確定とキー照合、独立した保護境界が必要である。
