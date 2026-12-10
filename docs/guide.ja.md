# Raraiya 利用ガイド

このガイドは、Raraiya を初めて使う人が最初の 1 時間でやること、そして最初の 1 週間でぶつかることを想定している。機能一覧ではなく、作業の手順である。

## 1. これは何か / 向いている用途・向かない用途

Raraiya は、**追跡可能な数値を作るためのハーネス**である。計算を実行し、結果をレコードとして保存し、誰が・いつ・どのパラメータで・どのホストで実行したかを記録する。

**向いている用途：**
- 計算科学の研究（DFT、分子動力学、機械学習ポテンシャル、連続体モデル）
- パラメータスイープや組成スクリーニング
- 実験値と計算値の統合管理
- 再現性の保証が必要な計算ワークフロー

**向いていない用途：**
- ジョブスケジューラ（Slurm、PBS の代わりではない）
- ノートブック環境（Jupyter の代わりではない）
- 電子実験ノート（ELN）
- データベース（大量の時系列データを格納するものではない）

Raraiya は「計算を実行し、結果を記録し、報告書を書く」までの流れを支援するが、計算そのものはあなたのスクリプトが担当する。

## 2. インストール

三つの方法がある。すべて同じサーバと `mi` コマンドを提供する。

### コンテナ（推奨：依存関係を気にしたくない場合）

```bash
git clone https://github.com/Taikin12/raraiya && cd raraiya
docker compose up                    # 組込の例を読み取り専用で起動
```

自分のフォルダを読み書き可能にする場合：

```bash
RARAIYA_ROOT=~/my-project docker compose -f docker-compose.rw.yml up
```

**いつ選ぶか：** Python 環境を汚したくない場合、またはチームで同じバージョンを共有したい場合。

### pip（推奨：既存の Python 環境に追加したい場合）

```bash
pip install raraiya
mi --version             # Raraiya 0.9.3 (mi)
```

**いつ選ぶか：** すでに Python 環境があり、他のツールと統合したい場合。

### チェックアウトから（推奨：開発・カスタマイズする場合）

```bash
git clone https://github.com/Taikin12/raraiya && cd raraiya
python3 -m venv .venv && .venv/bin/pip install -e .
.venv/bin/mi serve -w examples/workspace
```

**いつ選ぶか：** コードを読む場合、プラグインを開発する場合、または最新の開発版を使いたい場合。

Python 3.11 だけが要求される。ランタイム依存はなく、Web UI も同梱されているため、ビルド手順も Node も不要である。

## 3. 最初の 15 分

新しいプロジェクトを作り、実行し、結果を確認するまでの流れ。

### プロジェクトの作成

```bash
mi new demo
cd demo
```

`mi new` は以下を生成する：
- `mi.toml` — マニフェスト（ステージの定義）
- `plugins/demo.py` — プラグインのスタブ（汎用プラグインで開始）
- `scripts/run.py` — 例となる実行スクリプト
- `runs/` — レコードの保存先
- `README.md` — 編集すべき場所の説明

### マニフェストの確認

```bash
cat mi.toml
```

```toml
[project]
name = "demo"
plugin = "generic"
result_dir = "runs"

[targets.local]
kind = "local"

[stages.run]
cmd = "python3 scripts/run.py"
est_min_per_item = 1
params = { outputs = ["out/*.json"] }
```

### 計画（ドライラン）

```bash
mi plan run
```

```
ok run             1.0 min  軽量（推定 1 分）
     $ python3 scripts/run.py
total ≈ 1 min
```

`mi plan` は実行せずに、何が起きるか・コストはどれくらいか・承認が必要かを表示する。

### 実行

```bash
mi run run
```

```
collected 1 records
ok: run (20261201T004102-run-817795df6f)
```

実行が完了すると、レコードが `runs/` に保存され、索引が自動的に再構築される。

### レコードの確認

```bash
mi records
```

```
run/example  run  ok
```

レコード ID、ステージ名、状態が表示される。

### 報告書の生成

```bash
mi report --out note.md
```

```
wrote note.md
```

Markdown の報告書が生成される。数値はレコードから機械的に抽出される。

```bash
cat note.md
```

```markdown
# demo — example_metric サマリ (2026-12-01)

- プロジェクト: `demo`
- 出典: `/path/to/demo/runs`
- record 数: 1

## 結果

| 項目 | 値 |
| --- | --- |
| 中央値 | 1.000 |
| 範囲 | 1.000 〜 1.000 |
| 最良（絶対値が最小） | run/example = 1.000 |
```

これで最初のサイクルが完了した。次のセクションでは、自分の計算をつなぐ方法を見る。

## 4. 自分の計算をつなぐ

例として、2 つのステージを持つプロジェクトを作る。最初のステージがデータを用意し、次のステージがそれを処理する。

### 2 ステージの例

```toml
# mi.toml
[project]
name = "simulation"
plugin = "generic"
result_dir = "runs"

[targets.local]
kind = "local"

[stages.prepare]
cmd = "python3 scripts/prepare.py --input {input_file}"
est_min_per_item = 0.5
params = { input_file = "data/raw.csv" }
outputs = ["data/prepared.json"]

[stages.analyze]
deps = ["prepare"]
cmd = "python3 scripts/analyze.py --data {data_file}"
est_min_per_item = 2.0
params = { data_file = "data/prepared.json", method = "fast" }
outputs = ["out/*.json"]
```

**重要な要素：**

- `deps = ["prepare"]` — `analyze` は `prepare` の後に実行される
- `params` — コマンドライン引数に展開される。`{input_file}` は `data/raw.csv` に置換される
- `outputs` — 実行後に存在すべきファイルのパターン。レコードの収集に使える
- `est_min_per_item` — 1 項目あたりの推定実行時間（分）。ポリシー判定に使われる

### パラメータの動的変更

コマンドラインでパラメータを上書きできる：

```bash
mi run analyze --set method=slow
```

これにより、`method=slow` で実行され、指紋が変わるため、別のレコードとして記録される。

### プラグインが必要な場合

汎用プラグイン（`plugin = "generic"`）は、1 結果 1 JSON ファイルの場合に使える。しかし、以下のような場合はカスタムプラグインが必要になる：

- 1 実行から複数のレコードを抽出したい場合（例：40 表面のスクリーニング）
- 物理的な妥当性検証を追加したい場合（例：吸着エネルギーの範囲チェック）
- 指標の「良し悪し」の方向を指定したい場合（例：`dG_H` は絶対値が小さいほど良い）

カスタムプラグインの例：

```python
# plugins/simulation.py
from mi.plugin import ExecContext, Plugin
from mi.record import Metric, Record

class SimulationPlugin(Plugin):
    name = "simulation"
    better = {"energy_eV": "min", "gap_eV": "max"}

    def split(self, ctx: ExecContext) -> list[Record]:
        # ctx.exec_dir から出力ファイルを読み、レコードを生成
        records = []
        for path in ctx.exec_dir.glob("out/*.json"):
            data = json.loads(path.read_text())
            records.append(Record(
                name=f"analyze/{path.stem}",
                params={"method": data["method"]},
                metrics=[
                    Metric("energy_eV", data["energy"], "eV"),
                    Metric("gap_eV", data["gap"], "eV"),
                ],
            ))
        return records

    def validate(self, record: Record) -> list[str]:
        issues = []
        for m in record.metrics:
            if m.name == "energy_eV" and not (-100 < m.value < 0):
                issues.append(f"{m.name}={m.value}: 物理範囲外")
        return issues

PLUGIN = SimulationPlugin()
```

`mi.toml` で `plugin = "simulation"` に設定すると、`<project>/plugins` から自動的に読み込まれる。

## 5. 既存データを取り込む

すでに計算済みのデータがある場合、`mi ingest` でレコードに変換できる。

### mi ingest と mi curate の違い

- **`mi ingest <stage>`** — ネイティブの出力ファイル（JSON、CSV、テキスト）をレコードに変換する。プラグインの `split` 関数が使われる。
- **`mi curate <csv>`** — 測定値の CSV をレコードに正規化する。列名のエイリアス、単位変換、物理範囲のチェックを行う。

### CSV の取り込み例

```csv
# activity.csv
sample,dG_H,model
A,-0.46,model-a
B,-0.30,model-a
C,-8.85,model-a
D,0.10,model-a
```

```bash
mi curate activity.csv --stage exp --bounds 'dG_H=-1.5,1.5'
```

```
dropped row 4 dG_H=-8.85: 物理範囲 [-1.5, 1.5] の外
wrote 3 records (4 rows in, 0 issues, 1 dropped) → runs/exp/curate/report.json
```

**「落とされたが報告される」ルール：** 物理範囲外の値はレコードから削除されるが、レポートには残る。これは「何も痕跡なく消えない」という Raraiya の設計原則である。

### 取り込み後の検証

```bash
mi verify
```

プラグインの `validate` 関数を使って、すべてのレコードを検証する。問題があれば報告される。

### 索引の再構築

```bash
mi collect
```

`runs/` 内の `result.json` を走査し、SQLite 索引を再構築する。索引は削除しても `mi collect` で再構築できる。

## 6. 重い計算を安全に回す

長時間実行や高コストの計算は、承認なしには実行できない。

### 承認フロー

```toml
# mi.toml
[stages.dft]
cmd = "bash scripts/run_dft.sh"
heavy = true
est_min_per_item = 60.0
```

`heavy = true` を設定すると、そのステージは承認を必要とする。

### 計画で拒否される

```bash
mi plan dft --items 4
```

```
NO dft           240.0 min  承認が必要（推定 240 分 > 予算 120 分）
     $ bash scripts/run_dft.sh
total ≈ 240 min
```

`NO` は、このままでは実行できないことを意味する。

### 承認の付与

```bash
mi approve dft
```

```
approved dft (5df3080a8e) → .mi/approvals/5df3080a8e.json
```

承認ファイルが作成される。既定では 30 分間有効。

### 承認後の計画

```bash
mi plan dft --items 4
```

```
ok dft           240.0 min  承認済み（hmodel-an）
     $ bash scripts/run_dft.sh
total ≈ 240 min
```

`ok` に変わり、実行できるようになる。

### パラメータを変更すると

```bash
mi plan dft --items 4 --set method=accurate
```

```
NO dft           240.0 min  承認が必要（推定 240 分 > 予算 120 分）
```

パラメータが変わると指紋が変わるため、既存の承認は適用されなくなる。新しい承認が必要である。

### 予算と上限

- **`MI_BUDGET_MIN`** — 承認なしで実行できる最大時間（既定 120 分）。環境変数で上書き可能。
- **`heavy = true`** — 明示的に heavy とマークする。見積もりが予算を超えなくても承認を要求する。
- **`gpu >= 2`** — 2 枚以上の GPU を使う場合、自動的に承認を要求する。
- **`max_total_min`** — ステージの累計実行時間の上限（既定 240 分）。これを超えると、承認があっても実行できない。

### 計画を立てる

`mi brief` が現状（指標の範囲、因子の被覆、反復数、予算、重いステージ）を決定論的に
まとめる。Web UI の「計画の下書きを作る」はその内容をアシスタントの入力欄に入れる
（送信はしない）。`mi-planning` スキルに従って計画を書かせ、`mi_note` でノートに
保存する。数値は brief にあるものだけを使う。

## 7. 計算機を増やす

複数の計算機を使う場合、ノードを登録する。

### ノードの追加

```bash
mi nodes --add gpu1 --kind ssh --host gpu-box --workdir '~/raraiya' --gpus 0,1
```

```bash
mi nodes
```

```
  gpu1       ssh    gpu-box                ~/raraiya gpus=[0, 1]
* local      local  -
```

### ステージでの指定

```toml
[stages.screen]
cmd = "python3 scripts/screen.py"
node = "gpu1"
gpu = 1
```

`node = "gpu1"` で、そのステージが `gpu1` で実行されることを指定する。`gpu = 1` で 1 枚の GPU を使うことを宣言する。

### GPU ロック

GPU スロットはロックファイルで管理される。2 つの端末が同時に GPU 0 を使うことはできない。`CUDA_VISIBLE_DEVICES` は自動的に設定される。

### リモート実行の挙動

- **プロセスが消えた場合：** `exit_code.txt` がなければ `failed` になる（`process_vanished_without_exit_code`）。黙った成功にはならない。
- **一時的な SSH 障害：** ジョブを死んだと宣言せず、最後の既知状態を保持する。

### プロトコル

リモート実行は素の SSH を使う：
1. プロジェクトを `rsync` する（`execs/` は除外）
2. 小さな `sh` ラッパーで非起動し、`exit_code.txt` を書き出す
3. `exit_code.txt` をポーリングし、`kill -0` でプロセスの存否を確認する
4. ログは逐次読み込まれるため、`mi jobs --watch` はローカルと同じように動く

### 外部ストレージ（NAS など）に置く

record は小さく真実なので、プロジェクトの `runs/` に置いて git で管理する。
大きい生成物だけを外部に出す。

```toml
[project]
result_dir = "runs"                  # ローカル＋コミット
native_dir = "/mnt/nas/proj/native"  # 絶対パス
require_mount = true                 # マウントが無ければ実行しない
```

`require_mount = true` のとき、`mi run` / `mi ingest` と API からの投入は、
`result_dir` / `native_dir` がマウントポイントでなければ**拒否**される。マウントが
外れた状態でローカルのルートディスクに書き込んでしまう事故を防ぐためである。

```console
$ mi storage
her  require_mount: no
  result_dir  /home/user/proj/runs
              exists=True  mount=False  writable=True  32.7 GB free
  native_dir  /home/user/proj/native
              exists=False mount=False  writable=True  32.7 GB free
```

必須のマウントが無いときは非ゼロで終了する。`GET /api/storage` も同じ内容を返す。
ローカルのままのプロジェクトは何も変わらない。

## 8. Web UI を使う

Web UI は、CLI と同じ API のビューアである。

### 起動

```bash
mi serve                  # http://127.0.0.1:8099/  (読み取り専用)
mi serve --allow-write    # 書き込みも許可
```

`--allow-write` なしでは、レコード・プロット・提案・イベントログを配信し、POST はすべて拒否する。有効にすると、ブラウザから実行、承認、取り込み、校正ができる。

### 各ペインの役割

- **ホーム** — プロジェクトの概要、レコード数、指標数
- **記録** — レコード一覧、フィルタ、詳細表示（日時つき）
- **ノート** — 実験ノート。Markdown で描画し、`{{dG_H}}` は記録から解決される
- **提案** — ベイズ最適化による提案の一覧とステータス管理。承認済みで `run_spec` があれば実行できる
- **ジョブ** — 実行キューの状態、ログのストリーミング
- **実行** — 計画（ドライラン）、投入、CSV 取り込み、検証、索引再構築、プロジェクト作成、出典解決、計画の下書き
- **監視** — watchdog の異常、エージェントの診断、再起動後の復帰
- **設定** — プロジェクト設定、ノード管理、エージェントのモデルとキー
- **アシスタント** — エージェントとの対話。セッション、モデル切替、ツールカード、承認、ノート保存
- **やること** — サイドバー先頭。承認待ちの提案、失敗したジョブ、取り込みの除外、直近30日の活動
- **セッション** — エージェントの会話履歴。切替・新規・削除
- **3D** — 構造ファイルのビューア（3Dmol）

### ⚙ ボタン（設定）

⚙ はサイドバーの左下に一つだけある。押すと「設定」タブが開き、プロジェクト設定（名前・プラグイン・結果ディレクトリ）、実行先ノード、ステージを編集できる。フォームと `mi.toml` の生テキストを切り替えられる。

スマホ幅では上部バーの右端にも ⚙ がある（同じ設定タブを開く）。

### スマホのレイアウト

画面幅が狭い場合、左サイドバーは ☰ ボタンで開閉するドロワーになる。

### 読み取り専用 vs 書き込み可能

- **読み取り専用（既定）：** レコードを見る、プロットを見る、提案を見る、イベントログを見る
- **書き込み可能（`--allow-write`）：** 上記に加えて、実行、承認、取り込み、校正、プロジェクト作成、提案の生成

重いステージは、書き込み可能モードでも承認を必要とする。承認は `mi approve` と同じ指紋付きファイルである。

## 9. エージェントに任せる

Pi エージェント拡張（`extensions/mi.ts`）を使うと、エージェントが CLI を経由して操作できる。

### 14 のツール

| ツール | 用途 |
| --- | --- |
| `mi_status` | プロジェクトの概要 |
| `mi_workspace` | ワークスペースの一覧 |
| `mi_new` | プロジェクトの作成 |
| `mi_records` | レコードの一覧 |
| `mi_record` | 単一レコードの詳細 |
| `mi_plan` | ドライラン |
| `mi_run` | 実行（確認ダイアログ付き） |
| `mi_approve` | 承認の付与 |
| `mi_propose` | ベイズ最適化による提案 |
| `mi_proposals` | 提案の一覧 |
| `mi_promote` | 提案のステータス変更 |
| `mi_report` | 報告書の生成 |
| `mi_curate` | CSV の校正 |
| `mi_cite` | 出典の解決 |

### 提案から実行へ

プラグインが `run_spec(params)` を実装していると、承認済みの提案に「実行」が出る。
押すと通常のジョブ投入（承認・storage ガード・来歴）を通り、結果は record になる。
CLI では `mi proposals --run <id>`。

### ゲート

エージェントが `ssh`、`micromamba`、`pw.x`、`run_*.sh` を直接呼び出そうとした場合、その呼び出しは遮断され、`mi_plan` / `mi_run` を使うよう指示される。これにより、エージェントが来歴を残さずに計算を実行することはできない。

### エージェントの役割

- **提案は書ける：** `mi_propose` で提案を生成できる
- **結果は書けない：** レコードを直接作成・変更することはできない
- **実行は確認付き：** `mi_run` は確認ダイアログを表示する

この設計により、エージェントは「次に何を試すか」を提案できるが、実際に実行するのは人間である。

## 10. よくある詰まりどころ

| 症状 | 原因 | 対処 |
| --- | --- | --- |
| `mi plan` が `NO` を返す | 承認が必要（heavy、予算超過、GPU 2 枚以上） | `mi approve <stage>` で承認を付与 |
| `mi plan` が `承認が必要` のまま | 承認ファイルがあるが指紋が一致しない | パラメータが変わった可能性。`mi approve` を再実行 |
| `mi plan` が `承認の有効期限切れ` | 承認の有効期限（既定 30 分）が過ぎた | `mi approve` を再実行 |
| `mi run` が `refused` | 承認がない、または累計上限を超えた | `mi plan` で確認。`max_total_min` を増やす |
| GPU ロックが解放されない | 前のプロセスが異常終了した | 通常は自動回収される（ローカル・リモート両方の pid が死んでいる場合）。それでも残るなら `~/.mi-harness/gpu/` の `<node>.gpu<N>.lock` を確認 |
| `mi records` が空 | 索引が構築されていない | `mi collect` を実行 |
| プラグインが読み込まれない | `plugins/` ディレクトリにない、または `PLUGIN` 変数がない | ファイル名と `PLUGIN = PluginClass()` を確認 |
| `mi workspace` が `no workspace file` | `mi.workspace.toml` がない | `mi workspace init . --name <name>` を実行 |
| ジョブ一覧が空（サーバ再起動後） | ジョブはサーバのメモリに保持され、永続化されない | 実行中の**実行（exec）**は `recovery` が引き継ぎ、終われば `mi collect` でレコードになる。ジョブ一覧そのものは消えたまま。履歴は `execs/` を見る |
| `dG_H` の符号が逆 | 目的関数は `|dG_H|`（絶対値が最小）として扱われる | `better` は既定で `"abs"`。生の符号付きの値は `mi record <id>` で確認 |
| `POST /api/projects` が 400 | パスがワークスペースルートの外に出ようとしている | パスを相対パスで指定 |
| 読み取り専用サーバで 403 | `--allow-write` なしで POST を試みた | `mi serve --allow-write` で再起動 |
| `mi curate` が `dropped row` | 物理範囲外の値 | レポート（`runs/<stage>/curate/report.json`）で確認 |
| `mi ingest` がレコードを作らない | プラグインの `split` が空を返している | プラグインの `split` 関数を確認 |
| `mi report` の数値が古い | 索引が古い | `mi collect` を再実行 |

## 11. 用語集

- **レコード** — 計算結果の JSON ファイル。スキーマ `mi.result/1`。数値、パラメータ、実行 ID を含む
- **実行** — 1 回の計算プロセス。1 実行が複数のレコードを生むことがある
- **ステージ** — `mi.toml` で定義される計算段階。コマンド、パラメータ、コストを含む
- **マニフェスト** — `mi.toml`。プロジェクト、ステージ、ターゲットを定義する
- **プラグイン** — プロジェクト固有のロジック。`split`（出力 → レコード）と `validate`（妥当性検証）を提供する
- **提案** — ベイズ最適化による次の実験候補。スキーマ `mi.proposal/1`。レコードとは別
- **承認** — 重い実行を許可するファイル。指紋と有効期限を含む
- **指紋** — 計算の同一性を表すハッシュ。パラメータが変わると変わる
- **索引** — `runs/` 内のレコードを走査した SQLite データベース。`mi collect` で再構築可能
- **ワークスペース** — 複数のプロジェクトを束ねる単位。`mi.workspace.toml` で定義
- **ノード** — 計算リソース。ローカルまたは SSH 経由のリモート
- **ターゲット** — ステージが実行される場所。`mi.toml` の `[targets.*]` で定義
- **収集（collect）** — `runs/` を走査し、索引を再構築する操作
- **取り込み（ingest）** — 既存の出力ファイルをレコードに変換する操作
- **検証（verify）** — レコードをプラグインのルールでチェックする操作
- **校正（curate）** — CSV をレコードに正規化する操作。単位変換、範囲チェックを含む
- **出典（cite）** — `{{cite:KEY}}` を Zotero キャッシュで解決する操作
