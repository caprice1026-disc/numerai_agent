# モデル

状態：固定LightGBM baselineを合成データで実装・再現確認済み。実データでのfold評価と再現許容差の実測は未実施。

LightGBM baseline、候補モデル、許可された特徴量処理、学習・推論コードを置く。

研究Agentが主に変更する範囲。scorerや昇格条件はここへ持ち込まない。重みはartifact storeに保存する。

[設計文書](../docs/data-and-metrics.md)を参照。
