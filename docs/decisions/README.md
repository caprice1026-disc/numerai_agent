# 設計判断

基準日：2026-12-05。**採用済み**は会話で選択した方針を意味し、実装済みを意味しない。数値の閾値や実際のデータ期間を、合意していないまま決定済みにしない。

## 採用した方針

| ID | 判断 | 理由・帰結 |
|---|---|---|
| D01 | Python Orchestrator + 公式Python Codex SDK | 数値・状態・予算・停止をプログラムが管理し、LLMは研究作業へ集中 |
| D02 | Research / Builder / Evaluatorの3役をCodex subagentへ分離 | 仮説、実装、分析の出力契約を明示。並列化は依存関係に従う |
| D03 | Reviewerは独立した新規Codex session | Builderの履歴をそのまま継承せず、凍結した証拠を点検 |
| D04 | 正式な採点と昇格は固定プログラム | 評価の改変や自己採点を防ぎ、再現可能にする |
| D05 | 最初はLightGBM + 日付別Numerai Corr | 比較的単純なモデルと目的関数で研究基盤を成立させる |
| D06 | 全実験をRegistryへ残す | 成功例だけでなく失敗・中断・不採用と系譜を監査・学習に使う |
| D07 | 評価データの役割を4段階に分ける | 反復探索と最終確認、将来のライブ評価を分離 |
| D08 | Sealed Holdoutに照会制限・露出履歴・期間更新を設ける | 反復参照によるvalidation化を抑える。合否にも情報が含まれる |
| D09 | 個別digestと教訓を別の記憶として管理 | 実験事実の要約と一般化を混同せず、根拠へ戻れるようにする |
| D10 | autoresearch / RD-Agent / MLEvolverの機構を組み合わせる | 小さなループ、金融研究の処理契約、履歴を保つ記憶を取り入れる |
| D11 | Meta-ResearchもCodex、初期の後に導入 | 固定評価suiteと同一予算で研究方法を比較する |
| D12 | 既存構成案を維持してdocs/を追加 | 調査・判断・未確定点から実装へ追跡できるようにする |
| D13 | 8種類のSkills案を維持する | 再利用手順とroleを分ける。内容はプロジェクト条件へ適合させる |

根拠と具体化は [architecture.md](../architecture.md)、[skills.md](../skills.md)、[related-work.md](../research/related-work.md) に記載。

## 採用方針を実装へ落とすための初期案

| ID | 案 | 確定に必要なもの |
|---|---|---|
| P01 | Classic v6.0、Jupiter 60、数値small set | 実データschema、型、target availability、取得版の確認 |
| P02 | SQLite単一writer + Parquet + Git + content-addressed artifact | 実験量、同時実行数、復旧要件の計測 |
| P03 | CPUの小さなLightGBM、学習は最初1ジョブ | 実行環境のwall-clockとpeak RAM |
| P04 | 1 campaignで1候補を未使用Holdout cohortへ1回照会 | データ量、露出履歴、候補選択と凍結の規則 |
| P05 | 初期ライブはステークなし | オフライン完了、ユーザーの提出方針、API疎通 |
| P06 | 最初のMeta-Researchは変更提案とshadow比較 | 基礎ループの実績、比較suite、同一予算 |
| P07 | Python NumerAPIを自動処理の主経路、MCPを補完 | scope、実schema、remote状態の観測可能性 |

特にP04は統計的に保証された万能な回数ではない。閾値・照会上限・予算は `configs/` の固定policyとして、データを見て適応する前に確定する。

## 調査で修正・明確化した前提

| 論点 | 現在の扱い |
|---|---|
| SDKはTypeScriptしかないのか | 現行公式Python SDKを確認。自作JSON-RPC clientは初期不要 |
| 旧era/匿名IDの説明 | v6ではdateとnumerai_tickerを確認。旧記事・Skillを無修正で移植しない |
| diagnosticメソッド | 実際の取得メソッド名は `diagnostics(...)` |
| 学習済みモデル投入 | SDKにも `model_upload(...)` がある。Numerai側で任意の学習を代行する意味ではない |
| roleごとの権限 | 子は親の権限を継承する。文章上の役割だけではデータ隔離にならない |
| 独立Reviewer | 新規threadに加えて設定・共有記憶・資料の範囲も制限する |
| MLEvolverのSkill | 実験から得る教訓であり、CodexのSKILL.mdとは別概念 |
| MLEvolverの性能数値 | KernelBench等の実験結果をNumerai精度や収益率へ読み替えない |
| Corrと報酬 | 初期の研究目的と現在のライブ報酬指標を分ける |
| 公開benchmark | v6の全学習履歴・完全OOF保証を確認したとは扱わない |
| 回数制限したHoldout | 露出や適応を完全に消す魔法ではない。期間と情報の流れを記録する |

外部仕様の根拠は [sources.md](../sources.md) と各設計文書を参照。

## 公開ラウンドの予測観測

過去データの実際の公開時刻を復元できないため、受付中のラウンドで固定候補の予測と入力を保存する。受付終了と初回採点の早い方より前に保存し、公開ラウンドの識別子や日付、配布ラベルの欠損、予測の全銘柄を照合する。正式な Holdout の採点・昇格条件は別途確立する。初回の実行結果は [事前保存の実行計画](../../.agent/prospective-live.md) に記録した。

## メタ研究の確認課題を開く条件

選択の結果を記録することと、確認課題を開くことを分ける。評価担当者の公開鍵と候補に求める最低正答数差を、比較前に台帳へ登録する。評価担当者が採点、完全な使用量、実行境界、課題の独立性を確認し、その記録に署名した後に確認課題を一度予約できる。旧形式の結果は保持する。証明に使う資料の保護と評価担当者の独立性は運用側で確保する。[評価証明と確認予約](../../.agent/meta-evaluator-attestation.md)

## 今後の更新規則

新しい判断には、問題、選択、理由、影響、未確定点を残す。既存の判断を覆す場合は、旧内容を無かったことにせず、置き換え先を示す。進行中のcampaignへ分割・scorer・Skillsを混在させず、新しい版から有効にする。
