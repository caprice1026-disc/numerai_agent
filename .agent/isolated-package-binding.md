# 隔離環境で作成した実候補パッケージを台帳に結び付ける

この計画は PLANS.md に従って更新する。

## 目的

実データで学習した候補は Docker 内で Python 3.13 の予測関数を生成できたが、そのパッケージは候補の提出台帳に登録されていない。保存された job の固定入力、実行条件、出力を再照合したうえで候補 ID とパッケージの実体を結び付ける。これだけで Holdout 合格、独立 review、Numerai への送信を許可しない。

## Progress

- [x] (2026-12-05) 現在の CandidatePackages と実候補の package job および成果物を確認した。
- [x] (2026-12-05) 隔離 job の入力、固定コード、image、出力と台帳を再照合する処理を実装した。
- [x] (2026-12-05) 再照合済みのパッケージを候補台帳へ冪等に結び付け、取得時にも再照合するようにした。
- [x] (2026-12-05) 合成の改変・証拠欠落・未完了 job の拒否と、実候補での再照合を確認した。全 102 統合テストと、その後の追加ケースを含む関連３テストが成功した。

## Surprises & Discoveries

ホストは Python 3.10 だが、対象 package は Python 3.13・LightGBM 4.5.0・cloudpickle 3.1.2 で生成する必要がある。既存の `CandidatePackages.build` は実行中の Python と候補の依存版が一致しないと拒否する。保存済みの Docker job では read-only の候補部品と固定 worker を使用し、2026-12-03 の live 入力で旧予測と一致した。

## Decision Log

- 判断: ハッシュだけを登録せず、保存された Docker job の入力と spec fingerprint、固定 worker、候補の全７部品、package report、実体を検証する。理由: 別のモデルや恣意的に作ったパッケージを候補へ誤って紐付けないため。日付: 2026-12-05、Codex。
- 判断: job 台帳は読み取り専用かつ snapshot transaction で開き、成功済み attempt だけ照合する。理由: 結合処理によって既存の job を再起動・変更しないため。日付: 2026-12-05、Codex。
- 判断: 登録後の提出前照合でも元の入力・job・パッケージを再検査する。理由: 後からのファイル欠損・書換えを検出するため。日付: 2026-12-05、Codex。
- 判断: 新しい origin 表で local build と隔離 job の由来を明示し、旧表だけの package や隔離 job の証拠が欠けた package は拒否する。理由: 証拠表が欠けたときに local build と誤認しないため。旧 local package は同じ runtime と入力で改めて build して再登録する。日付: 2026-12-05、Codex。
- 判断: 同一 OS 権限で両 SQLite とファイルを書き換えられる相手への署名や隔離として扱わない。理由: ローカルの hash はその権限の代替にならないため。日付: 2026-12-05、Codex。

## Outcomes & Retrospective

実候補 `0007c45ec542957da7d5073ea0e805e996286f58581b57378f7dee83e6bb0fae` と package `b28b63dc03a5fb836f2b1a6cfdb7e8c3df7d007026f43159026f331b8edc2f81` を候補 Registry に結び付けた。元 job の spec は `ab4f066c7c3b8923ec403982eab89daf6c5400d4d6ecaf3c73d87f068491d43b`。同じ登録の再実行と、提出台帳が使う transaction 内での来歴検証が成功し、元の job 台帳の hash と attempt は変化しなかった。異なる worker・モデル・report、欠落した origin/probe 証拠、未完了 job は拒否された。これはローカルな来歴照合であり、実 Holdout の独立性、正当な未来時点、review の承認を証明しない。提出は停止したままで、Numerai への送信は行っていない。

## Context and Orientation

`evaluation/candidate.py` の CandidateFiles は候補の７成果物を再読込し、各 SHA-256 と候補 ID を検証する。`deployment/provenance.py` の CandidatePackages は候補と提出 package の対応を SQLite に保存し、実ファイルを再検証する。`orchestrator/real_candidate_package_probe.py` は固定 worker を `package-input/` に入れ、公式実行環境から構築したローカル image で予測関数を生成した。job の `spec_sha256` は image、read-only 入力、出力先、コマンドと資源制限を結び付ける。`orchestrator/container_runner.py` は成功済み job について、現在の入力から fingerprint を再計算し、同じ値のときだけ保存結果を返す。一般に hash は内容を照合できる値で、ファイルや DB を書き換えられる権限の相手からの署名ではない。

## Plan of Work

新しい `deployment/probe_binding.py` に、対象候補の全 component bytes と固定 worker、設定、使用した Python source が保存済み job 入力と完全一致するか検証する処理を作る。job 台帳を読み取り専用で開き、対象 trial と成功済み package attempt の ID、image、status、output、report を確かめ、既存の container runner を使って job の fingerprint を再計算する。保存済み package の実体・モデル hash・特徴量・欠損方針・runtime と report の整合を検査する。相手の job は起動しない。

同じモジュールで、検証済みの package を候補 Registry の `submission_package` artifact として登録し、CandidatePackages の対応表と新しい証拠表を同じ transaction で登録する。既に同じ内容があればそのまま返し、異なる対応や未完了の job は拒否する。`CandidatePackages.verify` は証拠表のある package について元の job と入力を再照合する。元の単一環境の build は互換性を維持する。提出台帳の独立 review 拒否は解除しない。

## Concrete Steps

リポジトリルートで `.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_probe_binding.py -v` を実行する。実候補の照合ではローカル Docker image と `runs/real-candidate-package-20261205-v3/`、`runs/real-frozen-baseline-20261205/` が必要となる。実候補を結び付けた後、同じ操作を繰り返しても新しい job が始まらず同じ package が返ることを確認する。

実候補の照合を含める場合は PowerShell で `$env:NUMERAI_TEST_REAL='1'; .\.venv\Scripts\python.exe -m unittest discover -s tests -p test_probe_binding.py -v` を実行する。既存のローカル image が失われた場合は再照合を拒否するため、同じ immutable image を復元する必要がある。

## Validation and Acceptance

成功済み job の候補部品、worker、実行 fingerprint、report と package が一致する場合のみ登録を認める。worker やモデルのコピーを変えた入力、他候補、未知または失敗済み job、異なる package は拒否する。登録後のファイル変更も提出前照合で拒否する。実候補の未露出 Holdout と独立 review は引き続き未完成であり、準備と送信は実行しない。

## Idempotence and Recovery

source の job と artifact は読み取り専用で検査し、再起動しない。候補 Registry への artifact 登録が済み、対応表の登録前に停止した場合は、同じ ID・ファイル・内容に限り再開できる。新しい表は追加のみで旧記録を消さない。ファイルの移動・削除はしない。

## Artifacts and Notes

候補台帳は `runs/real-frozen-baseline-20261205/registry.sqlite`、元の job 台帳は `runs/real-candidate-package-20261205-v3/registry.sqlite` にある。全環境の試験は `Ran 102 tests in 75.331s`、`OK`。SDK の終了時に未閉鎖ストリームの ResourceWarning が２件出た。その後追加した未完了 job を再起動しない試験を含む関連３テストも `OK`。

## Interfaces and Dependencies

Python 標準ライブラリ、既存の Registry、CandidateFiles、CandidatePackages、Docker runner を使用する。`deployment.probe_binding.bind(registry, candidate_id, probe_directory, artifact_id, trial_id)` は照合後に package SHA-256 を返す。`CandidatePackages.verify(candidate_id, package_sha256, registry)` は関連する隔離 job 証拠がある場合に再照合する。ローカル image は運用者が信頼する明示固定値で、Numerai 配布 image と bit 一致すると主張しない。

2026-12-05 更新: 実候補への結合、transaction 内の再照合、欠損と改変の拒否、既存 job を起動しない検査を実行した。由来のない旧 package は以前の runtime で作り直してから登録する。
