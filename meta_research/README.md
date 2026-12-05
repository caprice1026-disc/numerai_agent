# Meta-Research

状態：合成課題と既露出の実研究記録を使い、独立したCodexセッションで２手順を予備比較した。使用量の完全性と未使用の独立suiteによる正式比較は未検証。

`shadow.compare` は入力に矛盾がないか検査するが、申告された条件・データの非重複・使用量の完全性を独立には証明しない。そのため `constraint_clean` は申告された違反の有無を示し、採用可否を表す `eligible` は常に false とする。

`research_evidence` は既露出の実研究 trial の baseline と候補について、保存モデル・予測・入力・完了 job と scorer を再照合し、開発用の限定要約を作る。未使用 suite や使用量の完全性は証明しない。[検証範囲と実行結果](../.agent/meta-research-evidence.md)を参照。

`real_case_shadow` は上記の既露出 evidence を同じ課題として新規独立 session に渡し、２種類の手順を予備比較する。[条件と実行結果](../.agent/meta-real-case-shadow.md)を参照。１課題の予備比較であり、候補の自動採用はしない。

`suite_ledger` は選択・確認の課題、手順、共通条件、予算を凍結し、確認課題の予約順序と、記録済みの露出を検査する。 [実行手順](../.agent/meta-suite-ledger.md)

探索戦略、prompt、memory検索、Skillsの改善案と比較を保存する。

基礎ループの後に導入する。固定評価・権限・予算は自己変更対象外で、比較は別suite・同一予算で行う。

[設計文書](../docs/meta-research.md)を参照。
