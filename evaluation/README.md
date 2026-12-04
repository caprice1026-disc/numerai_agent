# 固定評価

状態：ディレクトリ雛形。実装はこれから。

データ分割、公式scorer adapter、予測検査、Holdout照会・昇格条件を実装する。

正式な数値の唯一の計算元。生成モデルの推論とlabelを保持するscorerを分離し、自己変更対象から外す。

[設計文書](../docs/evaluation-and-holdout.md)を参照。
