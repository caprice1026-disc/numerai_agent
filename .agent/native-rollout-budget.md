# SDKの実行中予算を補助的に制限する

この計画は `PLANS.md` に従って更新する。

## 目的

固定版Codex runtimeの `rollout_budget` を合成研究の各sessionに適用し、完了済みresponseの重み付き使用量が閾値に達した後の追加処理を抑える。既存の親子thread観測下限と台帳は引き続き使用する。

## 進捗

- [x] (2026-12-05) SDK 0.174.0で設定が認識され、小さな上限で `sessionBudgetExceeded` が返ることを実測した。
- [x] (2026-12-05) 同じapp-serverでは予算到達後の次turnが追加usageなしで失敗することを確認した。
- [x] (2026-12-05) app-serverを終了して同じthreadを再開すると予算がリセットされることを確認した。
- [x] (2026-12-05) 合成Builder・Evaluator・Reviewerの各sessionに有限の補助上限を設定し、設定の実効値と既存台帳を照合した。
- [ ] 応答中、未観測usage、app-server障害、全子threadと外部jobを含む厳密な上限と停止を確立する。

## 発見と判断

`features.token_budget` は主にcontext window管理であり、試行全体の支出上限ではない。`features.rollout_budget` は開発中の機能で、重み付きの非cached入力と出力を計上する。SDKの観測下限はcached入力を含むため単位が一致しない。1,000単位の試験では最初のresponse自体が15092 tokenとなってから上限に達した。子threadの起動イベントも1件あったが、確認時は未実行かつnotLoadedだった。これは厳密な上限ではない。

当初失敗したparentを別app-serverでresumeすると、同じ1000単位設定でも次turnが完了し、cached 14976を含む15219 total tokenを観測した。native予算はapp-server再起動をまたいで保持されない。合成loopの各段階で親子記録の観測下限を台帳に保存し、超過・不明時は新しいturnを開始しない。native上限は追加の防護として使い、残った台帳予算より大きくしない。

## 手順と受入

各stage開始前に残った観測予算を算出し、有限のnative上限と通知閾値、weightをSDK設定へ渡す。`config/read` で実効値を確認してからモデルturnを開始する。BuilderとEvaluatorは既存threadを使い、Reviewerは独立threadとして新しいsessionで起動し、それぞれ新しい上限を設定する。stage間の台帳観測は変更せず、runtimeの失敗や不明な状態を自動再送しない。

## 制限と復旧

native予算はstream中の厳密な停止、実費、cached入力を含むtoken総数、複数sessionの合算を保証しない。応答中の超過や未観測usage、子jobの状態不明は安全側に残す。SDK設定と記録形式は固定版の非安定APIであり、更新時には再検証する。

## 結果

上限1000の合成試験では最初のresponse後に `sessionBudgetExceeded` が返り、同じapp-server内の次turnは新しいusage通知なしで拒否された。別app-serverでresumeした場合は同じ上限がリセットされ、cached入力を含む15219 tokenのturnが完了した。再度resumeして補助上限を100に変えると、そのturnはbudget reachedで停止した。この停止もresponse後であり厳密上限ではない。

合成Builder loopの各sessionに `min(100000, 500000 - 観測下限)` の補助上限を設定し、`config/read` で設定を照合する。Reviewerは別sessionで開始し、Evaluator後の観測値から新たに上限を決める。実SDK・Dockerの試行ではBuilder、Evaluator、Reviewerの補助上限はいずれも100000、総観測下限は292035 tokenだった。予約額500000は未確定分を含め保持した。これは料金上限でもcached入力を含む厳密なtoken上限でもない。
