# 未確定事項と確認計画

この表は実装の前提を管理するためのもの。ここに項目があることを理由に、すべての作業を止める必要はない。確認が必要な段階までに根拠を揃える。性能や費用の数値を根拠なく決めない。

## 外部仕様と実行基盤

| ID | 論点 | 現時点の理解 | 確認方法・完了条件 | 必要な段階 |
|---|---|---|---|---|
| Q01 | SDK/runtime採用版 | 公式Python SDKとthread APIを確認。ローカルalpha CLIの静的schemaを調査 | stableの組合せを固定し、toy課題で互換性・schemaを確認 | Phase 1 |
| Q02 | 子threadのusage集計 | 観測手段はあるが、親streamだけで全量取れる保証を確認していない | 親子ID付きでusageと費用計測の対応を確認。不明を0扱いしない | Phase 1、予算制御 |
| Q03 | Codex認証・利用枠 | ローカルのSDK疎通と独立セッションを試験済み | 運用時の利用枠と実行環境を確定。秘密はGit外 | Phase 1 |
| Q04 | Reviewerの独立性 | 限定資料を使う独立sessionと、署名で照会・候補・固定評価条件を照合する経路がある | 本番の評価者、専用設定、資料snapshot、閲覧範囲を確認 | Phase 1/6 |
| Q05 | runtimeイベント名 | 公式文書と調査環境schemaに名称差がある | 採用版の実イベントをfixture化し、未知のeventでも監査を失わない | Phase 1 |
| Q06 | 研究環境のネットワーク境界 | 公開targetの再取得は封印を破る | retrieval broker / 事前資料とデータ取得の認可を分離する | Phase 2の研究用データ提供前に開始、Phase 5開始前に確認、Phase 6で本格受入 |

## データ・評価

| ID | 論点 | 現時点の理解 | 確認方法・完了条件 | 必要な段階 |
|---|---|---|---|---|
| Q07 | 実際のdataset snapshot | v6.0の固定学習部分とラウンド1413のliveデータを実測 | 長期のsnapshot取得と配布schema差への対応を確認 | Phase 2 |
| Q08 | targetの利用可能時刻 | ラウンド1413は未確定。確定後に同日・全銘柄の validation ラベルが公開されるか未確認 | `label_start/end/available_at` の意味、実際の成熟ラベル取得時刻と対象日・銘柄の完全一致を確認 | Phase 2 |
| Q09 | Train/Validation/Holdoutの実期間 | 4段階の役割は採用。日付境界は未決定 | coverage、成熟度、既閲覧履歴、label重複を確認して固定 | Phase 2/6 |
| Q10 | 市場レジーム | 事前の連続期間別評価から始める案 | 境界・外部データ・as-of規則を結果を見る前に確定 | Phase 2 |
| Q11 | baselineの学習条件 | 自前の同fold LightGBMを主比較とする案 | features、seed、学習回数、early stopping、再現許容差を固定 | Phase 3 |
| Q12 | 公開benchmarkのOOF性 | v6の全日付の学習履歴を確認したとは言えない | 上流の版と履歴を確認。未確認の間は補助比較 | Phase 3以降 |
| Q13 | 昇格閾値と不確実性 | 平均差だけでは十分でない。時間依存と多重試行を考慮 | baselineの変動と期間長から条件を定め、Holdout照会前に固定 | Phase 6 |
| Q14 | Holdout照会数・更新 | 1 campaign / 1凍結候補 / 1未使用cohort / 1照会を初期案とする。登録時の露出履歴と後発の露出を照合する | 実 cohort のラベル期間・台帳に記録する露出の根拠・退役条件を確定する | Phase 6 |
| Q15 | NCORRとcontribution | Corrが初期主目的。中立化指標は後に追加 | neutralizer、参照モデル、採点版、joinを固定して確認 | 基礎Corrの後 |

## 予算・記録・運用

| ID | 論点 | 現時点の理解 | 確認方法・完了条件 | 必要な段階 |
|---|---|---|---|---|
| Q16 | CPU/RAM/時間/費用 | 小さな実データbaselineのCPU・メモリ・時間は測定済み。SDK使用量と費用の完全性は未確認 | 本運用の計測とcampaign上限を確定 | Phase 0/3 |
| Q17 | Registryの物理構成 | SQLite単一writer + artifact storeを初期案とする | 実験量、並列数、永続化・復旧要件を確認 | Phase 4 |
| Q18 | 実験artifactの保存期間 | 全trialの証拠と系譜を残す方針 | 容量・バックアップ・hash参照を決める。棄却を理由に証拠を消さない | Phase 4 |
| Q19 | v6 Diagnosticsのfield | 文書・SDKに新旧差がある | MCP tools/list、GraphQL schema、実応答を照合 | Phase 7 |
| Q20 | 利用可能なmodel runtime | 標準ホスト条件と呼出形は確認 | 実際のimage一覧・依存・推論の受理を確認 | Phase 7 |
| Q21 | Numerai認可scope | 読取・提出・stakingの分離が必要 | 各adapterに必要なscopeだけを付与。任意GraphQLの権限も確認 | Phase 7 |
| Q21a | 評価環境と提出環境の分離 | 非 root・ネットワークなしの Linux コンテナで準備証明を検証し、評価側の合成ラベルと台帳を開けないことを確認した | 本番の実行主体、鍵の配備と更新、評価台帳のアクセス制御、送信開始時の再検証を確認 | Phase 6/7 |
| Q22 | round別score configuration | v6のneutral指標への移行説明あり。旧roundは旧設定 | live API応答とroundへ紐付け、重みをコードへ恒久固定しない | Phase 7 |
| Q23 | ライブ昇格とrollback | 研究とライブの採用履歴を分離し、ライブ側は署名付き運用判断と提出観測で更新する | 実運用の欠損提出・障害・成熟後の劣化に対する更新基準を事前定義 | Phase 7 |

## 研究記憶とメタ研究

| ID | 論点 | 現時点の理解 | 確認方法・完了条件 | 必要な段階 |
|---|---|---|---|---|
| Q24 | MLEvolverの公式実装 | 論文の機構を確認。公式に実行可能なrepoは確認できていない | 小さな独自adapterとして実装。未確認packageを依存へ入れない | Phase 4 |
| Q25 | 教訓の採用・退避 | 適用条件・証拠・反例を持ち、active catalogueと元記録を分ける | 検索の有用性と再現性を小規模比較。未使用を理由に証拠を削除しない | Phase 4/8 |
| Q26 | Meta-Researchのsuiteと予算 | 署名付きのハッシュで確認課題を事前登録した。外向きネットワークのないLinux SDKと模擬応答で、選択、署名後の確認、計数・生成要求と採点の照合を試験した | 独立した評価者・未使用の本番確認課題、認証付きの全要求と使用量の照合、モデルHoldoutとの分離、能力指標を検証 | Phase 8 |
| Q27 | Skillsの実際の導入 | 8 Skillsの仕様を文書化。実SKILL.mdは未作成 | 最小の手順から作成し、v6・出力契約・終了条件へ適合 | Phase 1/5 |

## 実装を始めるための最小入力

初期の開発を始める際に必要なのは、実行するPython/Codex環境と有限の試験予算。実際の金融成績の閾値や最終的なライブ運用方針まで、最初から一度に決める必要はない。データを取得する段階ではQ07–Q09、Holdoutを照会する前にはQ13–Q14、ライブへ進む前にはQ19–Q23を解消する。

一次資料と調査範囲は [sources.md](sources.md)、当時の詳細は [調査記録](research/2026-12-05-implementation-research.md)を参照。
