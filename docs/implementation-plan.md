# 実装計画

状態：**これから実装する順序と受入条件**。この文書のチェック項目は、今回実行済みの試験結果ではない。採用した方針は [設計判断](decisions/README.md)、未確定の値は [open-questions.md](open-questions.md) に分けて記録する。

## 優先順位

最初に固定した採点と再現可能なbaselineを用意し、その周囲へエージェントのループを組み立てる。SDKの小さな疎通確認は早めに行い、認証・runtime・subagentの前提を先に確かめる。大規模な学習や自由な探索を始める前に、データ契約と記録を成立させる。

| 段階 | 主な成果物 | 次へ進む条件 |
|---|---|---|
| 0 | 版、実行環境、campaign仕様、外部依存の確認 | 必須値と未確認事項が明示され、無制限の実行にならない |
| 1 | SDK adapterと3役・Reviewerの小さな疎通 | 実際の子thread、別Reviewer、出力schema、停止を確認 |
| 2 | Data Adapter、splitter、固定scorer、将来のHoldout候補の保護 | 時点・キー・型・coverageの不正を拒否し、研究へ未露出の期間を確保できる |
| 3 | 固定LightGBM baseline | 同じsnapshotとfoldで比較を再現できる |
| 4 | Registry、artifact、memoryの最小実装 | 成否にかかわらず全trialが残り、根拠へ戻れる |
| 5 | 限定した自動研究ループ | 予算内で停止し、再開で二重実行しない |
| 6 | Holdout service、独立review、Promotion Gate | 候補凍結、照会制限、情報境界を確認 |
| 7 | Numerai adapter、提出、Live Monitor | remote完了状態とround、成果物を紐付ける |
| 8 | Meta-Researchのshadow比較 | 同一予算と別suiteで方法の改善を評価できる |

## Phase 0: 仕様と実行環境の固定

`program.md` の目的を機械可読なcampaign設定へ落とす。データ版、target、期間、feature set、split、scorer、baseline、seed、モデル変更範囲を固定する。利用可能時刻の不明なtargetを、既知と仮定して学習へ入れない。

採用するSDK/runtime、Python、LightGBM、NumerAPI、numerai-toolsの版を選び、lockfileと実行環境情報を残す。現行仕様の根拠は [Codex runtime](codex-runtime.md)、[Numerai接続](numerai-integration.md)を参照。調査環境で確認したCLI alpha版を、そのまま本番推奨版にしない。

CPU/RAM、試行数、wall-clock、LLM使用量、同時job数、修正回数、Holdout照会枠を設定する。初期の基準値を測るbaseline計測にも上限を与える。空欄は無制限として解釈せず、開始を拒否する契約にする。

## Phase 1: Codexの小さな疎通

Numeraiの大きなデータを使う前に、toy課題でResearch / Builder / Evaluatorの実spawnと、独立Reviewerの新規threadを確認する。目的はモデル性能ではなく、実行基盤の前提を確認すること。

受入条件：

- 親・子・Reviewerのthread ID、role、sessionの関係を記録できる。
- 課題の結果を指定schemaで受理し、不正な結果は修正回数を制限して扱う。
- 親のusageだけで全子の使用量を取得できるとは仮定せず、観測範囲を確定する。
- interruptと外部job停止を区別し、終了を確認できる。
- Reviewerがresume/forkによりBuilderの履歴を継承していないことを確認する。
- 設定・MCP・共有memoryの可視範囲を確認する。独立した会話だけで秘密データの隔離が完成したとしない。

この段階で実際のrole TOMLを作る。Skillsは当初必要なものから段階的に導入する。[Skills仕様](skills.md)を参照。

## Phase 2: データと固定評価

Data Adapterにdataset snapshot、date / numerai_ticker、target、dtype、欠損、feature order、label期間と公開時刻の契約を実装する。データを大きく複製せず、manifestとhashから再現できるようにする。

将来Holdoutに使う期間の候補と既露出履歴は、この段階で分ける。研究セッション・Builder・baseline runnerへデータを渡す前に、保護対象のlabelへ到達しない最小限のアクセス境界を設ける。許可されたデータだけを供給し、ネット取得、共有cache、ログ、記憶を通じて期間全体のtargetを先に見せない。すでに見た期間は、Phase 6でディレクトリを移しても未露出には戻らない。

日付で分割し、学習時点に利用可能なlabelのみ使う。labelの情報区間と検証境界を照合する。targetの変更で分割仕様が変わり得ることをschemaへ反映する。[評価設計](evaluation-and-holdout.md)を参照。

ここでは意味のある境界試験を行う。たとえば、同日を学習・検証へ分けた誤り、未来に公開されるlabel、重複キー、予測の欠損・余分な行・NaN、無効な日付、列順の不一致を拒否できるか確認する。公式 `numerai_corr` と固定scorerの整合も確かめる。

正式なmetric artifactには、評価spec・対象キー集合・日付別score・baseline差・期間別集計・無効理由を保存する。LLMの文章からスコアを抽出して正式値へ置き換えない。

## Phase 3: 固定baseline

数値small setと小さなLightGBMで、同じfoldに対するbaselineを用意する。対象feature・target・seed・学習回数・early stoppingの範囲を固定し、wall-clockとpeak RAMを測る。

候補と同じ対象日付・銘柄で日付別Corrを比較する。再実行時の許容差は、数値計算の非決定性を実測した上で定義する。完全なbit一致が必要か、score許容差でよいかを曖昧にしない。

この時点では、公開benchmarkを自前baselineの代用にしない。日付ごとの学習履歴・OOF性が確認できた範囲を別に記録する。[データと指標](data-and-metrics.md)を参照。

## Phase 4: Registryと記憶

最初はSQLite単一writer、Gitのコードsnapshot、Parquetの予測表、hashで参照するartifactを候補とする。最終的な選択は実験量に合わせて確定する。

実験開始前にtrialを登録し、仮説、親実験、設定、終了状態、正式metrics、レビュー、予算、artifact、remote IDを追跡する。失敗・中断・不採用・再試行も残す。[Registryと記憶](registry-and-memory.md)を参照。

個別digestは元trialへの索引にし、教訓には適用条件・根拠・反例・信頼状態を持たせる。初期はキーワードや条件の検索で十分か計測し、embedding等を前提にしない。

受入条件は、全trialの終端状態と実際のartifactの対応、同じ操作の再試行での二重登録防止、欠損artifactの検出、研究ビューから保護された内容へ到達しないこと。

## Phase 5: 限定した研究ループ

Research → Builder → runner → scorer → Evaluator → Reviewerを契約で接続する。実際のRegistry保存は各段階で行い、最後の記録まで成功しなければ履歴が残らない設計にしない。

最初の探索は少数の明確な変更に限定する。学習は1jobずつ始め、計測結果に基づいて並列化する。文献検索やログ分析は依存関係がない場合に並列化できる。

Phase 2で設けたデータ境界が有効であることを、最初の研究反復の前提にする。保護対象の期間が不確かになった場合は探索へ流用せず、露出状態を記録して、将来の未露出cohortを別途確保する。

意図的なtimeout、中断、Builderの不正出力、runner失敗、終了直後の再起動などを小さく試し、予算超過を防ぎ、二重学習や孤児processを残さず復旧できることを確認する。失敗修正も試行・費用の台帳へ含める。[研究ループ](research-loop.md)を参照。

## Phase 6: Sealed Holdoutと昇格

採用候補の重み、前処理、feature set、neutralization、アンサンブル比率、依存関係を凍結し、candidate IDを付ける。Reviewerへ渡すsnapshotと最終評価対象が一致することを確認する。

Holdoutはfeature-only inferenceとtrusted scorerを分ける。scorerは生成Pythonやpickleを読み込まず、予測のキー・coverage・有限値を検証して採点する。

照会上限はcohort名だけでなく実際の期間・target区間・既露出履歴に紐付ける。同一artifactの再要求はcacheで処理し、変更したcandidateは別照会として扱う。予算予約と照会結果の登録を整合させ、同時要求やcrashで上限が増えないようにする。

パス、ネット取得、共有cache、ログ、memory、Reviewer資料、公式Diagnosticsから保護情報が戻らないことを点検する。アクセスを文章だけで禁じる状態では、この段階を完了としない。

合成データでは、評価側で署名と再採点結果を照合し、認可を保存した後にだけ候補IDと合否を返す経路を試した。候補用の Linux ランナーは許可された入力と合否を受け取り、評価側に置いた試験用ファイルにはアクセスできなかった。本番の研究セッションと評価環境の境界は未検証。[合否の返却手順](../.agent/holdout-research-feedback.md)

この段階は保護の開始時点ではなく、Phase 2から維持した境界に対する本格的な受入確認と、照会サービス・予算・昇格処理の完成を意味する。

合格閾値はbaseline計測等を踏まえ、Holdoutを見て候補を調整する前に決める。Reviewerの指摘、統計的な比較、運用制約をどのように機械判定へ反映するかも明示する。

## Phase 7: Numerai接続とライブ

認可を限定したcredentialで実schemaを照合し、Diagnostics、model upload、利用可能runtime、提出状態を確認する。モデルアップロードでvalidation全体の診断が作られる経路はGate側に置く。

ローカルでホスト環境のCPU/RAM/時間・ネットワーク条件に合わせた推論を検証する。具体的な制約は [Numerai接続](numerai-integration.md) の一次資料を実行時にも再確認する。

既知の遠隔IDがある要求では、提出IDまたはアップロード・実行トリガー・提出の関係を対象ラウンドで再照合できる。読み取りの観測は送信状態を変えずに台帳へ残す。[遠隔IDからの再照合](../.agent/numerai-remote-reconciliation.md)

評価環境で発行された署名付き提出準備証明は、提出担当者が保護ラベルを持たずに提出先とパッケージを確認するために使う。送信開始時は現在の露出記録を含む根拠を評価環境で再確認する。[提出準備の引き渡し](../deployment/README.md#提出準備の引き渡し)

Classic のホスト推論用モデルを送る処理は、対象ラウンドと署名付き準備証明を照合し、現在の評価条件を検証して一度だけ送信権を取得する。パッケージの PUT が成功した後にアップロード登録を呼び、返却された ID を遠隔照合の出発点にする。模擬通信で登録から台帳への記録までと、送信結果不明時に再送を止める経路を検証した。実送信には評価環境と提出環境の接続、限定認証、送信対象と割当の確認が必要になる。[モデル送信の実行計画](../.agent/numerai-model-upload-dispatch.md)

評価環境と提出環境の接続には、専用の Linux Unix ソケットを使い、双方が接続相手の非 root UID を照合する。評価側は保護台帳を保持し、提出側から指定できるのは固定要求の送信権取得と、既知のアップロードIDまたは結果不明の記録である。合成データで、分離したコンテナ間での権限取得、保護ファイルへのアクセス拒否、評価側の再起動後も同じ要求を再送しないことを確認した。[送信権を照合する手順](../.agent/numerai-upload-authority.md)

提出の CLI では、ローカルの `verify` と、Linux で評価側の送信権取得へ接続する `send` を明示する。署名・設定・パッケージの照合を共通化し、分離したコンテナでの模擬送信と、同じ要求の再実行時に再送しないことを確認した。[提出コマンドの実行計画](../.agent/numerai-submit-command.md)

upload IDを起点に、受理、validation、割当、対象roundのvalid submissionを追跡する。timeout後は既存要求の遠隔状態を照合し、不明な間は再送を止める。同じモデル枠・roundへの提出担当を一つにする。

初期はステークなしの観察を提案する。提出・実行の障害と、成熟後のモデル成績を別の監視として扱い、暫定scoreだけで短期にモデルを切り替えない。

## Phase 8: Meta-Research

まず変更案を保存しshadow比較する。モデル昇格のHoldoutとは別の研究能力suite、同じ開始モデル、data、LLM、memory snapshot、Skills、総予算で比較する。

固定のscorer、アクセス制御、予算、昇格条件は自己変更の対象外とする。採用する変更は次のrunから有効にし、進行中runの条件を混ぜない。[Meta-Research](meta-research.md)を参照。

選択と確認の隔離構成では、事前登録したイメージ・実行コード・生成入力を固定する。予算の確保と採点はホストが行う。確認ランナーは独立評価者による署名と未露出を検証してから確認課題を読み込み、専用の予算を使う。[隔離した選択ランナー](../.agent/meta-isolated-selection.md) [確認ランナー](../.agent/meta-confirmation-run.md)

確認パックを評価側に保管しながら研究IDを発行できるよう、課題IDとハッシュを比較条件に結び付けた評価者の署名付き登録資料を使う。確認の実行時には、既存の開示条件を満たした後にだけ現物を読み、登録したハッシュと照合する。正式な比較には、独立した評価者と未使用の実課題、評価環境の権限設定と実運用の検証が引き続き必要になる。[確認課題の事前登録](../.agent/meta-confirmation-commitment.md)

研究記録を使う課題では、観測期間内の平均、昇格判断、データの露出、使用量の完全性を分類する。課題形式と採点規則を事前登録し、選択と確認の記録を同じ規則で再照合する。[研究記録を使う課題形式](../.agent/meta-research-evidence-profile.md)

## 現時点の完了状況

実装・試験済み：Phase 0〜5の初期機能と合成データを使う研究ループ、実データでの学習・live推論と既露出期間の技術採点。Phase 6〜7はHoldoutと提出状態の台帳、候補・採点・パッケージの実ファイル照合を実装した。合成Holdoutでは隔離採点と独立評価者の署名を提出準備に接続した。実候補と実パッケージの来歴を照合し、受付中の公開ラウンドで予測を保存した。保護された実Holdoutの採点や実提出は未実施。Phase 8では合成課題と既露出の実研究記録で予備比較した。模擬応答を使い、選択、評価署名、未使用確認課題の実行、採点と観測使用量の再照合を試験した。

未完了：過去データの時点整合性の証明、実Holdoutの情報境界と実運用検証、昇格に足る独立reviewと証拠の検証、完全な使用量の把握と予算上限の強制、Numeraiへの実提出とremote状態の追跡、未使用の独立suiteを用いた正式なメタ比較。実候補の限定資料に対する独立reviewでは証拠不足と判定された。実データでの試行は性能評価や昇格を証明しない。個別の進捗と制約は `.agent/` のExecPlanに記録する。
