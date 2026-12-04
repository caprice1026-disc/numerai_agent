# 固定評価

状態：日付・銘柄の一致と有限値を検証するNumerai Corr scorerを実装し、合成データで試験済み。実データでの採点は未実施。

データ分割、Holdout照会・昇格条件は未実装。

正式な数値の唯一の計算元。生成モデルの推論とlabelを保持するscorerを分離し、自己変更対象から外す。

[設計文書](../docs/evaluation-and-holdout.md)を参照。
