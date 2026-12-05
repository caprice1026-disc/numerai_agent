# 固定評価

状態：日付・銘柄の一致と有限値を検証するNumerai Corr scorerを実装し、合成データと既露出の実データで試験した。[実データの技術採点](../.agent/real-research-comparison.md)

明示されたラベル期間と公開時刻による分割器、ローカルのHoldout照会台帳と判定条件は合成データで試験した。本番用の公開時刻、未露出cohort、評価側との情報境界、独立した昇格レビューの証拠は未確定。[Holdoutの初期実装](../.agent/phase-6-holdout.md)

正式な数値の唯一の計算元。生成モデルの推論とlabelを保持するscorerを分離し、自己変更対象から外す。

[設計文書](../docs/evaluation-and-holdout.md)を参照。
