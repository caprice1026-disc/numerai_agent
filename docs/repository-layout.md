# リポジトリ構成

以前の構成案を維持し、`docs/` を追加する。ユーザーが作成したリポジトリには開発テンプレートがあるため、その指針・ライセンスを引き継ぎ、文書と各ディレクトリのREADMEを追加する。動かないアプリや未確認の設定を完成実装のように置かない。

## ルートと各ディレクトリ

| パス | 責務・予定する内容 | 初期状態 | 将来の研究Agentによる変更 |
|---|---|---|---|
| `README.md` | プロジェクトの入口、構成図、文書案内 | 作成 | 設計変更として扱う |
| `AGENTS.md` | 開発・研究の指針、固定境界 | 作成 | キャンペーン中の自己変更対象外 |
| `PLANS.md` | 個別の複雑な機能・改修で使うExecPlanの作成規則 | 既存テンプレートを維持 | 研究runの自己変更対象外 |
| `.agent/` | 日本語の個別ExecPlanを将来置く場所 | 未作成。対象機能の開発時に作成 | 開発計画として管理 |
| `LICENSE` | ユーザーが選択したMIT License | 既存ファイルを維持 | 研究runの変更対象外 |
| `.env.example` | 環境変数の記入例を将来置くファイル | 既存の空ファイルを維持 | 実credentialは記入しない |
| `program.md` | 現在のキャンペーン目的、探索範囲 | 設計テンプレート | 事前固定した範囲のみ |
| `docs/` | 全体設計、根拠、採用判断、実装計画 | 文書一式 | 知見の提案。固定仕様変更と区別 |
| `.codex/agents/` | Research / Builder / Evaluatorのrole TOML | READMEのみ | 版固定。改善は別runで比較 |
| `.agents/skills/` | 8種類の再利用手順 | READMEのみ | Meta-Researchの候補変更として扱う |
| `orchestrator/` | SDK adapter、状態遷移、予算、job管理 | READMEのみ | 固定部分の自己変更対象外 |
| `research/` | 出典、仮説、実験計画の管理コード | READMEのみ | 許可範囲内 |
| `models/` | LightGBM、特徴量、前処理、推論コード | READMEのみ | 主な変更対象 |
| `evaluation/` | splitter、公式scorer adapter、予測検査、Gate | READMEのみ | 自己変更対象外 |
| `registry/` | schema、単一writer、artifact参照、照会台帳 | READMEのみ | 正本の直接書換不可 |
| `memory/` | digest、教訓、検索、出典・反例の管理 | READMEのみ | 許可されたビューへ提案 |
| `deployment/` | NumerAPI/MCP adapter、提出、remote状態照合 | READMEのみ | 研究Agentの直接操作対象外 |
| `monitoring/` | 提出欠落、実行障害、確定ライブ成績 | READMEのみ | 許可された分析のみ |
| `meta_research/` | プロンプト・記憶・探索手順の候補、比較 | READMEのみ | 将来の専用run |
| `configs/` | campaign、runtime、scoring、budget policy | READMEのみ | 探索設定と保護policyを区別 |
| `contracts/` | Hypothesis / Experiment / Metrics / Review等のschema | READMEのみ | 互換性を検証する開発変更 |

`orchestrator/` 等をPython packageにするか、将来 `src/numerai_agent/` へ集約するかは、import構成を決める段階で判断する。現在の構成案を勝手に全面改編しない。

`.agent/`は実装計画の置き場、`.agents/skills/`は再利用する手順の置き場であり、別の用途である。既存AGENTS.mdの「コードとの不一致を報告する」「YAGNI・stdlibを優先する」「複雑な機能では日本語ExecPlanを使う」という指針に、プロジェクト固有の研究方針を追記する。`.gitignore`も既存のPython用ルールへ研究artifact・credential等の除外を追加する。

## 添付図との対応

| 図のブロック | 主な実装先 | 補足 |
|---|---|---|
| Research Director | `orchestrator/`, `configs/` | 研究目標・進捗・予算。LLMへ最終的な数値判定を任せない |
| Research Agent | `.codex/agents/`, `research/` | 論文・過去知識から仮説を作る |
| Builder Agent | `.codex/agents/`, `models/` | 隔離したworktree/snapshotで変更 |
| Evaluator | `evaluation/` | 固定プログラム。Evaluator Agentは結果の解釈担当 |
| Reviewer Agent | `orchestrator/` と専用設定 | 新規Codex session。凍結した資料でレビュー |
| Experiment Registry | `registry/` | 計画登録から全段階を記録し、最後にだけ書くDBにしない |
| Promotion Gate | `evaluation/`, `orchestrator/` | 凍結候補、独立確認、照会制限、事前条件 |
| Deployment | `deployment/` | 認可されたNumerai API/MCP呼出 |
| Live Monitor | `monitoring/` | 操作上の障害と成熟後の予測成績を分ける |
| Research Memory | `memory/`, `research/`, `.agents/skills/` | 証拠、索引、教訓、Skillsを分離 |
| Meta-Research | `meta_research/` | 将来の研究手順改善。別suiteで比較 |
| 固定された基盤 | `evaluation/`, `configs/`, 実行環境 | 権限・予算・採点をAgentの編集対象から外す |

## Gitの外に置くもの

大きなデータ、学習済みモデル、予測表、実験DB、ログ、秘密情報は外部artifact領域で管理し、Gitにはschema・参照方法・ハッシュ計算のコードを置く。`.gitignore` は事故防止の補助であり、実際の秘密データへのアクセス制御を担わない。

完全なRegistryと研究側に公開するビューは別にする。公開データ由来のHoldoutでも、研究checkoutへlabelを置かず、ネット再取得、共有cache、Diagnostics、memory経由の閲覧を管理する。[評価境界](evaluation-and-holdout.md)を参照。

コードはtrialごとのcommitまたはsnapshotで残す。棄却候補の証拠は保持し、作業枝や研究用の採用候補への参照を戻す。ライブchampionは、この操作では変更しない。複数Builderに同じworktreeを書かせない。
