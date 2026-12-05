# ラウンド1413の比較予測を受付中に固定する

この計画は PLANS.md に従って更新する。

## Purpose / Big Picture

ラウンド1413が確定したときに、同じ学習データで作った15葉の基準モデルと7葉の候補を同じ銘柄で比較できるようにする。両モデルの予測、対象銘柄、採点方法を、ラベルが公開される前に固定する。将来の採点では、供給元が示すラウンドの確定とキーの完全一致を確認する。

## Progress

- [x] 保存済みのラウンド1413の予測7,026件を台帳と照合した。
- [x] 公開 API で受付終了と解決予定を再確認し、基準モデルと比較候補の保存場所を特定した。
- [x] 受付中に固定した入力から同条件の2モデルを隔離推論し、採点契約を保存した。
- [x] 合成ラベルで確定後の比較、未確定、入力不一致の動作を確認した。

## Surprises & Discoveries

既存の受付中レシートは単一モデルの予測を保存している。`benchmark.parquet` はキーだけで、基準モデルの予測は含まない。過去の比較で使った基準モデルと候補を新たに同じ特徴量で推論する。

## Decision Log

比較するモデルは、`.agent/real-research-comparison.md` の15葉の基準と7葉の候補に固定する。どちらも同じ既露出の学習分割を使用した。評価は全銘柄の同日 CORR 差とし、単日結果に昇格閾値を置かない。受付中の予測と採点契約の時刻はローカルの UTC 時計で記録する。公的な証拠に使うための独立した時刻証明と評価者の承認は別途必要になる。

## Context and Orientation

`runs/live-before-close-1413` には受付中に取得した公開データのレシートと特徴量を保存している。`runs/real-research-comparison-20261205` の台帳には既露出比較の候補と基準モデルの来歴がある。隔離推論は `orchestrator/holdout_inference.py` を使う。正式な Holdout の台帳には成熟後の評価データのハッシュと独立レビューが必要になる。この試験のラウンドが確定しても、結果は単日の観測として保存する。

## Plan of Work

`orchestrator/prospective_research_models.py` で2モデルの完了記録と同一の学習入力を確認する。`orchestrator/prospective_pair.py` は公開ラウンドと元レシートを照合し、特徴量専用の隔離推論を実行する。`orchestrator/prospective_pair_score.py` はそのレシートの固定採点条件を検証し、確定後に日付と銘柄をすべて照合して2モデルの CORR と差を保存する。

## Concrete Steps

リポジトリ直下の仮想環境で次を実行する。ラウンドの受付中は公開 API に日程だけを問い合わせる。

    python -m orchestrator.prospective_pair capture runs/live-before-close-1413 f80195423aae414918a2fc116a151ca5dff6045d6191bd1a45d39166396386fe runs/real-research-comparison-20261205 runs/prospective-pair-1413
    python -m orchestrator.prospective_pair verify runs/prospective-pair-1413 <receipt-sha256>
    python -m unittest discover -s tests -p "test_prospective_pair*.py" -v

ラウンド確定後は保護側が公開版の取得元・日時・ハッシュを残し、対象日を実際に配布した validation の日付・銘柄・データ区分・指定 target をそのまま保存する。受け付けたラベルは全予測キーと一致する場合に採点する。

    python -m orchestrator.prospective_pair_score runs/prospective-pair-1413 <receipt-sha256> <labels.parquet> <labels-sha256>

## Validation and Acceptance

公開ラウンドが一致して受付時間内に両予測を固定し、予測と元の特徴量が同じ7,026銘柄を含むことを確かめる。受け付けたレシート、予測、特徴量、採点器のいずれかが変わった場合は採点を拒否する。合成データでは同じ日付の両予測とラベルを完全照合して CORR 差を出し、未確定時はラベルに触れず停止する。

## Idempotence and Recovery

保存先の新規ディレクトリを使い、同じ受付中レシートと試行の再照合は読み取り専用で行う。予測や採点結果は上書きしない。隔離推論の不明状態は試行記録に保持する。

## Artifacts and Notes

2026-12-05 08:45 UTC の公開 API でラウンド1413は未確定だった。受付終了は同日12:00 UTC、解決予定は2027-03-03 16:00 UTC。対象は `target_jupiter_60`。モデル、予測、Parquet、台帳は Git 管理外に保持する。[Numerai の採点日程](https://docs.numer.ai/numerai-tournament/scoring/)

## Interfaces and Dependencies

同じ LightGBM と Python を含む固定 Docker イメージで、正解のない特徴量に推論を実行する。将来の採点者が照合できるよう、採点コードと採点に使う依存版を受取レシートに固定する。採点コードは Windows でチェックアウトしても同じバイト列になるよう、`.gitattributes` で改行を LF に固定する。

## Outcomes & Retrospective

2026-12-05 08:53:16 UTC に、基準と候補の予測をそれぞれ7,026銘柄分固定した。両モデルは同じ67,168行で学習しており、既露出の検証で12日を観測していた。旧比較の開始時点のコントローラーハッシュは記録されていなかったため、その旨を新しいレシートに入れた。隔離推論はネットワークなしの固定 Docker イメージで完了した。受付状況を推論前と後に公開 API で確認した。新しいレシートの SHA-256 は `5de8b9a6978536482733a0ac4e31034618b4eb1449fdb5a700104b4cb049147e`、予測は `2ea4ee29aa3793d8cb6ead32a6e631d64f7c716d653eb00bff485176c1e8b157`、銘柄集合は `70e35ff2ab246018773b5a19bb1c583934afd09c82dd3a694f7875a58c5070fe`。

保存済みレシートを新しいプロセスで再照合し、同じ SHA-256 と銘柄件数が得られた。未確定の実ラウンドを採点しようとすると、ラベルファイルを開く前に停止した。関連テスト14件が成功し、通常テストは215件中186件成功、29件をスキップした。今回の採点結果はラベルの成熟後に取得する。独立した時刻証明、評価者の承認、実 Holdout としての利用は未確認。
