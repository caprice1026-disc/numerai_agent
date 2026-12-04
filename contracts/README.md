# 処理契約

状態：snapshotのhash、列順、型、日付・銘柄キーと明示された特徴量欠損policyを検証する読み込み処理を実装済み。実campaignでのpolicy選択と他の処理契約は未実装。

Hypothesis、Experiment、Metrics、Review、Digest、Lesson、PromotionDecision等のschemaを置く。

現時点ではschemaは未実装。ID、版、必須項目、状態、artifact hashを受理前に検証し、LLM出力を無条件に信頼しない。

[設計文書](../docs/architecture.md)を参照。
