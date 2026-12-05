# 隔離Holdoutの採点を提出準備で再照合する

この ExecPlan は `PLANS.md` に従って更新する。

## 目的

段階6・7の提出準備で、隔離推論が保存した予測と固定ラベルからNumerai Corrを再計算し、採点receiptが同じ値を記録していることを確認する。古い照会の採点コードや隔離設定のハッシュを保持し、照会・推論の再実行をせずに検証できるようにする。

## Progress

- [x] (2026-12-05) 既存の隔離証拠、採点結果、提出時の照合を確認した。
- [x] (2026-12-05) 保存済みの予測とラベルのバイト列で採点結果を再計算する経路を追加した。
- [x] (2026-12-05) 予測と指標が一致するケース、採点結果や銘柄が一致しないケースを確認した。

## Surprises & Discoveries

従来の照合は、採点receiptのハッシュと予測の実体をそれぞれ検証していた。両者が同じ採点結果を示すかは再計算していなかった。隔離設定は採点コードのファイル単位のハッシュを保持するため、新しい照合は別モジュールに置く。

## Decision Log

予測とラベルは評価側でハッシュを照合したバイト列をそのまま固定scorerへ渡す。照会結果、日別件数、日別CORR、各集計値を同じ正規化JSONで比較する。推論を起動したり、採点結果を修正したりせず、不一致は提出準備の拒否とする。

## Context and Orientation

`evaluation/isolated_holdout.py` が隔離推論の成果物、採点receipt、照会を結び付ける。`evaluation/scorer.py` が日付と銘柄を揃えて公式Numerai Corrを計算する。`evaluation/holdout_replay.py` は提出準備側で保存済み予測とラベルから同じscorerを呼ぶ。`deployment/provenance.py` は従来の隔離と署名の照合に続けて採点を再確認する。

## Plan of Work

採点台帳の保護された予測成果物とラベルのハッシュを照合し、記録済みのラベル列とscorer版から日別指標を再計算する。再計算した指標から作った値がreceiptと一致した場合に既存の提出準備を継続する。テストでは合成データだけを使用する。

## Concrete Steps

リポジトリのルートで、既存scorerを使う合成Parquetの試験と、隔離推論の統合試験を実行する。

    .\.venv\Scripts\python.exe -X utf8 -B -m unittest discover -s tests -p test_holdout_replay.py -v
    $env:NUMERAI_TEST_HOSTED = '1'
    .\.venv\Scripts\python.exe -X utf8 -B -m unittest discover -s tests -p test_holdout_isolation.py -v

再照合は保護されたラベルを読める信頼側で行う。既存コードの隔離推論と採点のハッシュを維持しつつ、ローカルの証拠を再計算する。実環境に適用する前に、評価側と送信側のアクセス境界を運用上も検証する。

## Validation and Acceptance

合成Holdoutの隔離推論、採点、署名、パッケージから提出準備までを実行する。保存された指標と不一致、銘柄の欠落、非有限値を拒否する。実HoldoutやNumeraiへの提出は行わない。

## Idempotence and Recovery

同じ固定入力は同じ値を返す。再計算は照会済みの採点、予測、台帳を変更しない。不一致は評価側で既存の資料を調べる。

## Outcomes & Retrospective

合成Parquetで、日付・銘柄の順序が異なる予測を同じ指標に再計算し、銘柄の欠落、非有限値、採点値の変更を拒否した。隔離Dockerの統合試験では、保護された保存予測と固定ラベルから再計算し、台帳の内容が変わらないことを確認した。

合成候補の署名・パッケージ・採点記録がそろうと、提出要求はローカルで `prepared` になった。再計算値が違う合成ケースでは、準備とその後の送信権取得をともに拒否した。凍結済みのscorerと隔離推論のソースは維持した。本番Holdoutの採点や実提出は未実施。

追記（2026-12-05） 指標再計算と、不一致時の準備・送信権取得の拒否を記録した。
