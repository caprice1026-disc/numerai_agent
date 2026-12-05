# 確認課題を開かずにメタ研究を登録する

この ExecPlan は `PLANS.md` に従って更新する。

## 目的

研究方法の候補を比較する段階8では、選択に使った課題への適応を、未使用の確認課題で確かめる。評価者が保管する確認課題の本文と採点キーを、選択前の登録担当者に渡さずに比較を始められるようにする。評価者は、課題IDと内容を固定するハッシュ、比較条件との対応を記載した登録資料に署名する。登録担当者はその資料と選択課題で研究IDを発行する。

## Progress

- [x] (2026-12-05 09:38Z) 選択・確認の既存の登録経路と、確認ファイルを読み込む前に検査する条件を確認した。
- [x] (2026-12-05 09:42Z) 評価側での登録資料の生成、署名検証、既存の課題台帳への登録を実装した。
- [x] (2026-12-05 09:42Z) 確認パックなしでの登録、改変や不正署名の拒否、許可された確認でのパック照合を合成課題で検証した。
- [ ] 実際の独立評価者が管理する未使用課題と隔離環境で、正式な選択・確認を実施する。

## Surprises & Discoveries

既存の `confirm` は、台帳が選択結果の署名、最低正答差、未予約、未露出を検査してから確認パックを読む。一方、従来の `register` は確認パックを先に読んでいる。台帳が登録時に必要とする内容は、課題ごとのID、入力・元資料・採点規則のハッシュである。この形式を利用すれば、登録担当者は確認パックを入手せずに研究IDを固定できる。

## Decision Log

2026-12-05。確認パックから作る登録資料には、課題IDと既存の `input_sha256`、`source_sha256`、`rubric_sha256` および当該比較への対応を載せる。評価者は `numerai-meta-confirmation-commitment` の署名用途を使う。署名が裏づけるのは、評価者がその比較向けに当該ハッシュを固定した事実である。課題の意味上の独立性や過去に別経路で閲覧されていないことは、評価者が資料の履歴とアクセス境界から確認する。

共有される課題IDには、課題や元資料の内容が推測できない識別子を使う。パックと秘密鍵を置くファイルシステムの権限は評価担当者が管理する。

登録資料の署名と、比較実施後に選択結果へ付ける署名は別の判断を扱う。確認パックを読めるのは、後者の署名と既存の開示条件がそろった場合に限る。既存の確認パックを直接渡す登録方法も、従来の利用者のために維持する。

## Outcomes & Retrospective

一時鍵を使う CLI 試験では、`prepare-confirmation` が台帳を作成せずに署名用ファイルを生成した。確認パックを準備時のパスから移動し、署名付き登録資料で `register` を実行すると、64文字の研究IDが返った。既定のテストは250件中221件が成功し、29件が対象外だった。

隔離を有効にした `test_meta_confirmation_run.py` は97.177秒で３件すべて成功した。模擬応答を使って選択と確認で計８件を観測し、承認後の確認パックの読み込みは１回だった。署名済みの比較結果を再照合した。正式比較には、確認パックを管理する独立評価者、実行境界の運用確認、未使用課題の供給、本番接続での実行と使用量の照合が必要である。モデル昇格用 Holdout の権限設定と実データ検証は、別の運用として進める。

## Context and Orientation

`meta_research/selection_run.py` は、二つの研究手順の選択と確認を実行するコマンドである。パックは課題 `cases` と、IDごとの正解とソルトを含む `answers` からなる。ソルトは短い選択肢だけから採点キーを推測されにくくするために採点規則へ含める値である。`meta_research/suite_ledger.py` は、課題のハッシュ、既知の露出、比較条件、段階別の予約と結果を保存する。モデル用 Holdout の SHA-256 は、同じ入力または元資料の流用を検査するために渡す。モデル用 Holdout のファイルを登録担当者へ転送する必要はない。

`meta_research/evaluator_attestation.py` は、既に登録された評価者の鍵を使って選択結果の署名を検証する。確認の既存の開示条件と、開示後に隔離環境へ課題を渡す実装は [確認ランナー](meta-confirmation-run.md) に記録されている。

実行コードのハッシュは既存の比較条件に含まれる。異なるコード版を使うと、現行版に合う実行条件の取得と新しい研究登録が必要になる場合がある。過去の研究IDと露出履歴はそのまま保管し、新しい登録の未露出検査に使う。従来の確認パック直接登録の例は、確認パックを扱う権限を持つ担当者向けに残す。[最初の選択ランナー](meta-suite-selection-run.md)・[開始入力の固定](meta-initial-input.md)・[課題台帳](meta-suite-ledger.md)

## Plan of Work

`meta_research/selection_run.py` に `prepare-confirmation` を追加する。評価側で選択・確認パックと比較条件、評価設定を読み、従来のパック検証で課題と採点キーの対応を検査する。確認パックの本文、選択肢の正解、ソルトを登録資料に含めない。出力は署名対象の登録資料だけにし、台帳のファイルを開かない。

`register` に `--confirmation-signature` を追加する。指定時は二番目のパスを登録資料として扱い、`--evaluation` で指定した評価者公開鍵と専用の署名用途で署名を検証する。登録時の選択課題、比較条件、評価設定、モデル用 Holdout の識別と一致することを確かめる。`meta_research/suite_ledger.py` の既存の照合と登録を使い、入力や元資料の重複、登録時点までの露出、比較予算を確認して研究IDを保存する。従来の確認パック直接登録も回帰試験に含める。

確認を開始する段階では、既存の `reserve_confirmation` が開示条件を検証してから評価側の確認パックを読む。登録したハッシュと読み込んだケースが一致して初めて、確認の予約と露出記録を確定する。選択後にパックを差し替えた場合は拒否する。

## Concrete Steps

準備と登録の CLI は一時鍵と合成課題で検証した。リポジトリルートで仮想環境を使う。評価側で、既存の手順に従い `context.json`、`selection.json`、`confirmation.json` と `evaluation.json` を用意する。以下の `$modelHoldoutSha256` は事前に固定したモデル用 Holdout の SHA-256 とし、`evaluator.key` は評価者の秘密鍵を置いた評価側のパスに置き換える。署名対象の出力には新しいファイル名を指定する。

    .\.venv\Scripts\python.exe -X utf8 -B -m meta_research.selection_run study.sqlite context.json prepare-confirmation selection.json confirmation.json $modelHoldoutSha256 evaluation.json confirmation-commitment.json
    ssh-keygen -Y sign -n numerai-meta-confirmation-commitment -f evaluator.key confirmation-commitment.json

登録担当者に渡すのは選択パック、比較条件と評価設定、登録資料 `confirmation-commitment.json`、その署名 `confirmation-commitment.json.sig` である。以下のコマンドは研究IDを出力する。確認パックと秘密鍵は評価側で保管する。

    .\.venv\Scripts\python.exe -X utf8 -B -m meta_research.selection_run study.sqlite context.json register selection.json confirmation-commitment.json $modelHoldoutSha256 --evaluation evaluation.json --confirmation-signature confirmation-commitment.json.sig

選択の実行と評価結果への署名は、従来の [評価者による正式記録](meta-evaluator-review.md) の手順に従う。許可条件がそろった後で、評価側から `$studyId` と現物の確認パックを渡す。

    .\.venv\Scripts\python.exe -X utf8 -B -m meta_research.selection_run study.sqlite context.json confirm $studyId confirmation.json confirmation-output

## Validation and Acceptance

ルートで `python -m unittest discover -s tests -p "test_meta*confirmation*.py" -v` と `python -m unittest discover -s tests -p test_meta_suite_ledger.py -v` を実行する。使い捨ての Ed25519 鍵と合成課題を使い、準備時に台帳が作成されず、登録時には確認パックのファイルを読まずに研究IDが得られることを確認する。登録資料に課題本文と採点キーがなく、資料・署名・比較条件を変更すると登録が失敗することを検証する。

確認側の試験では、承認前に確認パックの読み込みが呼ばれず、承認後でも登録と異なるパックを拒否することを確認する。一致するパックでは一度だけ予約でき、再実行では読み込みを行わない。隔離の統合試験は既存の [確認ランナー](meta-confirmation-run.md) と同じ模擬応答を使う。合成課題の成功は、正式比較の完了とは区別して記録する。

## Idempotence and Recovery

同じ登録資料の再使用でも、登録時にはその時点までの露出を照合する。選択または確認を予約済みの比較を再開放する目的で、予約と露出記録を削除しない。確認パックが不一致なら予約を確定せず、評価側が元のパックと署名した登録資料を照合する。登録時に固定した比較条件を変える場合は、改めて評価者が登録資料を作成し、内容に署名する。

## Artifacts and Notes

評価側に確認パックと秘密鍵、登録側に署名付き登録資料と研究IDを残す。台帳の比較計画は、選択と確認の課題ID・ハッシュと登録時の露出を監査できる記録として用いる。

## Interfaces and Dependencies

公開コマンドは `python -m meta_research.selection_run DATABASE CONTEXT prepare-confirmation SELECTION CONFIRMATION MODEL_HOLDOUT_SHA256 EVALUATION PAYLOAD` と、署名付き資料を使う `register SELECTION COMMITMENT_PAYLOAD MODEL_HOLDOUT_SHA256 --evaluation EVAL --confirmation-signature PAYLOAD.sig`。登録資料の `registration_sha256` は、選択課題のハッシュ、seed、比較手順・共通条件、予算、評価設定、モデル用 Holdout の SHA-256 を固定する。Ed25519 の署名と検証は既存の OpenSSH 検証処理を利用する。登録資料は既存の Python、SQLite、課題台帳を使って生成・検証する。

2026-12-05 の更新では、登録資料の保管とコード版の扱いを明記し、CLI と隔離試験の結果を記録した。
