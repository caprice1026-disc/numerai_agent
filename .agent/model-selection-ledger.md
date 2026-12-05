# 研究で選んだモデルとライブ稼働モデルを別々に記録する

この計画は PLANS.md に従って更新する。

## Purpose / Big Picture

研究で比較した基準と候補から、次の研究で参照するモデルを記録できるようにする。ライブ運用の台帳は、対象ラウンドで観測した提出と運用担当者の署名を照合した結果から更新する。研究担当者は、過去の採用、比較結果の根拠、ライブ側の履歴をそれぞれ照会できる。

## Progress

- [x] 既存の完了済み実研究比較と、送信済み提出の読み取り照合の契約を確認した。
- [x] 研究とライブの採用記録を保持し、古い指示による現在値の上書きを拒否する。
- [x] 既露出の実研究比較から研究勝者を記録し、ライブ側は模擬応答と試験鍵で検証した。

## Surprises & Discoveries

提出台帳には、選択済み提出と受理件数を照合する処理があった。これだけでは Numerai が実行したパッケージのバイト列を確認できないため、ライブ側の記録には運用担当者が確認した資料のハッシュと署名を求める。

## Decision Log

研究側の初回記録では、保存済みの同じ銘柄と日付における CORR 平均差で候補と基準を比較する。候補が上回る場合に候補を記録し、同点なら基準を選ぶ。検証期間は既に研究で使われており、正式な昇格条件は既存の Holdout と独立レビューが担う。

ライブ側は、対象モデルに登録済みの運用者鍵で、提出、遠隔観測、パッケージ、根拠資料、更新前の採用記録をまとめた指示の署名を確認する。新規の採用は観測した対象ラウンドを順に扱う。過去モデルの再採用を判断する場合も、その時点の対象ラウンドで有効な提出を観測する。評価や送信の判断を自動化する条件は実運用検証の後に定める。

## Context and Orientation

`orchestrator/real_research_comparison.py` が実研究比較の報告を保存し、`orchestrator/prospective_research_models.py` が基準と候補の同じ学習入力やモデルのハッシュを照合する。`deployment/reconciliation.py` は既知の遠隔 ID から提出を読み取り、モデル、ラウンド、選択、件数を照合する。新しい選出台帳は、これら二つの入口が別々の履歴を記録するために使う。

## Plan of Work

`registry/model_selections.py` に追記式の履歴を追加する。現在の採用記録は役割と対象ごとの最新イベントにする。更新前に読み取った先頭の ID が現在のものと一致するときだけ追記する。同じ操作 ID と内容で再試行された場合は既存の記録を返す。

`orchestrator/research_selection.py` で実研究比較の来歴と報告のハッシュを検証し、基準か候補の実験 ID を記録する。`deployment/live_selection.py` は、保存した提出観測と署名済みの担当者指示を検証してライブ側の記録を追加する。どちらの記録操作もローカル台帳を対象とする。

## Concrete Steps

リポジトリ直下の仮想環境で選出台帳のテストを実行する。

    python -m unittest discover -s tests -p "test_*selection*.py" -v

保存済み実研究比較から書き込む場合は、ローカルの `runs/model-selections-20261205` を作り、次を実行する。

    python -m orchestrator.research_selection runs/model-selections-20261205/registry.sqlite exposed-baseline-20261205 runs/real-research-comparison-20261205 sha256:2800bce042b00ae15272b321529d45b3c3ab12ebd16bdcca8c90da58fac6a057 selected-exposed-baseline-20261205

ライブ側は提出台帳を開き、`configure_authority(selections, model_id, public_key)` で担当者の公開鍵を固定する。担当者は `appointment_payload` が返す候補・パッケージ・提出観測を資料と照合し、返された内容をファイルにそのまま保存して `ssh-keygen -Y sign -f <運用者鍵> -n numerai-agent-live-selection-v1 <payload.json>` で署名する。同じ引数と署名を `appoint` に渡す。既存の採用記録がある場合は、そのイベント ID を `expected_previous` に指定する。

## Validation and Acceptance

実研究で選ばれたモデルのハッシュが比較報告と一致することを確認する。ライブの模擬例では、有効な提出観測と署名がそろった更新、観測の差し替え、別の鍵、更新前の ID が古い場合を試す。どちらかを更新しても、別の用途の履歴や既存の提出状態が変わらないことを確かめる。

## Idempotence and Recovery

同じ操作 ID と完全に同じ内容を指定すると、より新しい更新があっても過去のイベントが返る。対象の現在値は読み直して確認する。根拠資料が変わったときは、新しい操作 ID と、更新直前に照会した現在の ID を使う。

## Artifacts and Notes

実行時の SQLite、研究モデル、予測は Git 管理外とする。実データ由来の記録は、既露出の比較を読み直した結果として扱う。

## Interfaces and Dependencies

Python、SQLite、登録済みの研究成果物、OpenSSH の Ed25519 検証を使う。研究側の入口とライブ側の入口は、同じ形式の台帳へ別の役割のイベントを書く。

## Outcomes & Retrospective

既露出の12日分の実研究比較を再照合した。候補から基準を引いた平均 CORR 差は −0.0035268713694093464 で、基準の実験 `real-retrospective-baseline` を `research_winner` として選出した。保存イベントの SHA-256 は `b20f4da76387c763c03c1501b46a12274bc09220edf5002ab90edde3a4cfd92a`。同じ操作の再実行で台帳のバイト列は変わらず、ライブ側のイベントは入っていなかった。

通常テスト248件中219件が成功し、29件をスキップした。模擬 API を既存の提出照合へ接続し、運用者の試験鍵でライブ採用を一度ずつ記録した。別鍵、最新の照合と異なる観測、古い先行イベントやラウンドを拒否した。ライブ側を更新しても研究側の記録と提出要求の状態は同じだった。実ライブ採用と運用時の更新基準は未検証。
