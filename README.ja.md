# Raraiya

日本語版です。英語版は [README.md](README.md) を参照してください。手順を追いたい場合は [使い方ガイド](docs/guide.ja.md) へ。

Raraiya は計算研究用の小さなハーネスである。結果を生むステージを宣言し、ローカルまたは SSH 越しに実行すると、すべての結果が **レコード** になる。数値とパラメータ、そしてその作り方の証拠を収めた小さな JSON ファイルである。

`mi` という接頭辞は残る。コマンドは `mi`、マニフェストは `mi.toml`、レコードのスキーマは `mi.result/1`。これらを変えると既存のプロジェクトがすべて孤児になるため、変わるのは製品名だけである。

マテリアルインフォマティクス（DFT、機械学習ポテンシャル、GPU 計算機上の連続体モデル）のために作ったが、そこに固有のものは何もない。シェルコマンドが書ければ、`mi.toml` に記述できる。

```
mi.toml ──plan──> runner ──ssh/─docker──> your compute
   │                 │
   │                 └─ exec.json (argv, git rev, host, exit)
   ▼
runs/<id>/result.json   ← the record. commit this.
   │
   └─ mi collect ──> index.sqlite (disposable) ──> mi records / mi report
```

## なぜ

以下の三つの破綻モードに対抗するために設計した。

1. **「どの数値が最新だ？」** — 結果が JSON、CSV、ノートブック、チャットに散らばっている。ここではすべての値が、安定した ID と内容ハッシュを持つレコードに収まる。
2. **「再現できるか？」** — レコードは、argv・git リビジョン・ホスト・環境を記録した実行を指している。
3. **「エージェントが断らずに 12 時間のジョブを回した」** — コストはマニフェストで宣言され、重い実行は期限付き・指紋付きの承認を要求する。

## インストール

どれでも同じサーバと `mi` コマンドが手に入る。

**コンテナ（他には何も要らない）**

```bash
docker compose up                    # the bundled example, read-only
RARAIYA_ROOT=~/lab docker compose -f docker-compose.rw.yml up   # your folder, read/write
```

**pip**

```bash
pip install raraiya     # distribution name; the command is `mi`
mi --version             # Raraiya 0.9.3 (mi)
```

**チェックアウトから**

```bash
git clone https://github.com/Taikin12/raraiya && cd raraiya
python3 -m venv .venv && .venv/bin/pip install -e .
.venv/bin/mi serve -w examples/workspace
```

Python 3.11 だけで、他には何も要らない。ランタイム依存はなく、Web UI も同梱されているため、ビルド手順も Node も不要である。

### Pi エージェント連携

```bash
pi install .             # local checkout
pi install git:github.com/Taikin12/raraiya
```

## 使い方

```bash
cd my-project/            # a directory with mi.toml
mi status
mi plan screen            # what would run, cost, approval needed?
mi run screen             # execute, collect records
mi records --metric dG_H
mi report --metric dG_H --out note.md --deck deck.md
```

既存プロジェクトへの導入は、再実行を要しない。

```bash
mi ingest screen          # parse native output into records
mi verify                 # reject implausible values
mi collect                # build the index
```

## 見た目

```console
$ mi status
screening  (/home/naoko/alpha)
  stages: dft, place, screen, surfaces
  records: 228  metrics: 31  executions: 47

$ mi plan screen
ok surfaces        0.5 min  軽量（推定 0 分）
     $ micromamba run -n mlp python scripts/build_surfaces.py --facets 111
ok place           0.5 min  軽量（推定 0 分）
     $ micromamba run -n mlp python scripts/place_h.py
ok screen         13.0 min  軽量（推定 13 分）
     $ ssh gpu-box cd '~/alpha' && wsl.exe -d Ubuntu -- bash -lc 'micromamba run -n mlp python scripts/screen_batch.py --model model-a --targets "NiFe25_111 Ni_111"'
total ≈ 14 min

$ mi plan dft --items 4
NO dft           240.0 min  承認が必要（推定 240 分 > 予算 120 分）
     $ ssh gpu-box cd '~/alpha' && wsl.exe -d Ubuntu -- bash -lc 'bash scripts/run_dft.sh "…"'
```

この `NO` が設計そのものである。エージェントが勝手に 240 分の DFT を回すことはできない。人間が、その設定に対して事前に承認する。

## ワークスペース：複数のプロジェクトを一つに

一つのプロジェクトは `mi.toml` のあるディレクトリである。複数集めると **ワークスペース** になる。

```toml
# mi.workspace.toml
[workspace]
name = "materials"
members = ["alpha", "beta", "gamma"]
```

```console
$ mi workspace init ~/lab --name materials        # members found from mi.toml
$ mi workspace add gamma ~/lab                  # or add one by hand
$ mi workspace
materials  (/home/naoko/lab)
  ok    alpha                 plugin=her        stages=screen, dft
  ok    beta            plugin=generic    stages=md, fdm
  FAIL  gamma             no mi.toml found
```

メンバーは互いに独立している。状態も継承も共有しないため、それぞれは単独でも使える。ワークスペースのルートからは `mi --member alpha status` で一つを指定する。

## エコシステムを育てる

三つのコマンドで、参入障壁を下げる。

```console
$ mi new gamma --plugin gamma      # scaffold a project that already runs
$ mi plugins                          # what plugins exist, built-in and local
```

`mi new` は `mi.toml`、プラグインのスタブ、ステージの例、そして何を編集すべきかの README を書き出す。生成されるプロジェクトは汎用プラグインを使うため、`mi run` / `mi ingest` / `mi report` はすぐに動く。パーズを「1 結果 1 JSON」より賢くする必要が出たとき、カスタムプラグインに切り替える。

プラグインとは単なるファイルである。

```python
# <project>/plugins/gamma.py
from mi.plugin import ExecContext, Plugin
from mi.record import Metric, Record

class ScreeningPlugin(Plugin):
    name = "gamma"
    better = {"thickness_um": "max", "throw_ratio": "max"}

    def split(self, ctx: ExecContext) -> list[Record]:
        ...

    def validate(self, record: Record) -> list[str]:
        ...

PLUGIN = ScreeningPlugin()
```

`mi.toml` に `plugin = "gamma"` と書くと、`<project>/plugins` から読み込まれる。インストールは不要である。プロジェクトのプラグインは同名の組込プラグインを隠すため、ハーネス本体を修正する代わりに `her` をローカルでフォークできる。

## 誰がやったか

認証ではなく、帰属である。出所の分からない計算値は、誰にも問い合わせようのない数値である。そのため、すべての実行・ノート・判断は「誰」を記録する。

```console
$ mi status --json | jq .actor
{"name": "naoko@example.jp", "source": "header"}
```

名前は次の順で決まる。明示的な `--actor` フラグ、リバースプロキシの ID ヘッダ（Cloudflare Access、Authentik、`X-Auth-Request-User` など）、`MI_ACTOR`、そして OS のユーザー名。どれも当てはまらない場合は `unknown` になる。これは正直な結果であり、もっともらしい偽名よりましである。

ログイン画面もパスワード保存も、意図的に持たない。認証は手前のプロキシで既に行われている（ホスト版ビューアは Cloudflare Access）。Raraiya の仕事は、レコードに「誰のものか」を書き残すことである。

アクターを運ぶ連鎖：`POST /api/jobs` → ジョブ → `exec.json` とそれが生むレコード群。`POST /api/notes` → ノートの `著者`。提案の昇格 → `approved_by`（*最初の* 判断が保持される。そのため、後の再承認が拒否の記録を消すことはない）。

## データ・出典・スライドの取り込み

**CSV を校正する。** 測定値はスプレッドシートで届く。`mi.result/1` ではない。

```console
$ mi curate activity.csv --stage exp --bounds 'dG_H=-1.5,1.5'
dropped row 5 dG_H*=-8.85: 物理範囲 [-1.5, 1.5] の外
wrote 4 records (5 rows in, 0 issues, 1 dropped) → runs/exp/curate/report.json
```

列名はエイリアスで解決され（`dG_H*`、`dGH`、`delta_G_H`）、単位は変換される（`meV`→`eV`、`kJ/mol`→`eV`）。知らない変換は推測せず報告する。プラグインの物理範囲を外れた値は **レコードから落とされ、レポートには残る**。ここでも同じルールが適用される。痕跡なく消えるものはない。

**既存の出典を引く。** `{{cite:ABCD1234}}` はローカルの Zotero キャッシュに対して解決される。Zotero が返さないキーはテキスト中にそのまま見える。

```console
$ mi cite --refresh ABCD1234
$ mi cite --check 'NiFe binds OH too strongly {{cite:ABCD1234}}'
```

このルールはコードで強制される。プロンプトではない。このモジュールが出典ラベルを出せるのは、バックエンドが実際に返した項目だけである。

**一枚ファイルのスライドデッキ。** `mi report --html deck.html` は自己完結した HTML スライドデッキを書き出す。インライン CSS、インライン SVG チャート、スクリプトなし、ネットワーク要求なし。USB メモリから開く。

## CLI がインターフェースの全体

Web UI ができることは `mi` もすべてできる。UI は同じ API のビューに過ぎない。長時間プロセスを必要とするコマンド（ジョブ、チャット）は起動中のサーバと話す。それ以外はローカルで動く。

```console
$ mi jobs                                  # list server jobs
$ mi jobs --submit screen                  # queue a stage
$ mi jobs --watch job-0003                 # follow it, streaming the log
$ mi jobs --cancel job-0003

$ mi files ls                              # browse
$ mi files cat mi.toml
$ mi files write note.md --stdin           # --expect-sha refuses a stale write

$ mi chat "NiFe の dG_OH をまとめて"         # stream the agent's answer
$ mi chat --status                         # is an agent attached?
$ mi chat --abort

$ mi settings                              # the same view the settings screen shows
```

どれでも別の計算機に向けられる。

```bash
MI_SERVER=http://compute:8099 mi jobs
mi jobs --server http://compute:8099
```

探索はない。CLI が黙って別のホストと話すのはデバッグの罠になるため、対象は明示する（`--server`、次に `MI_SERVER`、そして localhost）。

## 別の計算機で回す

計算ノードは `~/.mi-harness/compute_nodes.json` に保存する。これはプロジェクトではなく人に属する情報である（`MI_CONFIG_DIR` で場所を上書きできる）。

```console
$ mi nodes --add gpu1 --kind ssh --host gpu-box --workdir '~/raraiya' --gpus 0,1
$ mi nodes
  gpu1       ssh    gpu-box                ~/raraiya gpus=[0, 1]
* local      local  -
```

ステージは実行場所を指定する。

```toml
[stages.screen]
cmd = "python3 scripts/screen.py"
node = "gpu1"
gpu = 1
```

リモートのプロトコルは素の SSH が提供するものである。プロジェクトを `rsync` し（`execs` は除外し、履歴が毎回コピーされないようにする）、小さな `sh` ラッパーで非起動し、`exit_code.txt` を書き出す。そのファイルをポーリングし `kill -0` する。ログは逐次読み込まれるため、`mi jobs --watch` はローカルでもリモートでも同じように動く。

知っておくべき二つの挙動がある。

- `exit_code.txt` なしにプロセスが消えた場合は **failed** になる（`process_vanished_without_exit_code`）。黙った成功にはならない。
- 一時的な SSH 障害は、ジョブを死んだと宣言せず、最後の既知状態を保持する。

GPU スロットはロックファイルで占有されるため、二つの端末が同時に GPU 0 を取ることはない。`CUDA_VISIBLE_DEVICES` も自動的に設定される。

## ストレージ：record はローカル、大きいものは外部

record は小さく（1 回のスクリーニング全体でも数百 KB）、そして真実なので、
コードと一緒に git に置く。大きいもの（最適化構造、軌跡、DFT のスクラッチ）が
マウントされたボリュームに置く対象である。

```toml
[project]
result_dir = "runs"                  # ローカル＋コミット
native_dir = "/mnt/nas/proj/native"  # 絶対パス：任意のマウント先
require_mount = true                 # マウントが無ければ実行しない
```

`require_mount` は特定の事故のためにある。マウントが外れていてもディレクトリは
ルートファイルシステム上に存在するため、そのまま実行すると**システムディスクを
静かに埋める**。有効にすると `mi run` / `mi ingest` と API からの投入が拒否される。
ローカルのままのプロジェクトには影響しない。

```console
$ mi storage
her  require_mount: no
  result_dir  /home/user/proj/runs
              exists=True  mount=False  writable=True  32.7 GB free
  native_dir  /home/user/proj/native
              exists=False mount=False  writable=True  32.7 GB free
```

必須のマウントが無いときは非ゼロで終了するので、タイマーや CI から監視できる。
`GET /api/storage` はビューア用に同じ内容を返す。

失敗時の方針：マウントが無ければ**実行しない**（record を作らない）。record は
あって native が無い状態は有効で、レポートは出せる。

## ワークスペース：フォルダを開き、切り替え、戻る

エディタと同じである。サイドバーのヘッダからフォルダピッカーが開く。任意のディレクトリに移動して開く。切り替えると、ツリー・エディタ・レコード・ノート・設定の対象が変わる。

フォルダには三種類あり、ピッカーはそれらを区別する。

| 印 | 意味 |
| --- | --- |
| ◆ workspace | `mi.workspace.toml` を持つ — 複数プロジェクト |
| ● project | `mi.toml` を持つ — ステージ付きの単一プロジェクト |
| ▸ plain folder | どちらでもない。ファイルとエディタは動くが、宣言されたものはない |

プレーンなフォルダを開けるのは意図的な設計である。「自分のプロジェクトに使う」ことの半分は、マニフェストが出来る前にファイルを読んで編集することだからである。

```bash
mi serve -w ~/lab --allow-write      # start with one root and allow opening others
```

実行中に開いたルートはプロセスの寿命の間保持される。`-w` は即座に利用可能なものを設定する。フォルダを開くには `--allow-write` が必要である。ファイル API の到達範囲を広げるためである。

最後に有効化したルートは `~/.mi-harness/server-state.json` に記憶され、再起動時に `-w` のルートと並べて復元される（`--no-restore` で無効）。

## Web UI

```console
$ mi serve                  # http://127.0.0.1:8099/  (read-only)
$ mi serve --allow-write    # also plan, run, approve, ingest, curate
```

`--allow-write` なしでは、サーバはレコード・プロット・提案・イベントログを配信し、POST はすべて拒否する。有効にすると、ブラウザは CLI と同じ操作を行える。監査証跡は何も変わらない。サーバは同じ関数を呼び、同じ承認とレコードを書き込むためである。二つのルールは残る。重いステージは人間の承認を必要とする（実行ペインにボタンがあり、承認は `mi approve` と同じ指紋付きファイルである）。エージェントは提案を書けるが、指標は書けない。

サイドバーはファイルツリーではなくナビゲータである。**やること**（承認待ちの提案・
失敗したジョブ・取り込みの除外、直近30日の活動）、**セッション**、**提案**、
**記録**、**ノート**、**ファイル**、**3D**（構造ビューア）。ワークスペースと選択中の
プロジェクトは再起動・再読み込みをまたいで記憶される。

**アシスタント** ペインでエージェントを動かす。セッション、モデル切替、
トークン/コスト、Markdown（表を含む）とツールカード、承認、出力上限で切れた
ときの明示的な通知。

実行ペインは、実行せずに計画する（ドライラン：ステージ、ターゲット、推定分数、許可/拒否とその理由）。投入、CSV の取り込み、レコードの検証、索引の再構築、プロジェクトの作成、出典の解決を行う。監視ペインは、watchdog の異常、エージェントの診断、再起動後の復帰を表示する。

### サービスとして起動する

`~/.config/systemd/user/mi-serve.service` は、ここで使われているデプロイ単位である。

```ini
ExecStart=%h/mi-harness/.venv/bin/mi serve -w %h/mi-test --host 192.0.2.10 --port 8110 --allow-write
```

`systemctl --user enable --now mi-serve.service`。ループバック外にバインドするサーバは、認証プロキシの後ろに置くべきである。ここでは Nginx Proxy Manager と Authentik（SSO）、そして Cloudflare Access の後ろに置いている。ブラウザ UI と API は同一オリジンを共有するため、`fetch("api/...")` に CORS は不要である。

## レコード

```json
{
  "schema": "mi.result/1",
  "project": "screening",
  "record": "screen/model-a/NiFe25_111/H",
  "params": {"model": "model-a", "surface": "NiFe25_111", "at_frac": {"Ni": 0.75, "Fe": 0.25}},
  "metrics": [{"name": "dG_H", "value": -0.462, "unit": "eV", "method": "model-a"}],
  "artifacts": [{"name": "NiFe25_111__H.json", "path": "native/screen/NiFe25_111__H.json",
                 "sha256": "…", "bytes": 1843}],
  "exec": "20261126T152030-screen-a1b2c3d4e5",
  "env": {"host": "gpu-box", "git": "d3f387d"}
}
```

レコードが真実の情報源である。`runs/**/result.json` はコミットすることを想定している。`.mi/index.sqlite` は `mi collect` で削除・再構築可能なキャッシュである。

`artifacts` は、そのレコードが元にしたファイルを**プロジェクト相対パスと sha256** で指す。
絶対パスは入れない（プロジェクトを移しても、外部ストレージに置いても壊れないため）。
`mi verify` は欠落・内容変更を報告する。空リストは有効（古いレコードには無い）。

## 実行とレコード

一つの実行が多くの結果を生むことはよくある。6 GB のポテンシャルを一度ロードし、40 の表面をスクリーニングするのは、一回の実行と 40 件のレコードである。ハーネスはこれらを分離する。ランナーが実行を記録し、プロジェクトの **プラグイン** がネイティブ出力をレコードに分割する。

## プロジェクト固有の知識はプラグインに閉じる

ハーネスは吸着エネルギーについて何も知らない。プラグインは二つのことを行う。

- `split(ctx)` — ネイティブ出力 → レコード
- `validate(record)` — 物理的にあり得ない値を、理由とともに拒否
- `run_spec(params)` — 提案のパラメータをステージ実行に対応づける（無ければ `None`）

そして、指標ごとに「どちらがよいか」の方向を宣言する。CSV の列名は `aliases` /
`descriptive`、物理範囲は `bounds` としてプラグイン側に置ける。[`examples/screening`](examples/screening) と [`prompts/new-project.md`](prompts/new-project.md) を参照。

この分割こそが、同じコードをプロジェクト間で使えるようにしているものである。コアは編集せず、マニフェストと（場合によっては）プラグインだけを変える。

## 提案：次に何を試すか

`mi propose` は記録された指標にガウシアンプロセスを当て、未観測のパラメータを期待改善量で順位付けする。

```console
$ mi propose --metric dG_H --n 3
dG_H (絶対値が最小), 27 observations
  EI=0.0072  pred |dG_H|=0.325 ± 0.177  dG_H: Ni65 Co35
  EI=0.0014  pred |dG_H|=0.248 ± 0.091  dG_H: Ni85 Co15
  EI=0.0007  pred |dG_H|=0.313 ± 0.109  dG_H: Ni69 Co31
wrote 3 proposals
```

提案は結果では **ない**。`proposals/<id>.json`（スキーマ `mi.proposal/1`）に、予測値と理由とともに書き出され、人間が昇格させるまで `proposed` のまま残る。

```bash
mi proposals                      # list, with status
mi proposals --status approved
mi promote <id> approved          # or rejected / running / done
```

意図的な三つの制約がある。

- **外挿しない。** 探索はデータが覆う領域の内側に留まる。ガウシアンプロセスはその外に情報を持たず、期待改善量は無知（大きな分散）を *報酬としてしまう*。そのため 98% Fe の提案は賢く見えるが無価値になる。既定のサンプラは観測ボックスで制限され、alpha プラグインは既知の組成族の中でしか添加量を変えない。
- **予測は目的関数として扱う。** 最適値がゼロ（Sabatier 記述子）の場合、モデルは `|x|` に当てはめられる。そのため予測は最適からの距離であり、`dG_H=+0.25` ではなく `pred |dG_H|=0.25` と報告される。
- **提案はレコードになれない。** スキーマが違う、ディレクトリが違う、コード経路が違う。エージェントは提案を自由に書けるが、結果は書けない。

探索空間自体はプラグイン（`features` / `candidates`）にあり、ハーネスにはない。最適化は汎用、符号化は化学である。

## ポリシー

```toml
[stages.dft]
cmd = "bash scripts/run_dft.sh \"{targets}\""
target = "machine"
heavy = true
est_min_per_item = 60
```

`heavy` と印付けされたステージ、`MI_BUDGET_MIN`（既定 120）を超える見積もり、または 2 枚以上の GPU を要求するステージは、承認されるまで拒否される。

```bash
mi plan dft --items 4      # exits 0, says "承認が必要"
mi approve dft --set ...   # grant 30 min for this exact fingerprint
mi run dft --items 4
```

承認は、実行の指紋と有効期限を含むファイルである。パラメータを一つ変えると指紋が変わり、承認は適用されなくなる。

## エージェント連携

[`extensions/mi.ts`](extensions/mi.ts) の Pi 拡張は、CLI の薄いラッパである 14 のツールを登録する。

| ツール | 副作用 |
| --- | --- |
| `mi_status`、`mi_records`、`mi_record`、`mi_workspace`、`mi_proposals` | なし |
| `mi_new`、`mi_plan` | なし（ドライラン） |
| `mi_report` | Markdown ファイルを書き出す |
| `mi_propose` | 提案のみ（結果は書かない） |
| `mi_promote` | 提案のステータスを変更する |
| `mi_run` | 確認ダイアログ付きで実行する |
| `mi_approve` | 一つのスコープの承認を付与する |
| `mi_curate` | CSV からレコードを書き出す |
| `mi_cite` | Zotero に対して出典を解決する |

さらに **ゲート** を設置する。エージェントが `ssh` で計算機に接続しようとした場合、`micromamba`、`pw.x`、`run_*.sh` を直接呼び出した場合、その呼び出しは遮断され、`mi_plan` / `mi_run` を使うよう指示される。来歴は省略可能ではなく、エージェントがシェルを工夫して回避することはできない。

エージェントが必要とするドメイン知識（`dG_H` の `-0.46` が何を意味するか、既知の破綻はどれか）は [`skills/mi/SKILL.md`](skills/mi/SKILL.md) に散文として書かれ、コードと一緒にバージョン管理される。

## コマンド

| コマンド | 用途 |
| --- | --- |
| `mi workspace [LIST]` | ワークスペースのプロジェクト一覧 |
| `mi workspace init DIR --name N` | `mi.workspace.toml` を書き出す（メンバーは自動検出） |
| `mi workspace add NAME DIR` / `remove` | メンバー一覧を編集する |
| `mi new <name>` | 動くプロジェクトの雛形を作る |
| `mi plugins` | 利用可能なプラグイン一覧 |
| `mi jobs [--submit S] [--watch ID] [--cancel ID]` | サーバのジョブ |
| `mi files {ls,cat,write}` | サーバ越しのファイル閲覧・編集 |
| `mi chat [MSG...] [--status] [--abort]` | 組込エージェント |
| `mi agent [cloud\|local\|key\|apply]` | エージェントが使うモデルとキー |
| `mi settings` | オーケストレーション設定 |
| `mi curate <csv>` | CSV をレコードに正規化する |
| `mi cite [--check\|--refresh]` | Zotero に対して出典を解決する |
| `mi serve [-w PATH ...]` | サーバ：API、キュー、イベント、ビューア |
| `mi status` | ステージ、レコード数、指標数 |
| `mi plan <stage...>` | ドライラン：コマンド、対象、コスト、承認 |
| `mi run <stage...>` | 実行し、収集する |
| `mi approve <stage>` | スコープ付き承認を付与する |
| `mi ingest <stage>` | 既存のネイティブ出力を取り込む |
| `mi verify` | レコードをプラグインに対して検証する |
| `mi collect` | 索引を再構築する |
| `mi propose [--metric M]` | ベイズ最適化による提案 |
| `mi proposals [--status S]` | 提案一覧 |
| `mi promote <id> <status>` | 提案を承認 / 却下する |
| `mi records [--metric M]` | レコード一覧、または指標の時系列 |
| `mi record <id>` | 来歴付きの単一レコード |
| `mi report [--metric M] [--deck] [--html]` | ノート / Markdown デッキ / HTML デッキ |
| `mi nodes [--add N] [--remove N]` | 計算ノードの表示・追加・削除 |
| `mi methods` | レコードに存在するモデル / 手法の一覧 |
| `mi note [--new TITLE]` | ノートの表示・作成・レンダリング |
| `mi brief [--json]` | 計画の材料：範囲・因子の被覆・予算 |
| `mi storage` | データの置き場所と、マウントされているか |
| `mi proposals --run ID` | 承認済みの提案を実行に回す |

どのコマンドも `--json` で機械可読な出力を受け取り、`-C` でプロジェクトルートを指定できる。

## リポジトリ構成

```
mi/                  Python package (stdlib only, no numpy)
  manifest.py        mi.toml → Project/Stage/Target
  runner.py          argv building, provenance, idempotency
  policy.py          cost estimation and approvals
  optimize.py        Gaussian process + expected improvement
  record.py          mi.result/1 validation
  proposal.py        mi.proposal/1 (proposals are not results)
  registry.py        SQLite index (disposable)
  report.py          notes and decks
  plugin.py          the plugin interface
  workspace.py       mi.workspace.toml (several projects)
  scaffold.py        `mi new`
  web/               the read-only viewer (no build step)
  plugins/           bundled plugins (generic, her)
extensions/mi.ts     Pi extension
skills/mi/           domain guidance for the agent
skills/mi-project/   プロジェクトの立ち上げと運用
skills/raraiya-dev/  ハーネス本体の変更
prompts/             reusable prompts
examples/screening/        a working example with fixture data
examples/workspace/  three projects, two of them empty
tests/               pytest, including a TypeScript smoke test
```

## 開発

```bash
python3 -m pytest tests -q      # 545 tests（Playwright による UI テスト 21 件を含む）
npm install                     # for the extension smoke test + tsc
npx tsc --noEmit                # typecheck the extension
```

Python パッケージにはサードパーティ依存がない。pytest・Playwright・TypeScript が必要になるのは開発時のみである。UI スモークテスト（`tests/test_web_ui.py`）は、実際の `mi serve` を相手取り headless Chromium で動作する。Playwright やブラウザが導入されていない環境では自動的にスキップされる。

## ライセンス

MIT
