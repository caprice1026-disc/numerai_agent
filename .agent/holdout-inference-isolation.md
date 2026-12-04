# Holdout の特徴量専用推論を分離して試す

この計画は PLANS.md に従って更新する。

## 目的

評価用ラベルとモデルの推論を同じ処理で扱う現状を改善する。合成データの候補と基準モデルに特徴量だけを渡す Docker job を実行し、採点側で予測と正解を照合する。研究者と保護データの OS 権限分離までは、この試作だけでは証明しない。

## Progress

- [x] (2026-12-05) 既存の HoldoutScoring が推論と採点を同じプロセスで実行しており、設計と一致しないことを確認した。
- [x] (2026-12-05) 入力から target を取り除いた隔離推論 worker と、固定 scorer に戻す試験経路を実装した。
- [x] (2026-12-05) Docker を使い、正解ラベルを渡さないことと予測・採点が一致することを合成データで検証した。
- [x] (2026-12-05) 通常テストは 92 件中 82 件成功、10 件は環境指定なしで省略された。本番利用上の残る制約を確認した。
- [x] (2026-12-05) 特徴量専用推論を照会台帳の採点結果と証拠へ接続し、既存の同一プロセス版と明確に区別した。
- [x] (2026-12-05) 台帳を通した隔離推論と採点を合成データ・Docker で検証し、全 93 統合テストが成功した。
- [x] (2026-12-05) 推論完了後の checkpoint 保存より後に起きた記録中断を、固定された既存入力と出力の照合によって再起動なしで復旧した。checkpoint のない中断は手動照合を要求する。

## Surprises & Discoveries

ローカルの numerai-toy-runner:local イメージは Python 3.13.18、LightGBM 4.5.0、cloudpickle 3.1.2、pandas 2.3.3、pyarrow 18.1.0 を備える。ホストの Python と異なるため、同じ Python minor version を要求する候補はイメージ内で実行する必要がある。

## Decision Log

- 判断: 正解列を削除した入力だけをネットワークなしの Docker コンテナへ渡し、正解を読む scorer をホスト側に置く。理由: モデル推論側がラベルを直接読まない設計を実際に試すため。日付: 2026-12-05、Codex。
- 判断: 台帳に接続しても、本番提出可能とみなさない。理由: ホストと研究者の権限分離、独立レビュー、保護情報の流出経路は未証明のため。日付: 2026-12-05、Codex。
- 判断: 最初の推論開始を SQLite で一度だけ予約し、完了した予測のハッシュを採点より前に記録する。理由: 並行再開による二重起動と、記録がない出力の誤認を防ぐため。日付: 2026-12-05、Codex。

## Outcomes & Retrospective

合成モデル２つと 80 銘柄の合成データで、コンテナへの Parquet に日付・銘柄・指定した２特徴量のみが含まれ、target と別の秘密文字列が入力に含まれないことを確認した。候補と基準の予測をコンテナ外の固定 scorer に渡し、差が 0.1 を上回り、予測を一行欠くと拒否された。これは合成データの動作試験であり、将来成績を示さない。新しい IsolatedHoldoutScoring はこの結果を照会台帳に接続し、画像とコードを事前固定し、提出台帳は分離採点の証拠を検証する。ただし worker の入力ファイル、結果、registry はホストと同じ OS 権限にあり、研究者からの保護は証明していない。独立レビューも未検証であり、提出は拒否する。

## Context and Orientation

orchestrator/container_runner.py の execute は immutable なローカル Docker image ID、読み取り専用入力、出力、CPU、メモリ、時間制限を受け取り、ネットワークなしでコンテナを実行する。evaluation/scorer.py は予測と target の日付・銘柄キーを照合し、公式 Numerai Corr を計算する。deployment/predict.py は LightGBM モデルと feature 順序を固定する。evaluation/holdout_scoring.py は現在、同一プロセスで推論しており保護境界ではない。

## Plan of Work

隔離 worker を新設し、特徴量だけの Parquet、候補・基準の LightGBM モデル、固定された推論コードと JSON 設定を受け取り、予測だけを出力する。親側は target 列と feature 列を明確に分離し、worker の input directory に target の名前や値を含めない。既存の container_runner.execute を再利用し、別の scorer が worker の出力と正解を照合する。合成モデルを使う統合テストで入力列を確認し、正しい結果と故障時の拒否を確かめる。結果は IsolatedHoldoutScoring から台帳に接続するが、未検証の独立レビューにより本番提出は拒否する。

## Concrete Steps

リポジトリルートで次を実行する。Docker と明示的なローカル image ID が必要である。

    $env:NUMERAI_TEST_HOSTED='1'; .\.venv\Scripts\python.exe -m unittest discover -s tests -p test_holdout_isolation.py -v

通常のテストは次で実行する。

    .\.venv\Scripts\python.exe -m unittest discover -s tests

## Validation and Acceptance

Docker コンテナに渡す Parquet の列は date、numerai_ticker、明示された feature だけで、target や不要な列がない。候補と基準の予測は入力と同じキーを持ち、固定 scorer が正解と照合して finite な指標を返す。target 列混入、不正な特徴量、予測の欠損・改変を拒否する。出力や結果を実際の昇格に使うには、別途、保護情報の隔離と正当な未露出データを証明する必要がある。

## Idempotence and Recovery

試験ごとに新しい一時ディレクトリと Docker job 名を使用し、終了後は作成した job を削除する。既存の成果物を上書きしない。失敗した job は結果として記録し、自動で二重実行しない。予測を照合する checkpoint が保存済みなら既存 job を再起動せず採点証拠を復旧する。checkpoint がない場合、元出力を証明できないため自動処理を拒否し、既存の成果物と job の状態を手動で照合する。

## Artifacts and Notes

Docker 単体の統合テストは `Ran 1 test in 7.772s`、`OK`。台帳接続後は環境依存の試験を含む全テストで `Ran 93 tests in 66.898s`、`OK`。復旧処理の追加後は `Ran 96 tests in 68.655s`、`OK`。既存出力の保護を追加後、関連 Docker テストを再実行し `Ran 2 tests in 15.939s`、`OK`。SDK の終了時に未閉鎖ストリームの ResourceWarning が２件出た。使用したイメージはローカル immutable ID `sha256:2800bce042b00ae15272b321529d45b3c3ab12ebd16bdcca8c90da58fac6a057`。出力とコンテナはテストの一時ディレクトリで管理し、終了後に削除した。

## Interfaces and Dependencies

既存の container_runner、Registry、pandas、LightGBM、numerai-tools と Docker を使う。新しい worker は trusted な Python ソースとして入力に固定し、候補から提供された Python や pickle は実行しない。正解を持つ scorer も候補の Python や pickle を実行しない。

`orchestrator.holdout_inference.run(registry, trial_id, query_id, image_id, directory, data, candidate, baseline, features, missing_features, runtime)` は新規ディレクトリに特徴量のみを抽出し、Docker を一度起動する。二つのモデルは LightGBM のテキスト byte 列である。`IsolatedHoldoutScoring` は照会前に image を固定し、この出力を scorer と台帳へ渡す。旧 HoldoutScoring は同一プロセス版として残り、その証拠では提出台帳を通れない。

2026-12-05 更新: Docker 統合テストの結果と、昇格経路への未接続および OS 権限の限界を明記した。

2026-12-05 追加計画: 試験経路から昇格台帳へ接続する。最初の照会予約より前に image ID、worker、推論コードを固定し、凍結候補と基準モデルで作った予測の記録を結果に結び付ける。予測の内容とコード・image が変更された場合、照合を拒否する。既存の同一プロセス版は引き続き合成試作であり、独立レビューと OS 権限の境界が未完成なので提出は拒否する。候補の Python 実行時版は Docker 内で検証し、ホストのバージョンと違っても同一候補の推論ができるようにする。

2026-12-05 復旧計画: 推論が返った直後、予測と実行情報のハッシュを採点より先に checkpoint として保存する。その後、照会確定や予測登録の途中で停止しても、同一ディレクトリの入力が固定された byte 列と一致し、既存 checkpoint と予測のハッシュが一致する場合だけ既存 attempt を照合する。成功済み job は再起動しない。照会が確定済みで証拠が欠ける場合は、同じ予測から指標を再計算し、既存 receipt と完全一致したときだけ証拠を保存する。checkpoint 保存より前の中断は元出力のハッシュを証明できないため自動復旧せず、手動照合を要する。予期しないファイルや入力の改変、異なる結果、実行状態が不明な場合も拒否する。Docker 統合テストでは成功済み job の ID と出力を保持し、証拠を消して復旧と改変拒否を試す。

2026-12-05 検証追記: 推論開始前に既存の出力がある場合、未登録のファイルや他の場所へつながるリンクを上書きしないように拒否する。既存の入力ファイルも内容、リンク数と reparse point を検査してから再利用する。
