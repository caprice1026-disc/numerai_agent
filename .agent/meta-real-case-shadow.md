# 実研究証拠を用いた手順の shadow 予備比較

この計画は PLANS.md に従って更新する。

## 目的

段階8に向け、照合済みの実研究結果を使い、対照と改善候補の２つの研究手順を独立 Codex session で試す。比較対象は既露出の１課題であり、正式な独立 suite、完全な同予算比較、改善の採用判定ではない。

## Progress

- [x] (2026-12-05) 実研究 trial の evidence と既存の session・usage 検証経路を確認した。
- [x] (2026-12-05) 比較条件、課題、評価規則を固定し、同じ証拠を各手順に渡して別 session で実行した。
- [x] (2026-12-05) 出力、session の独立性と usage の観測下限を検証し、結果と制約を保存した。

## Surprises & Discoveries

実研究は同一銘柄・日付の paired score を持つが、対象は既露出の12日で、過去時点の提供・Holdout・job 全体の時間は不明。SDK usage は観測下限であり、native limit も厳密な総費用上限ではない。メタ評価に使うことでこの課題も露出済みとなる。

## Decision Log

- 判断: 両方の session に同じ集約値と同じ証拠の制約を渡し、変更するのは手順指示のみとする。理由: 手順の影響を他の入力の違いと混ぜないため。日付: 2026-12-05。
- 判断: 回答は記述的な観測、昇格判断、露出と usage 完全性の４項目で外側の固定規則に照らす。理由: 正確な数字と証明されていない事項を区別するため。日付: 2026-12-05。
- 判断: 得点を候補の自動採用に使わない。理由: 既露出の単一課題・各１回であり、完全な使用量や独立性を示せないため。日付: 2026-12-05。

## Outcomes & Retrospective

両手順とも４項目（対象期間内の平均、昇格保留、既露出、usage 不完全）に一致した。使用量の観測下限は control 14,650、structured 14,652 token、実行時間はそれぞれ約 12.9 秒、12.0 秒。両 session は異なる root で子はなく、model と推論設定はどちらも gpt-6.2-sol、ultra だった。これは単一の既露出課題、各１回の順次試行であり、同予算の完全性、他条件の完全一致、手順の優劣や一般化を証明しない。理由の文章は非空を確認したが、自動採点の対象は４項目のみである。

## Context and Orientation

`meta_research.research_evidence.build` は実研究 trial のモデル・予測・採点・job を再照合する。保存済み evidence の bytes と再計算を比較した後、銘柄や生データのない集約だけを両 session の入力に使う。`synthetic_test_session` は専用の空 workspace、network 制限と synthetic canary で起動するが、実 Holdout の分離を証明するものではない。`orchestrator.thread_usage` はログから token の観測下限を集計する。

## Plan of Work

開始前に source code・固定課題・schema・両方法・各 session の native limit を記録する。対照と候補は root session を各１回、同じ input と schema、同じ制限で順番に実行する。回答と request、親・fork なし、子 session なし、session log、model context と usage を検証して保存する。失敗時は後続を中止し、使用量不明をゼロとしない。外側の固定 scorer が回答を項目別に評価する。

## Concrete Steps

`python -m meta_research.real_case_shadow <baseline-directory> <comparison-directory> <evidence-file> <new-output-directory>` を実行する。SDK 認証、Windows MXC、Docker と実 trial が必要で、２つの新規 LLM session の費用が発生する。未確認の状態から自動で再実行しない。

## Validation and Acceptance

実 evidence は元 trial から再計算した内容と一致する。両方法の課題は byte 単位で同じで、session ID は独立し、入力・応答・ログ・usage の照合に成功する。モデル・推論設定が異なる場合は比較条件が揃わなかったと報告する。各回答と制限を記録し、未使用 suite や効果を主張しない。

## Idempotence and Recovery

出力先は新規作成のみ。各 session 開始前に状態を書き、unknown・失敗時は後続を中止する。既存データ、保持された結果やモデル設定を変更しない。

## Artifacts and Notes

結果は `runs/meta-real-case-shadow-20261205/report.json`、session log は Codex の sessions に保存された。終了後、保存した request・response・session log・使用量と４項目を再照合した。実行後に source の写しを `executed-source.py` に保存し、開始時に記録した hash と一致することを確認した。２回とも API 利用が発生したが、上記 token は請求額や厳密な使用量の上限ではない。`eligible=false` のままとし、どの手順も自動採用しない。全統合テスト115件が成功し、SDK 終了時に stream の ResourceWarning が２件出た。その後、usage 取得後の検証で失敗した場合も、観測済みの回答と usage を消さずに保存するよう変更し、関連３テストを再実行して成功した。

## Interfaces and Dependencies

既存の SDK sandbox、session log・usage 検証、実研究 evidence と標準ライブラリを使う。結果は Git 対象外の runs/ に保存する。
