# 確定済みラウンドの保存予測を同じ銘柄集合で採点する

この ExecPlan は `PLANS.md` に従って更新する。

## 目的

受付中に保存した予測について、公開 API でラウンドの確定を確認した後に、指定日と銘柄の全組を検証用ラベルと突き合わせ、ローカルで Numerai CORR を計算する。ラウンド1413のように公開結果の成熟を待つ間に、採点の入力契約と拒否条件を確定できる。

## Progress

- [x] ラウンド1413が未確定であることと、公開データ一覧に v6.0 validation があることを確認した。
- [x] 確定状態、同一ラウンド、固定済み予測、ラベルを照合する処理を実装した。
- [x] 合成データによる採点と、実ラウンドの確定前にラベルを読み込まないことを検証した。

## Surprises & Discoveries

公式のデータ説明は、最近の validation 日付には未成熟の null が含まれることを明記している。履歴データにライブの銘柄集合がすべて含まれることは現時点では確認できない。従ってラウンドが確定しても、入力に欠損・不足・追加があれば採点できない。[Numerai Data](https://docs.numer.ai/numerai-tournament/data)

1413 のデータ日は木曜日（2026-12-03）。Unity を共有する Signals では履歴 validation が金曜基準の週次である。Classic v6 が1413の対象日を配布するかは未確認であり、近い日付への置き換えを行うと将来観測の意味が変わる。[Unity の発表](https://forum.numer.ai/t/the-unity-data-release/8367) · [Signals の採点仕様](https://docs.numer.ai/numerai-signals/scoring)

## Decision Log

- 受付中に固定した receipt の記録ハッシュを別の信頼できる記録から指定する。ラベルは信頼側が用意した対象日だけの validation の Parquet を受け取る。ハッシュはファイルの一致を検査する。取得元の正しさと公開日時は管理者が裏付けを残す。
- API が同一ラウンドを確定済みと報告し、現時刻が保存時と再観測時の解決予定を両方過ぎるまでラベルを開かない。
- 凍結した予測のすべての日付と銘柄を採点する。不一致やnullを黙って除外しない。現在の評価器を変更せず `numerai-tools==0.4.3` の CORR を使用する。

## Outcomes & Retrospective

合成ラベルでは、順不同の入力から全銘柄を照合して CORR 1.0 を得た。未確定、違う日付・銘柄、欠損、ハッシュ不一致、既存スコアの上書きが拒否されることを確認した。実ラウンド1413では、公開 API の `resolvedGeneral=false` を確認し、未取得のラベルを指定しても、ラベルへのアクセスと結果の作成に先立って停止した。既存の受付中記録は同じハッシュで再照合できた。関連テスト6件を含む回帰テスト122件が成功し、Windows MXC の任意テスト3件は省略した。

## 作業手順

`orchestrator/prospective_corr.py` は既存の `prospective_live.verify` で受付中の記録と予測を検証し、公開 API のラウンド ID、番号、データ日、target、確定フラグ、解決予定を照合する。ラベルの入力は `date`、`numerai_ticker`、`data_type`、固定 target の４列だけの Parquet とする。対象日から stock を選別せず、`data_type == "validation"` の該当日をそのまま射影する。null・欠損・追加・重複・無効値を拒否し、両方のキーを整列して単一日の CORR を計算する。対象はローカルの観測値で、Numerai の公式ライブスコアや NCORR、公開される報酬とは異なる。[Numerai Scoring](https://docs.numer.ai/numerai-tournament/scoring/)

リポジトリ直下で、`python -m orchestrator.prospective_corr <capture-directory> <receipt-sha256> <labels.parquet> <labels-sha256>` を実行する。出力は capture 中の `observed-corr.json` に新規作成する。実データでの取得操作は、確定後に実行境界を管理する担当者が行い、対象 Parquet と取得元を Git 外に保存する。合成試験は `python -m unittest discover -s tests -p test_prospective_corr.py -v` で実行する。

ラベルの投影には、確定後に取得した信頼できる `v6.0/validation.parquet` を使い、Parquet の `date` 型を確認して対象日と `data_type=validation` でフィルタする。保存時に index 列を含めない。対象日の行やラベルを取り除かず、取得元、取得時刻、元ファイルの SHA-256 と投影後の SHA-256 を別々に記録する。投影の上限は16 MiB。

## 検証と復旧

独立に記録された receipt の SHA-256、確定した公開メタデータ、target と銘柄集合、labels のハッシュがそろう場合だけ結果を出す。確定前や schema 不一致では結果ファイルを作らない。成功済みの結果を上書きしない。失敗した書込みが途中ファイルを残した場合は状態を確認してから復旧する。
