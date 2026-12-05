# 確認課題を開く前に独立評価者の署名を検証する

この ExecPlan は `PLANS.md` に従って更新する。

## 目的

事前登録した評価担当者が選択の成績・使用量・実施条件を確認した場合だけ、未使用の確認課題を予約できるようにする。既存の予備比較や旧台帳は履歴として残す。

## Progress

- [x] (2026-12-05) 選択結果の形式検査、既知の露出、確認予約の既存契約を確認した。
- [x] (2026-12-05) インストール済みOpenSSHが専用用途の署名検証をサポートすることを確認した。
- [x] (2026-12-05) 事前登録した公開鍵と、選択結果にひも付いた署名を検証する処理を追加した。
- [x] (2026-12-05) 正常系、旧台帳、署名の不一致、同時操作をテストした。

## Surprises & Discoveries

比較器が確認できる使用量の完全性は、現行の入力では申告された値に基づく。選択の記録を保存できることと、確認課題を開示できることを別に扱う。現行のPython依存には署名検証ライブラリがなく、Windows標準のOpenSSHで追加依存なしに検証できる。[OpenSSH の署名検証](https://man.openbsd.org/ssh-keygen.1)

## Decision Log

公開鍵は評価側で計画に事前登録し、研究IDの計算対象に含める。選択・確認の段階、予約に固有の値、比較結果、採点・使用量・実行境界・課題の独立性を示す資料のハッシュを署名対象にする。候補の最低正答数差も事前登録する。従来形式の計画と完了記録は履歴に残し、旧形式を確認開示に使わない。署名そのものは資料の正しさや独立性の代わりにしない。

## Context and Orientation

`meta_research/suite_ledger.py` は評価側のSQLite台帳を操作する。`meta_research/shadow.py` は登録済みの条件と手順別の観測値を比較する。選択結果の保存、評価担当の署名の保存、確認を予約する操作は、それぞれ同じ台帳の別の状態として検査する。

## Plan of Work

新形式の計画で公開鍵と最低差を固定する。段階予約から署名に使う一意の値を払い出し、別の研究・段階・予約からの流用を防ぐ。台帳の比較結果と外部証拠のハッシュから署名用ファイルを生成し、事前登録鍵のOpenSSH署名を検証する。確認予約時は、署名、同じ比較結果、予算・制約、最低差、課題の未露出を同じトランザクションで確かめる。

## Concrete Steps

推薦候補を確認する計画には `evaluation` を追加し、`public_key` に署名用Ed25519公開鍵の先頭２項目、`minimum_candidate_gain` に対照より多く正答すべき件数を指定する。選択ランナーから登録する場合は、認証付きの隔離構成と `register` の `--evaluation <policy.json>` を使う。[隔離した選択ランナー](meta-isolated-selection.md)

隔離比較の評価者は、保存された記録と独立に確認した使用量から署名用資料を作り、結果と署名を一括して記録できる。[評価者による正式記録](meta-evaluator-review.md)

既に結果を `finish` で記録した比較では、評価者は `proof.json` に各資料の SHA-256 を指定できる。キーは `scoring_sha256`、`authoritative_usage_sha256`、`execution_boundary_sha256`、`independent_suite_sha256`。次の各操作は評価側の台帳と秘密鍵を使う。

    python -m meta_research.suite_ledger <台帳> prepare-attestation <研究ID> selection <proof.json> <selection-payload.json>
    ssh-keygen -Y sign -f <評価側の署名鍵> -n numerai-agent-evaluation-attestation-v1 <selection-payload.json>
    python -m meta_research.suite_ledger <台帳> attest <研究ID> selection <proof.json> <selection-payload.json.sig>
    python -m meta_research.selection_run <台帳> <context.json> confirm <研究ID> <確認課題.json> <確認出力先>

`prepare-attestation` は署名対象のバイト列を新規ファイルに書く。評価者は比較結果を検証した段階で必要な資料を保持する。署名の試験にはテスト専用の一時鍵を使い、実際の評価担当の秘密鍵、証拠、確認課題は評価側の保護された場所に置く。リポジトリの仮想環境で `python -m unittest discover -s tests -p "test_meta_suite_ledger.py" -v` を実行できる。

確認ランナーが署名の照合、確認課題の読み込み、予約、実行を続けて行う。低水準の `reserve` は手動で予約する評価側の操作として残る。[確認ランナー](meta-confirmation-run.md)

## Validation and Acceptance

事前登録されたテスト鍵の署名があり、選択の条件と最低差を満たした場合だけ確認課題を予約できる。署名なし、別鍵、別研究の署名、証拠の差し替え、既知の露出、同時の再予約は拒否する。拒否を理由に旧記録を変更したり、確認課題を消費したりしない。

## Idempotence and Recovery

予約、選択結果、保存済みの署名を別の記録へ置き換えない。同じ結果・同じ署名の再送は保存値と一致する場合に受理する。期限や証拠が不足している段階を、別の台帳や鍵の後付けで完了させない。

## Outcomes & Retrospective

Windows標準OpenSSHと使い捨てのテスト鍵で、合成選択の結果保存から署名の検証、確認の一度限りの予約までをCLIで実行した。署名前の確認予約と、署名後の再予約を拒否した。報告は `runs/meta-evaluator-attestation-proof-20261205/report.json`、SHA-256 は `8475ab57e2ae1e9f5dd772f1b67a9c2d8515b75d6ea4da6aa79da4fbceb59f71`。

異なるキー、異なる研究、同じ研究IDの別の予約、証拠ハッシュの変更を拒否した。署名があっても最低差を満たさない選択や、後から露出した課題は開示しない。旧版台帳の実ファイルを読み取り専用で複製し、既存の計画、結果、露出が保持されることを確認した。既存の研究用台帳には新しい確認予約がない。

回帰テストは158件中155件が成功し、Windows MXC の任意試験３件を対象外とした。SDKの模擬生成先を使う試験も実行した。

今回の実験ではテスト鍵と合成証拠を使った。本番の独立評価者、認証付きの使用量、実行境界と確認課題の独立性は未検証である。
