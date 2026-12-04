# 隔離Builderのコードを固定runnerで評価する

この計画は `PLANS.md` に従って更新する。実データや実Holdoutへの適用を意味しない。

## 目的

Codex ResearchとBuilderが隔離workspaceで合成データ向けの実行コードを作り、Pythonがコードを凍結した後、networkなしの別containerで学習・予測する。固定baselineと同じ日時・銘柄をscorerで比較し、Evaluatorと新規Reviewerへ正式metricsを渡す。親子thread、artifact、試行、予算と実行attemptを記録する。

## 進捗

- [x] (2026-12-05) Builderが書いたコードをhash付きartifactとして確定し、入力以外のworkspace変更を拒否した。
- [x] (2026-12-05) 別のDocker jobで固定baselineと候補を実行し、同一の合成targetで採点した。
- [ ] SDKのEvaluator・Reviewer、予算と復旧記録を接続し、実SDK・Dockerで成功と完了後の再実行を検証した。中断途中の全段階の復旧試験は残る。
- [ ] 実データの時点整合性、残るtool・情報境界とLLM予算の厳密な上限を確立する。

## 判断と制約

合成データ以外を渡さない。生成コードは `model_parameters()` が `num_leaves` のみのliteral辞書を返す形に限定し、構文木で検査する。設定値は7または31で、報告された値と一致させる。生成コードはhostで実行せず、固定image、networkなし、非root、CPU・RAM・時間の上限付きrunnerで実行する。コンテナ内でもsource hashと構文を検査してから実行する。検証用targetを候補やbaselineのcontainerに置かない。candidate.py以外の未承認ファイルやhardlink、symlink、変更済み初期入力を拒否する。LLM費用と子usageは未確定として予約枠を保持し、SDK要求中の障害は不明なまま自動再送しない。

## 実行と受入

ResearchとBuilderの実際の子thread IDと親ID、Builderの生成したsource hashを記録する。別々のrunner attemptを照合し、出力のキー・値を固定scorerが検査する。Evaluatorと独立Reviewerが同一metricsを読み、比較方向が公式値と一致することを確認する。成功済み試行は全artifactを再検証し、学習とLLMを重複実行しない。中断・異常時は成功扱いにしない。

## 制限と再開

Windows MXCの実験的な境界はshellと一部の経路しか検査しておらず、編集tool等による保護データへのアクセスは未検証。実Holdout、credential、実データ研究の許可には使わない。既存のjobはIDと状態を照合して回収し、SDK要求中断後の不明状態は人為的な再試行を避ける。

## 結果

実SDKのResearchが15葉から7葉への変更を提案し、Builderが許可形式の `candidate.py` を書いた。sourceのhashとworkspace manifestを確認し、別々のDocker jobで15葉baselineと7葉候補を学習した。合成データ80銘柄・1日で両者のCorrは約0.9531、差は0だった。Evaluatorと新規Reviewerは改善なしと解釈し、1日の合成試験という制限をReviewerが記録した。完了後の再実行はsource・model・予測・metricsのhashを照合して保存済み結果を返した。実データでの性能ではない。

途中のSDK attemptがrunningのときは自動再送しない。Docker attemptは保存済みcontainerとfingerprintを照合する。各SDK段階の後に親子の保存記録からtoken使用量の観測下限を照合し、予約500000を超えた場合は次の処理に進まない。実績の完全性とwall-clockは確定できないため予算予約を保持している。料金やLLM tokenを実行中に厳密に止める機能ではない。詳細は `thread-usage.md` を参照。

さらに各SDK sessionに、残った観測予算に応じたruntime側の補助上限を設定する。これはcached入力を含まない重み付き単位であり、各responseの後で判定され、session再起動でリセットされる。詳細と実測は `native-rollout-budget.md` を参照。
