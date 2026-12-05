# 実データで学習した baseline を将来評価用に固定する

この計画は PLANS.md に従って更新する。

## 目的

すでに実データの技術試験で作った baseline を、将来の未成熟ラベルが確定する前に再利用できる候補として識別する。新たな学習・提出は行わず、元の学習入力、実行記録、モデル、特徴量の順序を照合して７部品を固定する。この操作は性能や昇格を証明しない。

## Progress

- [x] (2026-12-05) 元の実データ学習 job の設定 fingerprint、出力モデルのハッシュ、登録済み artifact を再学習せず照合した。
- [x] (2026-12-05) 元の成果物から候補を作り、構成と学習の記録を固定した。
- [x] (2026-12-05) 再実行時に同じ候補を返し、別コピーで入力を改変すると拒否することを確認した。
- [x] (2026-12-05) 固定候補を同じ Python・ライブラリ版の隔離環境でパッケージ化し、過去の live 入力で予測再現を確認した。

## Surprises & Discoveries

元の job は 2003-01-03〜2004-03-19 の train 部分と 2026-12-03 の live 特徴量を読んでいる。保存済み worker と baseline のコードでは、学習は train の特徴量と成熟済み target だけを使い、live は予測に使う。ただし live round が開いてから実行したため、当時の提出再現でも将来成績でもない。現在取得した過去データが過去の各時点に公開されていた証拠もない。

## Decision Log

- 判断: 既存モデルの hash と元 job の記録を確認し、新しい候補にはモデル、前処理、特徴量、推論コード、依存関係、中立化、アンサンブルの実体を保存する。理由: ハッシュの自己申告だけを候補にしないため。日付: 2026-12-05、Codex。
- 判断: 作成時刻より前の live 予測を正式な将来評価や提出として扱わない。理由: round 開始後の技術試験だったため。日付: 2026-12-05、Codex。

## Outcomes & Retrospective

2026-12-04 23:30:58 UTC に、候補 ID `0007c45ec542957da7d5073ea0e805e996286f58581b57378f7dee83e6bb0fae` を固定した。元の 200,395 行の snapshot から作り直した training 入力が保存された job 入力と完全一致し、job fingerprint と出力モデルの SHA-256 も一致した。対象は100数値特徴量、target は `target_jupiter_60`。この候補には正式な未露出 Holdout、独立review、将来成績の証拠がなく、提出の承認もない。

## Context and Orientation

`runs/real-live-1413-20261205-v3/registry.sqlite` は既存の試行、Docker job と成果物の hash を記録する。`orchestrator/container_runner.py` は終了済み job の条件 fingerprint を再照合し、再実行せず結果を返せる。`evaluation/candidate.py` は７つの Registry 成果物から候補 ID を作り、ファイルを再検証する。入力と出力は `runs/` に保存され Git には含まれない。

## Plan of Work

既存の train snapshot、features metadata、元モデルと訓練 report を各 Registry の hash と照合する。終了済み Docker job の入力 fingerprint と出力モデルも照合する。report に記録した順序とモデル内の feature 順序が一致することを確認し、現在の固定推論コードとパッケージ化コードの hash、Python と依存版、追加変換なしの設定を候補の７成果物として新しい Registry へ保存する。元試行 ID、入力 snapshot、image ID、元モデルと job の記録を候補 trial の定義に残す。既存結果と違う場合は上書きせず失敗する。

## Concrete Steps

リポジトリ直下で `.\.venv\Scripts\python.exe -m orchestrator.freeze_real_candidate runs/real-live-1413-20261205-v3 runs/real-frozen-baseline-20261205` を実行する。既存 Docker image の検査は必要だがコンテナは再起動しない。同じコマンドを再実行して同じ候補を返すことを確かめる。

新しい出力先で package と旧 live 入力の再現性を試すには `.\.venv\Scripts\python.exe -m orchestrator.real_candidate_package_probe runs/real-live-1413-20261205-v3 runs/real-frozen-baseline-20261205 runs/<new-output-name>` を使う。これはネットワークなしの package job と公式 predict.py job を各１回実行し、既存出力先は拒否する。

## Validation and Acceptance

候補 ID が７成果物の実体から計算され、元モデル、順序と依存バージョンが元の学習記録に一致する。元入力や保存済みファイルが変更されたら拒否し、新しい学習 job を開始しない。結果は実データで学習した技術 baseline にすぎず、将来の live 成績、独立 Holdout、提出やモデル昇格を意味しない。

## Idempotence and Recovery

出力は新しい固定ディレクトリ内に作る。同じ内容の再実行は同じ候補を返し、異なる内容の既存ファイルや trial 定義は拒否する。途中失敗した場合は同じ hash のファイルだけ再利用し、上書きしない。SQLite 作成直後で trial 登録前に停止した場合は既存 DB の所有を証明できないため、新しい出力ディレクトリを使う。Git と Numerai のリモート状態は変更しない。

## Artifacts and Notes

候補の Registry と７部品は `runs/real-frozen-baseline-20261205/` に保存した。初回の検証では source job fingerprint の手入力を誤って拒否されたが、実際の保存値を再確認して修正し、出力ディレクトリが作られていなかったことを確認した後に実行した。元の Registry を読み取り専用で扱い、改変した別コピーを拒否する実データ統合テストは成功した。元 DB のハッシュが変わらず、再実行では同じ候補 ID を返し、学習 job は再起動していない。

固定候補から Python 3.13・LightGBM 4.5.0 のネットワークなし環境で package を生成し、公式 predict.py と同じローカル環境で過去 live 入力を推論した。独立した３回とも package の SHA-256 は `b28b63dc03a5fb836f2b1a6cfdb7e8c3df7d007026f43159026f331b8edc2f81`、7,026 銘柄の予測の SHA-256 は `e698c3b7330b1c2e4016c7229a3759ee3fea52b8bbbdbab6582d5b18aca72af5` で、元の技術試験とも一致した。結果は `runs/real-candidate-package-20261205/`、`runs/real-candidate-package-20261205-v2/`、`runs/real-candidate-package-20261205-v3/` に記録した。３回目は事前に２ job・240 秒を予算台帳に予約し、実測できない wall-clock は不明のまま予約を保持した。同じ出力先への二重起動を拒否するテストも成功した。これらのローカル Docker イメージは公式環境の定義から構築したもので、Numerai が配布した完成 image と bit 単位で一致すると主張しない。その後、保存済み job を再照合して package を候補台帳に結び付けたが、昇格や送信はしていない。

## Interfaces and Dependencies

既存の Registry、CandidateFiles、Docker runner、LightGBM、Parquet metadata と標準ライブラリを使う。候補の評価には別途、未露出データ・時点整合性・独立review・保護境界が必要であり、実装済み提出台帳は未検証の review を拒否する。

2026-12-05 更新: 保存済み入力の実体と job fingerprint を照合し、実データ baseline の候補 ID、再実行と改変拒否の結果を記録した。

2026-12-05 追加計画: 固定した７部品を Docker の読み取り専用入力に移し、候補 ID・モデル・feature・依存バージョンを再検証して予測関数を作る。別の公式 predict.py 環境で 2026-12-03 の取得済み live 特徴量を使い、以前の技術試験で保存した予測と銘柄・日付・値を照合する。ネットワークとラベルを両 job に渡さず、job と出力の hash を別の試験台帳に残す。これは提出や未露出データでの性能評価ではなく、作成されたパッケージを本番提出用の来歴証拠に自動登録しない。

2026-12-05 実行追記: 上記の３回の package・推論と、出力先の再使用を拒否する試験が成功した。２回目以降は出力の種類と通常ファイルであることも確認し、３回目は予算台帳への予約も記録した。

2026-12-05 検証追記: Docker・公式推論・Windows 分離・実データの試験を含む全 99 テストは `Ran 99 tests in 74.804s`、`OK`。package report のモデル hash、欠損方針、特徴量順序と runtime も、実際の report と改変した入力で検証した。SDK 終了時に未閉鎖ストリームの ResourceWarning が２件出た。未知の wall-clock は確定値に置き換えていない。

2026-12-05 来歴追記: 保存済み job の入力・固定コード・image・出力を照合し、実候補の Registry に package の実体と来歴を結び付けた。詳細は `.agent/isolated-package-binding.md`。未検証 review による提出停止は変わらない。

2026-12-05 レビュー追記: 新規の独立 session が実候補の非保護メタ情報を確認し、時点整合性、Holdout 独立性と性能証拠が不足するため `insufficient` と判定した。詳細は `.agent/real-candidate-review.md`。これは限定的な資料レビューであり、提出停止は維持している。
