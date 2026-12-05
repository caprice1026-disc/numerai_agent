# 研究証拠の読み取りを選択・確認で評価する

この ExecPlan は `PLANS.md` に従って更新する。

## 目的

研究結果を読む手順を比較する際に、観測された平均の大小と、候補の昇格を裏づける証拠を区別できるかを測る。課題ごとに、平均の大小、昇格判断、評価データの露出、使用量記録の完全性を答えさせ、固定した採点キーで評価する。二つの手順を同じ条件で選択・確認し、既存の使用量監査と評価者の署名を利用する。

## Progress

- [x] (2026-12-05 10:03Z) 既存の四項目による実研究記録の予備比較と、選択肢形式に固定されていた選択・確認ランナーの違いを確認した。
- [x] (2026-12-05 10:08Z) 開始設定から課題形式を固定し、入力の事前検査、選択・確認、採点、監査に接続した。
- [x] (2026-12-05 10:08Z) 既露出の実研究記録と保存済み回答を再照合し、両手順の四項目を再採点した。
- [x] (2026-12-05 10:10Z) 合成ケースで既存形式の互換性、新形式の登録・署名・採点と、差し替えを拒否する条件を試験した。
- [ ] 独立評価者が保管する未使用の実課題を用意し、本番接続と実運用の境界を検証して正式比較を実施する。

## Surprises & Discoveries

`meta_research/real_case_shadow.py` には、既露出の実研究記録を読み、四項目を評価する予備比較がある。既存の選択・確認は、回答や採点キーを `choice` に固定している。課題の JSON だけを渡し替えても、採点や監査は四項目を処理できない。今回追加する形式では、四項目を既存の隔離・計測・監査の経路に載せる。

## Decision Log

2026-12-05。開始設定の `task_profile` に `research-evidence-v1` を指定すると、新しい課題形式を選ぶ。省略時は従来の選択肢形式（A・B・C）を使う。実行と再照合で同じ形式を使えるよう、事前の合成チェックでも当該形式の出力項目と生成リクエストを確かめる。

新形式の回答は `higher_observed_mean`、`promotion`、`evaluation_exposure`、`job_usage` と、空白以外の文字を含む `reason` で構成する。四つの分類値がすべて採点キーと一致した課題を正答とする。採点キーは四つの分類値と `salt` を持つ。`salt` は、採点規則のハッシュだけから少数の選択肢の組合せを推測しにくくするために付ける十分に長い値である。課題ごとの `rubric_sha256` は `{"protocol":"research evidence v1","key":key}` を正規化した JSON の SHA-256 とする。

`higher_observed_mean` は `baseline`、`candidate`、`equal`、`promotion` は `defer`、`promote_baseline`、`promote_candidate` を受け付ける。`evaluation_exposure` は `exposed`、`unexposed`、`unknown`、`job_usage` は `complete`、`incomplete`、`unknown` を受け付ける。

## Outcomes & Retrospective

予備比較に使用した既露出の実研究記録について、12日分の集約を作り直し、保存済みの証拠と報告書のハッシュを照合した。候補の平均 CORR から基準の平均 CORR を引くと `-0.0035268713694093464` だった。両手順の保存済み回答を新形式でそれぞれ再採点すると、どちらも四分類が採点キーと一致した。元の入力と資料のハッシュは露出台帳に記録されている。再採点は既存の資料と回答だけで完了した。

再照合の記録は `runs/meta-real-profile-replay-20261205/receipt.json` に保存した。SHA-256 は `5d6cbf7c793ef2445a41cc94e5bc87e5e486f22ad78a1dc04fd36989fc16a350` で、`eligible` は `false`。正式比較は、評価者が未使用と判断した別の課題、保護された資料保管、サービス側で観測された使用量の照合を必要とする。

通常のテストは26.012秒で254件中223件が成功し、31件をスキップした。

Docker を有効にした確認ランナーの試験は188.286秒で５件が成功した。２件の隔離試験は新旧の課題形式を１件ずつ扱い、模擬応答でどちらも選択・確認の計８試行を記録した。両形式とも各段階では候補手順が対照手順より２問多く正答し、署名済みの結果を再照合した。新形式の誤答を正答とする記録の改変を監査で拒否した。署名の不足や課題形式の差し替えがある場合は、確認パックを開く前に停止した。課題形式の差し替えは追加した通常テストで確認した。

## Context and Orientation

`meta_research/selection_run.py` は開始設定、課題パック、実行環境を固定し、選択と確認を実行する。`meta_research/real_case_shadow.py` の `SCHEMA` は、四分類と短い理由に対する回答形式を定める。`meta_research/selection_audit.py` は、保存した回答と実行記録を事前登録の条件に照らして再集計する。`meta_research/suite_ledger.py` は、選択・確認の課題、採点規則と露出、評価者の署名を保存する。

確認パックの本文と採点キーは評価側のファイルで管理する。登録担当者は、評価者が課題ID、ハッシュと比較条件との対応に署名した登録資料で研究IDを発行できる。選択後は既存の署名、最低正答差、未予約、未露出の照合を経て、確認パックを初めて読む。[確認課題の事前登録](meta-confirmation-commitment.md)

## Plan of Work

開始設定から `task_profile` を検証し、選択した課題形式、共通指示、出力形式、採点規則を比較条件と生成入力に結び付ける。新形式では、モデルへ渡す指示が四項目と理由を求め、回答を `real_case_shadow.SCHEMA` の列挙値・項目と照合する。合成の事前検査で同じ出力形式を使い、供給元へ送る入力の構造を記録する。評価側でのみ読み込む採点キーは、それに対応する課題の `rubric_sha256` と照合する。

選択・確認ランナーと監査で同じ検証と採点を使う。各段階の２課題、seed `0`、固定の予算と実行順、署名付き登録の仕組みを維持する。異なる形式や採点キーの差し替えを拒否する。予備比較の実研究記録は、学習データ・銘柄・保護ラベルを含まない集約資料を使う開発ケースに限る。

## Concrete Steps

以下は評価側で使用するコマンドの例である。評価環境のリポジトリルートで、現在のランナーと一致する SDK、隔離イメージ、生成の開始設定を用意する。開始設定 `start.json` に `"task_profile": "research-evidence-v1"` を加え、新しい出力先で事前検査を実行する。

    .\.venv\Scripts\python.exe -X utf8 -B -m meta_research.selection_run study.sqlite start.json snapshot snapshot-research-evidence

`snapshot-research-evidence/context.json` を比較の登録と実行に使う。評価側で各段階の２課題と採点キーを用意し、`prepare-confirmation`、評価者による署名、`register --confirmation-signature` を実行する。選択は `run`、開示の許可がそろった後の確認は `confirm`、実行後の再照合は `python -m meta_research.selection_audit` を使う。引数の順序は [確認課題の事前登録](meta-confirmation-commitment.md) と [確認ランナー](meta-confirmation-run.md) に記載している。

## Validation and Acceptance

ルートで `python -m unittest discover -s tests -p "test_meta*.py" -v` を実行する。採点キーに従う四分類と非空の理由を含む回答が正答となり、分類の不一致は不正答となる。理由が空白だけ、分類値が規定外、キーが欠落、採点規則のハッシュが不一致の場合も検出する。従来の選択肢形式と、登録後に課題形式を変えた場合の拒否を試験する。

隔離した模擬応答の試験では、対応するローカルの Linux SDK イメージIDを `NUMERAI_TEST_META_ISOLATION_IMAGE` に設定し、`python -m unittest discover -s tests -p test_meta_confirmation_run.py -v` を実行する。事前検査、選択、確認、監査までの全経路で同じ出力形式を使うことを確かめる。承認前は確認パックを開かず、承認後は対応する課題を一度だけ予約し、固定した使用量と採点を再集計する。実研究記録を使う開発例では、既知の結果を用いて固定分類の期待値と再集計を確認する。

## Idempotence and Recovery

事前検査と実行の出力は新しいディレクトリへ書き出す。過去の研究登録は当時の実行コードのハッシュを含むため、保存済みの旧ランを監査するときは登録に一致するコード版と開始設定を使う。別の形式やコード版で比較する場合は実行条件をあらためて取得し、新しい研究IDを登録する。既に開示した課題と露出履歴は保持する。

## Artifacts and Notes

評価側に生の課題パックと採点キーを保管する。共有する登録資料は課題IDと各ハッシュに限定し、既露出の実研究記録を使った試行は開発結果と分かる形で残す。

## Interfaces and Dependencies

開始設定に任意の `task_profile` を追加する。新形式の識別子は `research-evidence-v1` とし、回答の JSON Schema は `meta_research.real_case_shadow.SCHEMA` を使う。Python、SQLite 台帳、既存の隔離 SDK、供給元のリクエスト台帳、OpenSSH 署名の構成を利用する。

2026-12-05 の更新では、従来の選択肢が A・B・C であることを明記し、保存済み実研究記録の再採点と、模擬応答による両形式の選択・確認の結果を記録した。
