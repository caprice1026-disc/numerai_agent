# Numerai API・MCP・モデル投入の連携設計

調査基準日：2026-12-05（JST）

状態：公式文書と公開SDK実装を確認し、MCPの導入と認証設定を進めた。認証付きの読み取り試験はNumerAPIで行った。MCPの認証付き疎通、Diagnostics投入、ライブ提出の検証記録は未登録。[NumerAPIの読み取り結果](../.agent/phase-7-numerai.md)

## 1. 自動化できる範囲

データ取得からライブ成績の取得までをプログラムで連携できる。ただし、モデルの学習は自前の計算環境で実行する。Numeraiのホスト実行は、学習済みモデルから予測を作って提出する機能として扱う。[API & MCP](https://docs.numer.ai/numerai-tournament/api)、[Model Uploads](https://docs.numer.ai/numerai-tournament/submissions/model-uploads)

| 処理 | 本プロジェクトでの担当 | 接続方式の初期案 |
|---|---|---|
| 公開ファイル一覧・取得 | Data Adapter | NumerAPI |
| モデル実装 | Builder | Codex |
| 学習 | Training Runner | 自前Pythonプロセス |
| 大量の反復採点 | 固定Evaluator | ローカルPython |
| 公式Diagnostics | Promotion Gate配下 | NumerAPI、必要時GraphQL/MCP |
| モデル枠・投入状況の確認 | Deployment Adapter | Numerai MCP/GraphQL |
| 学習済みモデルの登録 | Deployment Adapter | NumerAPIまたはMCP |
| 自前推論の予測提出 | Submission Worker | NumerAPI |
| ライブ成績の記録 | Live Monitor | NumerAPI/GraphQL/MCP |
| staking | 初期計画に含めない | 研究用credentialへ権限を付けない |

LLMに任意の操作を毎回選ばせる必要はない。定期的な提出、状態の監視、再試行は、状態機械を持つPythonサービスから既知のAPIを呼ぶ。MCPは状況調査や管理操作をCodexへ提供する際に使う。

## 2. SDKで確認できたインターフェース

以下は[公式SDK実ソース](https://numerapi.readthedocs.io/en/latest/_modules/numerapi/base_api.html)で確認したメソッド。実装時には採用するNumerAPI版を固定し、その版のsignatureと応答を検証する。

| 操作 | メソッド | 返却・扱い |
|---|---|---|
| データ一覧 | `list_datasets(round_num=None)` | 公開ファイル名の配列 |
| データ取得 | `download_dataset(...)` | 取得先・roundを明示して利用 |
| アカウントのモデル | `get_models()` | 名前とモデルIDの対応 |
| 予測の提出 | `upload_predictions(...)` | submission ID |
| 診断を依頼 | `upload_diagnostics(...)` | diagnostics ID |
| 診断結果を読む | `diagnostics(model_id, diagnostics_id=...)` | 状態と結果 |
| pickleを登録 | `model_upload(...)` | model upload ID |
| 対応データ版 | `model_upload_data_versions()` | 名前とIDの対応 |
| 対応runtime | `model_upload_docker_images()` | 名前とIDの対応 |
| roundの設定 | `list_rounds(...)` | roundとscore configuration |

**前の会話の訂正：診断取得は`diagnostic()`ではなく`diagnostics()`である。** READMEやdocstringに古い単数形の例が残っていたため、実メソッド定義を基準にする。モデルのpickle登録にもSDKの`model_upload()`があり、MCPだけが唯一の方法ではない。

### 呼び出し形の参考

以下は接続を実行した記録ではない。`napi`、入力予測、モデルID、runtimeは、実装側で管理する前提の説明例である。

```python
diagnostics_id = napi.upload_diagnostics(
    df=validation_predictions,
    model_id=model_id,
)

# 完了を待つ処理ではない。状態を確認し、未完了なら別途pollする。
result = napi.diagnostics(
    model_id,
    diagnostics_id=diagnostics_id,
)

upload_id = napi.model_upload(
    "predict.pkl",
    model_id=model_id,
    data_version="v6.0",
    docker_image=selected_runtime,
)
```

SDKの診断queryには旧metricの欄が残る。v6のneutral指標がどのfieldへ返るかは、実装時にGraphQL schemaやMCP、実応答で照合する。「呼び出せるメソッドがある」ことと「最新指標をそのまま取得できた」ことを分ける。

## 3. データ取得を研究プロセスから分離する

公開データを取れるData Adapterと、モデルを改良する研究環境を分ける。Data Adapterは次を行う設計とする。

1. 対象トーナメントとroundを確定する。
2. 利用可能なファイル一覧を取得する。
3. 必要なファイルを取得し、schemaとhashを記録する。
4. 成熟条件とsplit manifestに従って、各用途へ渡す情報を作る。
5. 研究環境へ許可されたsnapshotだけを提供する。

研究エージェントに自由な全データ取得を許すと、内部Holdoutの公開targetを再取得できてしまう。MCPの`list_datasets`を許すか、実ファイルのdownload経路を許すかは、研究環境の境界と合わせて決める。[検証とHoldout](evaluation-and-holdout.md)

## 4. Numerai MCPの接続

公式endpointは`https://api-tournament.numer.ai/mcp`。公式DocsにはStreamable HTTP接続、Codex向けインストーラ、手動設定が案内されている。[API & MCP](https://docs.numer.ai/numerai-tournament/api)

手動設定の形は以下である。

```toml
[mcp_servers.numerai]
url = "https://api-tournament.numer.ai/mcp"

[mcp_servers.numerai.env_http_headers]
Authorization = "NUMERAI_MCP_AUTH"
```

`NUMERAI_MCP_AUTH`には`Token PUBLIC_ID$SECRET_KEY`形式の値を設定する。コードや設定ファイルへ実際のsecretを埋め込まず、実行環境から供給する。シェルで文字列を扱う場合には`$`の展開に注意する。

公式インストーラのURLは[install-mcp.sh](https://numer.ai/install-mcp.sh)。文書作成後に利用者の環境で認証設定が進められた。導入方法と、研究セッション・Deploymentなどの実行主体ごとの接続設定は[Codex実行基盤](codex-runtime.md)と整合させる。

### 文書上で確認できたMCPツール

| ツール | 公式AGENTS/Skillの説明にある役割 |
|---|---|
| `check_api_credentials` | 認証とscopeの確認 |
| `create_model` | モデル枠の作成 |
| `upload_model` | pickleの登録・検証・割当等 |
| `get_model_profile` | モデル情報 |
| `get_model_performance` | 成績 |
| `get_leaderboard` | ランキング |
| `get_tournaments` | 大会一覧 |
| `get_current_round` | 現在のround |
| `list_datasets` | データファイル一覧 |
| `run_diagnostics` | 過去予測の診断 |
| `graphql_query` | 汎用GraphQL |

出典：[公式AGENTS.md](https://github.com/numerai/example-scripts/blob/master/AGENTS.md)、[Model Upload Skill](https://github.com/numerai/example-scripts/blob/master/numerai/agents/skills/numerai-model-upload/SKILL.md)

この一覧は**公開文書の確認結果**である。実際に接続したサーバーの`tools/list`、引数schema、権限、戻り値を確認した結果ではない。特にupload Skillは本文と図でPUT手順の表現に差があるため、`put_file`というoperationの存在を未確認のまま実装へ固定しない。

## 5. 予測提出とModel Uploads

### 5.1 自前推論から予測を提出する

現在の `deployment.provenance.VerifiedDeploymentLedger` は、提出準備と送信開始の前に、候補・評価データ・基準モデル、特徴量専用 Docker 推論からの採点記録、独立レビューの署名、候補とパッケージの来歴を検証する。無効な照会や根拠が不足する要求は拒否する。`DeploymentLedger` 単体での提出準備と送信開始は拒否される。両方とも状態の記録までを行う。分離採点の試験には合成データを使用した。過去データの時点整合性と、本番の OS 権限の分離は未検証。

評価環境で発行した署名付きの提出準備証明を受け取ると、保護ラベルや台帳を持たずに提出先とパッケージを照合できる。証明の対象は発行時点の準備で、送信開始時には評価環境で現在の根拠を再確認する。[引き渡し手順](../deployment/README.md#提出準備の引き渡し)

`deployment.probe_binding` は、保存済みの隔離 package job の入力・固定コード・image・実行条件・出力を照合してから候補と package を結び付ける。後の照合でも元の記録とファイルを再検査する。由来の記録がない旧 package は自動的に信頼せず、local build の場合は同じ入力と runtime で作り直して登録する。これはモデルの昇格や送信の許可ではない。

自前環境でlive特徴量から推論し、予測だけを送る。モデルと実装を自分の環境へ置ける。APIの認証・期限確認・推論・提出・失敗時の復旧を、自前のSubmission Workerが管理する。[Submissions](https://docs.numer.ai/numerai-tournament/submissions)

v6の公式提出例は、`numerai_ticker`に整合した予測をrank化し、`prediction`列として保存する。学習時の正確な特徴量順序を再利用する。

SDKへDataFrameを渡す場合、確認した実装はCSV化で`index=False`を使う。必要な識別子がindexにしかない状態で送らない。CSV出力とDataFrame直接送信の両方について、最終的な列と識別子を検査する。[SDK実ソース](https://numerapi.readthedocs.io/en/latest/_modules/numerapi/base_api.html)

### 5.2 Model Uploadsで推論を委託する

学習済みモデルを含むpickleを登録し、Numerai側でlive推論と提出を行ってもらう。公式のcallable契約は、`predict(live_features, live_benchmark_models)`が入力indexに整合した予測DataFrameを返す形式である。モデル・特徴量一覧・必要な処理を自己完結させる。[Model Uploads](https://docs.numer.ai/numerai-tournament/submissions/model-uploads)

初期の梱包条件案は次のとおり。

- 学習時と同じ特徴量一覧、順序、前処理を使う。
- 出力に所定の`prediction`列と対象全行を含める。
- 研究リポジトリ内の独自moduleの存在に依存させない。
- 不要な訓練データや実験履歴をpickleへ混入させない。
- 対応Python・依存パッケージ・runtime imageを固定する。
- 対応する公式コンテナで代表的な全銘柄日の推論を検査する。

公式runtimeとローカル検査方法は[Numerai Predict](https://github.com/numerai/numerai-predict)にある。古いSkillに書かれた特定Python版を、現在の唯一の選択肢として固定しない。

### 5.3 ホスティング資源

調査時点の公式標準条件は、**1 CPU、4GB RAM、実行時間10分、Internet接続なし**。10分にはqueue待ち時間を含めない。運用前には再確認する。[Model Uploads](https://docs.numer.ai/numerai-tournament/submissions/model-uploads)

モデルを学習できたことだけでは、この推論環境で動くことは証明されない。初期の小さなLightGBMを、学習後の梱包・依存一致・推論メモリまで含めて扱う。

ラウンド1413では、固定候補に7,026銘柄の全1,040特徴量と公式ベンチマークを渡し、公式ソース由来のローカルイメージで予測CSVを再現した。通信なし、1 CPU、4 GB以下の条件で、コンテナの実行時間とピークメモリも測定した。本番ホストの実行は未確認。[全特徴量と公式ベンチマークでの推論](../.agent/prospective-live.md#全特徴量と公式ベンチマークでの推論)

### 5.4 1つのモデル枠の提出担当を決める

公式Submissionsでは、同じ提出窓内の最新のvalid submissionが採点対象として選ばれる。したがって、ホスト推論と自前CSV提出が同じモデル枠へ並行して送ると、意図した予測と異なるものが選ばれ得る。[Submissions](https://docs.numer.ai/numerai-tournament/submissions)

このプロジェクトでは、モデル枠・roundごとの提出担当を1つに定める案とする。これは「サービスがあらゆる併用を禁止している」という主張ではなく、競合を防ぐ運用設計である。切替時には、既存の自動実行・webhook・割当状態と、最終的に選択されたsubmissionを確認する。

## 6. アップロードの完了を状態で確認する

公式MCP Skillは、upload認可の取得、署名付きURLへのPUT、登録、検証確認、モデル枠への割当という手順を説明している。SDKの`model_upload()`も署名付きURLへの送信と登録を行い、IDを返す。[Model Upload Skill](https://github.com/numerai/example-scripts/blob/master/numerai/agents/skills/numerai-model-upload/SKILL.md)、[SDK実ソース](https://numerapi.readthedocs.io/en/latest/_modules/numerapi/base_api.html)

プロジェクト内部では、次を別の事実として記録する。

| 段階 | 証拠として保存するもの |
|---|---|
| artifactの確定 | model hash、環境、対応データ版 |
| ファイル送信 | 送信対象、受付情報、失敗時の原因 |
| 登録 | remote upload ID |
| 検証成功 | remote statusと結果取得時刻 |
| 割当 | model IDとupload IDの対応 |
| ラウンド提出 | round ID、submission ID、提出時刻 |
| 提出の受理・選択 | 対象roundで実際に採点へ選ばれた状態 |

内部の状態名は独自の設計であり、Numeraiのraw status名へ無条件に置換しない。外部のstatusとその原文も保持する。

### 再試行

- read-only照会と、モデル作成・登録・割当等のmutationを区別する。
- timeout時に「実行されていない」と決めず、remote IDと実状態を照合する。
- 診断やモデル枠を無制限に重複作成しない。
- 再試行回数・待機時間・総期限をOrchestratorの予算へ含める。
- 再起動後もmodel・upload・round・submissionの対応から復旧する。

## 7. Diagnostics

現行Scoring Docsでは、v6の過去予測は`numerai_ticker`・`date`と`prediction`または`signal`を使う形式で受け付け、neutral correlation、BMC、neutral churn等の診断を返すとされる。未成熟targetを必要とする採点は対象外となる。[Scoring](https://docs.numer.ai/numerai-tournament/scoring)

実装では以下を確認する。

1. 送信したtarget・期間・coverageを、local manifestへ記録する。
2. uploadで返るdiagnostics IDを保存する。
3. そのIDを指定して結果をpollする。
4. 完了・失敗・未完了を明確に区別する。
5. 採点に使われた日付と指標の意味を照合する。
6. local指標と同じ条件で比較できるものだけを比較する。

Model Uploadsは自動Diagnosticsも生成する。内部Holdoutを含む全期間診断の結果は、集計値でも研究側へ返すと適応を生む。このため、Diagnosticsの実行・取得はGate側に置き、反復研究は管理されたResearch Validationのローカル採点を使う。[検証とHoldout](evaluation-and-holdout.md)

## 8. 認証情報とscope

公式APIには、予測・pickleのupload、過去提出のdownload、提出履歴、ユーザー情報、stakingなどのscopeがある。MCP用keyの標準作成では複数scopeが選ばれるため、それを研究エージェントへそのまま配る設計にはしない。[API & MCP](https://docs.numer.ai/numerai-tournament/api)

| コンポーネント | 権限の初期案 |
|---|---|
| Research / Builder / Evaluator | 提出credentialを持たせない |
| 固定採点器 | Numeraiのwrite権限不要 |
| Data Adapter | 公開データ取得に必要な範囲 |
| Live Monitor | 必要な成績・履歴のread権限 |
| Deployment Adapter | uploadと状態確認に実際に必要な最小scope |
| Meta-Research | 本番の提出credential・Holdout labelを持たせない |

各operationに必要な正確なscopeは、採用schemaとcredentialで確認する。モデル枠の作成やアカウント情報の取得まで、upload scopeだけで必ず済むとは仮定しない。

MCPのupload toolを隠しても、write可能keyと汎用`graphql_query`が見えるなら、同じ操作へ到達できる可能性がある。toolの一覧、credential、環境変数、設定の継承を一体として制限する。既存のglobal設定を無条件に継承しない。[Codex実行基盤](codex-runtime.md)

初期はstaking scopeを付与しない。研究・提出の認可が、資金を使ったstakingの認可へ自動的に拡張されることもない。

## 9. ライブ監視

ライブの運用監視とモデル性能評価を分ける。

ローカルのライブ採用記録は、対象ラウンドの選択済み提出と件数を照合し、登録済みの運用者がパッケージと根拠資料に署名した後に更新する。研究上の採用は別の履歴で確認できる。ライブ採用の操作は既存の遠隔状態を観測した結果の記録に限る。[採用台帳の実装](../.agent/model-selection-ledger.md)

| 分類 | 観察するもの |
|---|---|
| 運用 | データ公開、submission欠落、失敗、推論時間、使用データ版 |
| 整合性 | モデル版、round、対象銘柄、提出ID、選択された予測 |
| 成績 | 暫定/確定、指標のversion、target、roundのscore configuration |
| 研究へのfeedback | 成熟した結果、対象期間、以後の選定履歴 |

提出窓や採点期間は各roundの設定を取得する。過去の曜日・時刻表だけでschedulerを固定しない。60営業日targetの結果が確定する前に、短期間の上下だけでモデルを頻繁に切り替える運用は初期案に含めない。[Submissions](https://docs.numer.ai/numerai-tournament/submissions)、[Scoring](https://docs.numer.ai/numerai-tournament/scoring)

未ステークの予測も採点されるため、最初のライブ観察にstakingは必須ではない。[公式FAQ](https://docs.numer.ai/numerai-tournament/faq)

## 10. 公式Skillsを取り込む際の差分

公式の`numerai-model-upload`は梱包・runtime確認・投入手順の参考になる。一方、`numerai-experiment-design`にはv5.3、Ender20、BMC、複数設定をplateauまで反復する指示が残っている。[実験設計Skill](https://github.com/numerai/example-scripts/blob/master/numerai/agents/skills/numerai-experiment-design/SKILL.md)

このプロジェクトでは、v6、CORRから始める主目的、固定予算、Holdoutの閲覧境界に合わせて手順を版管理する。上流の文書を読むことと、その全指示を現在の実行規約として採用することを区別する。詳細は[Skills](skills.md)を参照。

## 11. 最初の接続検証で確かめること

1. 採用NumerAPI版と、公開データ一覧の取得。
2. 必要ファイルとtarget・feature・キーのschema。
3. MCPの実tools/listと必要operationのschema。
4. v6 Diagnosticsの実際のfield・status・coverage。
5. 対応runtimeとモデル投入データ版。
6. 制限したcredentialで可能な操作と拒否される操作。
7. 署名付きupload、登録、割当、対象roundの提出受理の対応。
8. timeout・重複・再起動を扱うadapterの状態管理。

これらは未実施の実装工程である。現在の資料は、接続済み・デプロイ済み・ライブ動作確認済みという報告ではない。

## 関連文書

- [Numeraiの概要](numerai-overview.md)
- [データ・評価指標](data-and-metrics.md)
- [検証とHoldout](evaluation-and-holdout.md)
- [アーキテクチャ](architecture.md)
- [Codex実行基盤](codex-runtime.md)
- [実装計画](implementation-plan.md)
