# Linux の評価・提出プロセス間で送信権を照合する

この ExecPlan は `PLANS.md` に従って更新する。

## 目的

提出側が保護台帳、Holdout ラベル、レビュー資料を受け取らずに、Classic の固定モデルを送るための権限を評価側へ確認できるようにする。評価側は現在の採点、承認、露出とパッケージを保護台帳で確認し、対象の要求だけに送信権を発行する。二つの Linux コンテナと模擬通信で、アクセスできる情報と操作を実際に確認する。

## Progress

- [x] (2026-12-05 10:24Z) 送信ライブラリの権限取得契約と、Linux のローカルソケットで接続相手を確認する方法を調べた。
- [x] (2026-12-05) 評価側のコマンド、提出側の接続処理、操作と送信要求の制限を実装した。
- [x] (2026-12-05) Linux の非 root の評価・提出プロセスを分離し、許可した通信、対象外の UID と要求の拒否、保護ファイルへのアクセス境界を合成データで確認した。
- [ ] 実環境の UID、グループ、保護ファイル、限定認証を配備し、承認済みの送信対象で動作を確認する。

## Surprises & Discoveries

提出準備証明だけで、発行後の露出や評価台帳で現在も送信できるかは分からない。評価側が最新の照会状態を検証し、提出側は送信権の結果だけを受け取る接続が必要になる。ローカルのファイルパスを持つ Unix ソケットでは、Linux カーネルが `SO_PEERCRED` を通じて接続相手の UID を返す。UID は Linux 上で実行主体を表す数値で、JSON の自己申告から取得する必要がない。[Linux の Unix ソケット仕様](https://man7.org/linux/man-pages/man7/unix.7.html)

## Decision Log

2026-12-05。評価側と提出側に相異なる非 root の UID を固定し、双方が接続のたびに `SO_PEERCRED` で相手の UID を設定値と照合する。専用の共有ディレクトリに Unix ソケットを置き、接続を許可するグループに対してソケットのモードを `0660` とする。このモードではソケットの所有者とグループに読み書きの権限を付ける。評価側はソケットを置くディレクトリを管理し、グループとその他のユーザーにはディレクトリの変更権限を与えない。[Linux の Unix ソケット仕様](https://man7.org/linux/man-pages/man7/unix.7.html)

許可する操作は、あらかじめ指定した１件の要求に対する送信権の取得、確認済みアップロードIDの記録、結果不明の記録とする。JSON の１メッセージは改行を含めて64 KiBまでとし、送受信にはタイムアウトを設ける。送信権の判定は既存の `VerifiedDeploymentLedger` と `claim_upload` を使い、現時点の保護証拠を評価側で検証する。

## Outcomes & Retrospective

通常のテストは27.846秒で267件中235件が成功し、32件をスキップした。Docker の隔離試験は9.581秒で１件成功した。評価側の UID は10001、許可された提出側は65534、同じグループを持つ拒否対象は65533で、共有 GID は11000とした。評価側と提出側はループバックだけを持ち、提出側には共有ソケット用の名前付きボリュームを読み取り専用でマウントした。ソケット以外の評価側の台帳、合成ラベル、試験用ログは提出側から開けなかった。

提出側が一時鍵で署名された準備証明を照合し、ソケット経由で送信権を取得した。模擬送信によるアップロードIDは評価側の台帳に一度だけ記録された。評価側を正常終了して再起動しても追跡状態を保持し、同じ提出側の再実行で模擬通信は発生しなかった。対象外の要求ID、誤った評価側UID、許可していない提出側UIDからの操作を拒否した。評価側の CLI の引数は `--help` で確認し、Windows での起動は共通の操作エラーになった。

この試験は合成台帳を使って、実際に分離したプロセス間の権限と記録を確認した。隔離採点とレビューの検証を伴う送信権取得は別の Docker 試験で確認済みである。実環境では UID とグループ、評価環境へのアクセス制御、提出側の限定認証を配備し、実アップロードを検証する。[保護台帳の送信権試験](numerai-model-upload-dispatch.md)

## Context and Orientation

`deployment/model_upload.py` の `send_model_upload` は、提出側で準備証明とパッケージを照合し、送信権を取得できた場合にだけ送信する。`evaluation/deployment_claim.py` は、保護された `VerifiedDeploymentLedger` に対して１回だけ送信権を確定する。これまでの模擬送信で確認した PUT、登録、照合待ちの扱いはそのまま利用する。[モデル送信の実行計画](numerai-model-upload-dispatch.md)

`evaluation/upload_authority.py` は評価側で既存の保護台帳を開く。`deployment/authority.py` の `UploadAuthorityClient` は、提出側から評価側へ決められた操作を問い合わせる。両環境のあいだで共有するのはソケットの専用ディレクトリであり、提出側に署名付き準備証明、検証用の公開鍵と固定パッケージを置く。保護台帳と採点・レビュー資料は評価側で管理する。

## Plan of Work

評価側の `python -m evaluation.upload_authority` を非 root で起動し、既存の保護台帳とレビュー検証に必要な資料、許可する要求ID、提出側UIDを指定する。ソケットを専用の共有場所に作成し、許可した UID との接続に限り、上限を設けた JSON を処理する。対象外の要求ID、未定義の操作、無効な通信を拒否する。返答は操作の成否だけに絞り、台帳や保護資料の詳細は評価側で扱う。

提出側は、別途固定した評価側UIDを指定して `UploadAuthorityClient` を生成する。クライアントを `send_model_upload` に渡し、署名とパッケージの照合、対象ラウンドの検査、送信権の取得、模擬アップロード、遠隔 ID の確定を一度通す。評価側は、送信権を承認する段階で、現在の採点記録とパッケージ、既知の露出を再照合する。

## Concrete Steps

評価側の Linux プロセスで使う引数は次の順とする。`REVIEWER_PUBLIC_KEY`、`REVIEW_EVIDENCE`、`REVIEW_SIGNATURE` は、その要求の独立レビューに使った評価側のファイルである。提出側では、`UploadAuthorityClient(socket_path, expected_evaluator_uid)` に同じソケットのパスと評価側の UID を渡す。

    python -m evaluation.upload_authority REGISTRY REQUEST_ID SOCKET_PATH ALLOWED_SENDER_UID REVIEWER_PUBLIC_KEY REVIEW_EVIDENCE REVIEW_SIGNATURE

リポジトリルートで仮想環境を使い、`NUMERAI_DEPLOYMENT_RECEIVER_IMAGE` にローカルにある Linux イメージを設定する。イメージの構築手順は署名付き引き渡しと共通である。評価側のコンテナには合成の台帳と試験用の保護ファイルを、提出側には合成パッケージと準備証明を渡す。Unix ソケット用のディレクトリを共有し、両コンテナの外向きネットワークを遮断する。アップロードは送信側の模擬通信で扱う。[受取用イメージの準備](deployment-signed-handoff.md#concrete-steps)

    $env:NUMERAI_DEPLOYMENT_RECEIVER_IMAGE = 'numerai-deployment-receiver:local'
    .\.venv\Scripts\python.exe -X utf8 -B -m unittest discover -s tests -p test_upload_authority_isolation.py -v

## Validation and Acceptance

相互の UID が一致する場合だけ、対象要求の送信権が一度取得できることを確認する。別 UID、別の要求ID、未定義の操作、上限を超える入力、応答が途切れた通信を検証し、誤った権限や再送につながらないことを確かめる。評価側で資料が変わったり、後から露出が判明したりした場合は、送信権を発行しない。

２コンテナの試験では、提出側が Unix ソケットを通じて送信権を取得し、模擬応答のアップロードIDを評価側の台帳に記録する。提出側と同じ実行環境から評価側の SQLite、ラベル、レビュー資料に到達できないことを確認する。評価側からも提出側の通信を代行できる認証は共有しない。試験で指定した UID、マウント、ネットワークの条件を結果とともに記録する。

## Idempotence and Recovery

送信権の返答が失われた場合は、送信側がその返答を受け取るまで外部登録を開始せず、評価側の照会状態を確認する。送信権を取得した要求は、応答が不明でも `sending` または `unknown` として保護台帳に残す。同じ要求に新たな送信権を発行せず、確認済みのアップロードIDがある場合は既存の照合手順で追跡を続ける。ソケットを再起動しても保護台帳の状態を引き継ぐ。

## Artifacts and Notes

試験用の台帳、証拠ファイル、公開鍵、パッケージは一時領域で用意する。実データと実認証の配備は、評価側と提出側の所有者、UID、グループ、ディレクトリ権限を確認してから行う。

## Interfaces and Dependencies

評価側は `python -m evaluation.upload_authority`、提出側は `deployment.authority.UploadAuthorityClient` を `deployment.model_upload.send_model_upload` と組み合わせる。通信は Linux のファイルパスで接続する Unix ソケットと、カーネルが返す相手プロセスの認証情報を使う。送信権と照合は現在の SQLite 台帳と既存の OpenSSH 署名検証を使う。[Linux の Unix ソケット仕様](https://man7.org/linux/man-pages/man7/unix.7.html)

2026-12-05 の更新では、Linux コンテナでの相互 UID 照合、合成送信、評価側再起動後の状態確認を追記した。

提出側からこのソケットに接続するコマンドは、署名済みの内容をローカルで検査する `verify` と、送信を明示する `send` を備える。[提出コマンドの使い方](numerai-submit-command.md)
