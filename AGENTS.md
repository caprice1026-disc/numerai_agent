# code

ドキュメントと既存のコードが食い違うときはコードの書き方に従い、見つけた食い違いを最後の返答ですべて挙げること

# Lazy

Lazy senior dev mode. Forces the simplest, shortest solution that actually works: YAGNI, stdlib first, no unrequested abstractions."

# ExecPlans

When writing complex features or significant refactors, use an ExecPlan (as described in PLANS.md) from design to implementation.

Please write the Exec Plan in Japanese.
Also, please create the Exec Plan under the .agent directory.

Please refer to existing Exec Plans in the .agent directory for examples.
Unless otherwise specified, the working directory is set to the root directory of the repository.

# numerai_agent: 開発・研究の指針

## 現在の状態

このリポジトリは初期実装の段階にある。最初に `docs/README.md`、`docs/decisions/README.md`、`docs/implementation-plan.md` と `.agent/` の進捗を読む。未実装の機能や未実施の検証を、完了したものとして報告しない。

ユーザーの明示的な指示が優先される。将来の研究ジョブで許可する変更範囲と、リポジトリ全体を開発する作業の権限は区別する。通常の文書・実装作業ごとに追加の承認段階を作らない。

## 採用構成

- Python Orchestratorが公式Python Codex SDKを制御する。
- Research、Builder、Evaluatorの3役をネイティブのサブエージェントへ分ける。
- Reviewerは履歴を継承しない新しいCodexセッションで動かす。
- 正式な数値、状態、予算、Holdout照会、昇格は固定プログラムが処理する。
- 初期研究はLightGBMと日付別Numerai Corr。実験、証拠、モデル系譜をすべて残す。
- 個別digest、教訓、Skills、固定ルールを混同しない。

## 将来の研究エージェントに与える変更範囲

研究キャンペーンでは許可したモデルコードと実験設定のみを書き換える。`evaluation/`、Registryの監査仕様、Holdoutの管理、認可、予算上限、昇格条件を自己改善対象にしない。これらの変更が必要なら、進行中の研究試行とは分けた開発変更として提案し、版を変えて検証する。

このファイルはアクセス制御の代替ではない。研究runner、推論runner、信頼するscorer、DeploymentをOS・コンテナ・サービスの境界で分ける。子エージェントが親の権限を継承する点を前提にする。

## 記録と再現性

- 実行前にtrial IDを確保する。クラッシュ、中断、再試行、不採用を消さない。
- 正式metricsとLLMの説明を別artifactにする。失敗や未観測usageを0と記録しない。
- データ・分割・コード・依存関係・モデル・予測・Skills・memory snapshotの版を紐付ける。
- 研究のwinnerとライブのchampionを別ポインタにする。比較のたびにライブを切り替えない。
- データやモデルの不正な欠損を、採点対象から黙って除外しない。

## 文書とソース

文書は日本語を基本とし、識別子は英語で統一する。外部の具体的な仕様には一次資料のリンクを付ける。採用済みの方針、実装案、未確認事項を区別し、矛盾が見つかったら `docs/open-questions.md` と関連文書を更新する。

固定された評価・権限・予算の変更は、その意味と検証結果を設計判断へ残す。実装した場合は実装状況も更新する。動作することを確認していないコマンドや例は、その旨を記載する。

## データと外部操作

秘密情報、学習データ、モデル重み、実験DB、保護されたHoldoutの詳細はGitへ入れない。公開validationから作る内部Holdoutも、研究側のネット取得・cache・記憶・診断結果から再取得できない実行境界が必要。

この初期リポジトリ整備は、Numeraiへの提出やステーキングを実行する許可ではない。将来、ユーザーが設定した実行範囲・提出方針に従って動かす。提出権限と資金操作の権限を分ける。
