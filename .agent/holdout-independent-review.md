# Holdout候補の独立レビューを署名で照合する

この ExecPlan は `PLANS.md` に従って更新する。

## 目的

段階6・7の評価担当者が、凍結候補、Holdout照会、固定評価条件にひも付いた独立レビューを提出準備で検証できるようにする。確認できる署名資料を受け付ける経路を追加し、証拠が不足している既存候補は現行どおり進めない。

## Progress

- [x] (2026-12-05) 既存の採点receipt、候補レビュー、提出準備の検証を確認した。
- [x] (2026-12-05) 評価者の署名と採点receiptを照合する経路を実装した。
- [x] (2026-12-05) 合成Holdoutで署名の照合と、署名または資料の不一致による拒否を試験した。
- [x] 照会予約前にレビュー公開鍵を固定し、採点入口でも署名を検証した。
- [x] 同じ署名からの再開と、承認の差し替え・保護入力の読み込み拒否を試験した。

## Surprises & Discoveries

採点receiptにはレビューの候補IDとハッシュが保存されるが、旧試作のハッシュだけではレビュー担当者の身元や資料を照合できない。照合付きの提出台帳は、ほかの書類がそろっていても独立レビューを一律で保留していた。

## Decision Log

既存の候補レビューの限定資料と本番昇格の審査は役割が違う。本番ゲートでは、評価担当者が指定したEd25519公開鍵を使い、固定のドメインで署名を照合する。署名内容に候補、照会ID、cohortの内容とpolicyのハッシュ、時点整合性・Holdout独立性・候補再現性の証拠ハッシュを含める。採点receiptにその署名対象のハッシュを記録し、提出の準備と送信権取得の既存チェックで毎回照合する。レビューを採点や通信を行う研究側の権限へ追加しない。

隔離設定を登録する信頼側の担当者が、照会を予約する前にレビュー公開鍵を固定する。採点はその鍵による署名を検証し、照会ごとに証拠ハッシュと署名を一度だけ保存してから保護データを読む。再開や過去の採点の再照合には、その照会に保存した同じ承認を使う。署名者の独立性と証拠の内容は担当者が確認する。

## Context and Orientation

`evaluation/holdout.py` が登録済みcohortと一度限りの照会、詳細な採点receiptを管理する。`evaluation/isolated_holdout.py` は特徴量だけを分離環境へ送り、固定scorerを使う。`evaluation/holdout_review.py` は独立評価者の公開鍵で署名を照合し、採点receiptに入れる承認情報を返す。`deployment/provenance.py` の照合付き台帳が、同じ署名と候補、採点、パッケージを確認する。

## Plan of Work

署名対象を台帳の照会とcohortから構成する。段階8で実績のあるOpenSSHの検証処理を共用し、別の署名ドメインを使う。採点で使ったレビューとの一致を提出準備と既存の再確認に接続する。署名や信頼する鍵が欠けると提出準備は拒否される。

照会ごとの承認は `holdout_score_approvals` にまとめる。この記録には署名と証拠資料のハッシュだけを入れる。採点受領書のハッシュに結び付くレビュー内容を再検証してから、保存済み採点を再照合する。以前の受領書は当時の履歴として参照できる。

## Concrete Steps

評価側で候補、cohort、基準モデルとscorerを登録する。採点設定の `label_release` に対象データの公開時刻 `available_at` と根拠資料の `evidence_sha256` を含める。信頼する独立評価者の鍵を `configure_isolation(cohort_id, image_id, review_public_key=public_key)` で固定してからHoldoutを予約する。採点の前に、独立評価者が時点整合性、Holdoutの独立性、候補の再現性の資料を確認する。それぞれの資料のSHA-256を `point_in_time_sha256`、`holdout_independence_sha256`、`candidate_reproducibility_sha256` に記載したJSONを作る。

    .\.venv\Scripts\python.exe -X utf8 -B -m evaluation.holdout_review <台帳> <照会ID> <証拠JSON> prepare <payload.json>
    ssh-keygen -Y sign -f <評価者の署名鍵> -n numerai-agent-holdout-review-v1 <payload.json>
    .\.venv\Scripts\python.exe -X utf8 -B -m evaluation.holdout_review <台帳> <照会ID> <証拠JSON> verify <評価者の公開鍵> <payload.json.sig>

採点では `IsolatedHoldoutScoring.score_and_finish_isolated(query_id, policy, evidence, directory, signature=signature)` に資料のハッシュと署名を渡す。提出準備を行う信頼側のプログラムは、`VerifiedDeploymentLedger` に、登録した `review_public_key`、同じ `review_evidence` と `review_signature` を渡す。公開鍵はOpenSSHの鍵種とBase64部分を渡す。署名対象には評価条件のハッシュ、採点入力のハッシュ、隔離設定のハッシュがある。採点結果とパッケージは提出準備側が別途照合する。

評価者は署名前に証拠資料の内容とOSのアクセス境界を確認する。提出先と送信の認可は運用で管理する。

## Validation and Acceptance

使い捨ての評価鍵で合成候補を審査し、隔離推論と採点のreceiptに記録した承認情報を照合する。署名なし、鍵や照会の差し替え、証拠の変更、receiptが別のレビューを指す場合は拒否する。試験はローカル台帳を対象とする。

## Idempotence and Recovery

署名用ファイルは新規作成する。同じ登録内容からは同じ署名対象と承認情報を得る。署名資料や採点receiptが一致しない状態は、元の照会を上書きせず評価者が確認する。

## Outcomes & Retrospective

合成Holdoutの特徴量専用Docker推論、固定scorer、既存のパッケージ結合、使い捨て鍵の署名を使い、ローカルの未送信要求が `prepared` になることを確認した。署名・証拠・パッケージが一致しない要求は拒否した。準備後に採点receiptと異なる署名済みレビューを与えた場合は、送信権の取得を拒否し、状態を `prepared` に保持した。

一時台帳と試験鍵で `prepare` と `verify` のコマンドも実行し、元台帳のバイト列が変わらないことを確認した。署名検証を共通化した後、段階8の選択・確認と両署名の再検証を模擬応答で再試験した。

保存済みの実候補を再照合し、独立セッションの判定が `insufficient` で、昇格を許可していないことを確認した。本番の評価者鍵と資料の検証、実Holdoutの採点、Numeraiへの提出は残っている。

追記（2026-12-05） 照合経路、合成統合試験、保存済みの実候補レビューの再照合を記録した。

採点入口を更新した後の通常テストは227件中198件成功、29件をスキップした。別途 Docker で隔離採点の2件が成功した。署名の欠落、別鍵、既に記録された承認の差し替えを保護入力の読み込み前に拒否した。正常な署名では承認を保存してから入力を読み、保存済みの同じ承認で採点再開と再照合ができた。
