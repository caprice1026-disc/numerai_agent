# Codexの役割と隔離された合成試行を接続する

この計画は `PLANS.md` に従って更新する。

## 目的

ResearchとBuilderが合成試行の許可された変更を選び、隔離runnerと固定scorerが計算し、Evaluatorと新規Reviewerが正式metricsを読む。各役の実生成、親子ID、出力、usageの観測範囲を同じ試行の台帳に記録する。これは実データを使う研究ループの安全性や昇格条件を証明するものではない。

## 進捗

- [x] (2026-12-05) 許可された変換と各SDK段階の記録・再開規則を実装した。
- [x] (2026-12-05) 実SDKとDockerで3役・新規Reviewer・固定採点の接続を確認した。
- [ ] 実データのアクセス境界、子usageの確定とLLM予算の厳密な強制を実装する。

## 判断

合成試行では予測をそのままか符号反転する二択だけを許す。LLMは固定scorer、分割、予算を変更できない。子usageは取得できないため不明として予約全額を保持する。SDKが提供する中断要求は厳密な外部停止や金額上限ではないため、本番研究には使わない。SDK要求中のcontroller障害は自動で再送しない。

## 手順と受入

親threadでResearchとBuilderの子を実際に開始して完了を検査し、許可された変換をschemaで受理する。固定の合成データでrunnerを実行し、固定scorerによる結果を保存する。同じ親threadでEvaluatorを実際に起動し、正式な比較方向と返答が一致するか検査する。別のfresh threadでReviewerが同じ凍結証拠を確認する。各段階の開始前にattemptを確定し、未確定の要求を再送しない。最終結果は正式metricsに結び付け、LLMの文章から数値を作らない。

## 実行と復旧

`python -m orchestrator.agent_toy <出力先> <信頼済みDocker image ID>` を使う。SDKを使うため認証と利用枠、Docker daemonが必要。中断後は完了したSDK段階を再利用し、実行中の要求は不明として停止する。独立した学習runnerのjobは既存状態を照合する。

## 検証と制限

合成データだけを使う。SDKの設定でMCPの可視性を確認するが、共有filesystemやネットワークのOS隔離ではない。child usageと厳密な料金上限は未確認。正式なHoldout評価や提出への接続は禁止する。

この合成試行の `code_mode_host=false` は実行toolも無効化するため、Builderが変更を選んだ証拠ではあっても、Builderによるコードの実装・実行を確認したものではない。別のWindows MXC実験でBuilderの実シェルと境界継承を試験したが、この合成loopにはまだ接続していない。

## 結果

実SDKとDockerで2回の合成試行を行い、1回目はResearchとBuilderが符号反転を選び、固定scorerによる候補とbaselineの差は約-1.9062だった。EvaluatorとReviewerはともに悪化と報告した。依頼内容のhashによる再開時照合を追加した2回目はidentityを選び、差は0、両者は同等と報告した。子3役の実イベント、roleと親ID、Reviewerの新規thread、MCP無効、正式metricsと各応答を台帳に保存した。完了後の再実行はSDKやDockerを呼ばず成果物のhashを検証して同じ結果を返した。

有効なSDK応答と役割の検証後にattemptを確定する。要求中の障害はrunningとして残し、自動再送しない。LLMの指摘内容の真偽と子usageは未確定であり、比較方向以外は文章として記録する。予算台帳は不明な使用量の予約を保持するが、LLMへの厳密な金額・token上限の強制ではない。固定データの検証とOS隔離は別途必要。
