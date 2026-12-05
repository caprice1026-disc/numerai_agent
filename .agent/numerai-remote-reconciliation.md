# Numeraiの既知の遠隔IDから提出を再照合する

この ExecPlan は `PLANS.md` に従って更新する。

## 目的

段階7で、提出要求に記録した遠隔IDを、対象モデル・ラウンドの読み取り応答と結び付ける。アップロード経由の処理では実行トリガーを間に入れ、同じモデルへの別の提出と取り違えない。送信結果が不明なときは記録を保ち、新たな送信を行わない。

## Progress

- [x] (2026-12-05) 公開GraphQLの提出、アップロード、トリガーの型と関連フィールドを確認した。
- [x] (2026-12-05) 遠隔IDと対象ラウンドを照合し、提出台帳へ観測を保存する経路を追加した。
- [x] (2026-12-05) 提出・アップロード経由、競合、未観測、台帳の再実行を検証した。

## Surprises & Discoveries

既存のモニターはモデルとラウンドに対する集約を返す。公開スキーマでは、アップロードの `triggers` にアップロード、ラウンド、提出のIDがあり、提出側にも `triggerId` がある。これらの参照を双方で確認して、モデルに存在する他の選択済み提出と区別できる。

## Decision Log

新しい要求では `spec.remote_kind` に `upload` または `submission` を設定し、既存の `record_remote_id` が確認済みの遠隔IDを保持する。ラウンドに期待する件数は `spec.expected_tickers` に固定できる。照合機能は読み取りとローカルへの観測記録を行い、送信要求の状態を進めたり再送したりしない。受理件数の確認は、レスポンスに現れた件数までを対象にする。アップロードの実行状態文字列は原文を保持する。

## Context and Orientation

`deployment/numerai.py` がモデルで絞ったGraphQLの読み取りを行う。`deployment/reconciliation.py` が要求、アップロード、トリガー、提出、ラウンドを照合する。`deployment/ledger.py` が整合した観測をSQLiteへ保存する。送信とスコア監視の流れは [Numeraiの提出状態](phase-7-numerai.md) にある。

## Plan of Work

GraphQLに公開済みの識別子を追加する。提出IDからは同じラウンドのレコードを直接確認する。アップロードIDからはトリガーと提出を相互に照合する。保存時には遠隔IDを含む要求の条件が読み取り開始時と同じか、SQLiteの書き込みトランザクションで再確認する。

## Concrete Steps

ローカル台帳の提出要求を作るとき、遠隔IDの種類を `spec.remote_kind` に登録する。件数照合をする場合は、そのラウンドの期待銘柄数を `spec.expected_tickers` に記録する。実行時点ですでに分かっている遠隔IDは既存の `record_remote_id` が台帳に保存する。照合は同じ台帳と既存要求に対して呼び出す。

    .\.venv\Scripts\python.exe -X utf8 -B -m deployment.reconciliation <提出台帳> <要求ID> <観測ID>

既知の遠隔IDを照合する場合のみ、呼び出し元のNumerAPI認証を使う。アップロード経由の場合は、アップロードの割当先、トリガーのアップロード・ラウンド・提出IDと、提出が返すトリガーIDを照合する。`selected_with_matching_counts` は、確実に関連付いた選択済み提出で、受理・送信件数が登録値と一致した観測を表す。個別銘柄の集合、パッケージのバイト列、支払確定には別の資料が必要になる。アップロードは提出を生成する別の処理として扱う。[Numeraiのモデルアップロード](https://docs.numer.ai/numerai-tournament/submissions/model-uploads)

合成応答で照合を検証するには、リポジトリルートで `python -m unittest discover -s tests -p test_remote_reconciliation.py -v` を実行する。

## Validation and Acceptance

模擬応答で、直接の提出とアップロード経由の提出で対象IDが照合できることを確認する。ラウンドやトリガーが違うとき、選択済み提出が競合するとき、期待件数が未設定または一致しないときは、それぞれの観測状態を記録する。送信要求を新規登録せず、APIの書き込みも行わない。

## Idempotence and Recovery

同じ観測IDで同じ応答を繰り返し記録しても観測は増えない。応答が変わった後は新しい観測IDを使う。遠隔IDが不明な場合は読み取り結果から勝手に割り当てず、送信側の確実な結果を待つ。

## Outcomes & Retrospective

合成応答で、直接の提出IDと、アップロードから両方向にたどれるトリガーの経路を確認した。ID・ラウンドが違う応答、競合する選択済み提出、件数の不一致を区別した。同じ観測IDの再送で重複せず、遠隔IDの登録後に届いた古い観測は拒否した。CLIの一時台帳試験では、遠隔IDが不明な要求を記録し、APIを呼ばず要求状態を保持した。

公開GraphQLで確認したのは `V2Submission`、`ComputePickleUpload`、`ComputePickleTrigger` の型と関連フィールドである。認証付きの非空応答、実送信、遠隔側の終端状態は未検証。

追記（2026-12-05） 遠隔IDの照合と台帳保存、公開スキーマと合成応答での確認を記録した。
