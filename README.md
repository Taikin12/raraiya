# Raraiya

[日本語版](README.ja.md) · [使い方ガイド（日本語）](docs/guide.ja.md)

Raraiya is a small harness for computational research. You declare the stages that produce
results, run them locally or over SSH, and every result becomes a **record**: a
small JSON file with its numbers, its parameters, and the evidence of how it was
produced.

The `mi` prefix stays: the command is `mi`, the manifest is `mi.toml`, and the
record schema is `mi.result/1`. Renaming those would orphan every existing
project; the product name is the only thing that changes.

It was built for materials-informatics projects (DFT, machine-learned potentials,
continuum models on a GPU box) but contains nothing specific to those. If you can
write a shell command, you can describe it in a `mi.toml`.

```
mi.toml ──plan──> runner ──ssh/─docker──> your compute
   │                 │
   │                 └─ exec.json (argv, git rev, host, exit)
   ▼
runs/<id>/result.json   ← the record. commit this.
   │
   └─ mi collect ──> index.sqlite (disposable) ──> mi records / mi report
```

## Why

Three failure modes this is designed against:

1. **"Which number is current?"** — results are scattered across JSON, CSV,
   notebooks, and chat. Here every value lives in a record with a stable id and
   a content hash.
2. **"Could you reproduce that?"** — a record points at an execution that
   captured the argv, the git revision, the host, and the environment.
3. **"The agent ran a 12-hour job without asking."** — cost is declared in the
   manifest, and heavy runs require a time-limited, fingerprinted approval.

## Install

Pick whichever fits your machine. All three give the same server and the same
`mi` command.

**Container (nothing else to install)**

```bash
docker compose up                    # the bundled example, read-only
RARAIYA_ROOT=~/lab docker compose -f docker-compose.rw.yml up   # your folder, read/write
```

**pip**

```bash
pip install raraiya     # distribution name; the command is `mi`
mi --version             # Raraiya 0.9.3 (mi)
```

**From a checkout**

```bash
git clone https://github.com/Taikin12/raraiya && cd raraiya
python3 -m venv .venv && .venv/bin/pip install -e .
.venv/bin/mi serve -w examples/workspace
```

Python 3.11+ and nothing else: the package has no runtime dependencies and ships
the web UI, so there is no build step and no Node requirement.

### Pi agent integration

```bash
pi install .             # local checkout
pi install git:github.com/Taikin12/raraiya
```

## Use

```bash
cd my-project/            # a directory with mi.toml
mi status
mi plan screen            # what would run, cost, approval needed?
mi run screen             # execute, collect records
mi records --metric dG_H
mi report --metric dG_H --out note.md --deck deck.md
```

Adopting an existing project does not require re-running anything:

```bash
mi ingest screen          # parse native output into records
mi verify                 # reject implausible values
mi collect                # build the index
```

## What it looks like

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

The `NO` is the whole design: the agent cannot run 240 minutes of DFT because
it decided to. A hmodel-an approves that exact configuration first.

## Workspace: several projects as one thing

One project is a directory with `mi.toml`. Several are a **workspace**::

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

Members stay independent — no shared state, no inheritance — so each is still
usable on its own. From the workspace root, `mi --member alpha status` targets one.

## Growing the ecosystem

Three commands keep the barrier low:

```console
$ mi new gamma --plugin gamma      # scaffold a project that already runs
$ mi plugins                          # what plugins exist, built-in and local
```

`mi new` writes a `mi.toml`, a plugin stub, an example stage, and a README that
says what to edit. The generated project uses the generic plugin, so
`mi run` / `mi ingest` / `mi report` work immediately; you switch to a custom
plugin when the parsing needs to be smarter than "one JSON file per result".

A plugin is just a file:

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

Set `plugin = "gamma"` in `mi.toml` and it is picked up from `<project>/plugins`
without installing anything. A project plugin shadows a bundled one of the same
name, so you can fork `her` locally instead of patching the harness.

## Who did it

Attribution, not authentication. A computed number with no owner is a number
nobody can ask about, so every execution, note and decision records who:

```console
$ mi status --json | jq .actor
{"name": "naoko@example.jp", "source": "header"}
```

The name comes from, in order: an explicit `--actor` flag, a reverse-proxy
identity header (Cloudflare Access, Authentik, `X-Auth-Request-User`, …),
`MI_ACTOR`, then the OS user. If none applies the answer is `unknown`, which is
honest; a plausible wrong name would be worse.

There is no login screen and no password store, deliberately: authentication is
already handled by the proxy in front (Cloudflare Access for the hosted viewer).
Raraiya's job is to make sure the record says whose it is.

Chains that carry the actor: `POST /api/jobs` → job → `exec.json` and the
records it produces; `POST /api/notes` → the note's `著者`; proposal promotion →
`approved_by` (the *first* decision is kept, so a later re-approval does not
erase who rejected it).

## Bringing in data, citations and slides

**Curate a CSV.** Measurements arrive as a spreadsheet, not as `mi.result/1`:

```console
$ mi curate activity.csv --stage exp --bounds 'dG_H=-1.5,1.5'
dropped row 5 dG_H*=-8.85: 物理範囲 [-1.5, 1.5] の外
wrote 4 records (5 rows in, 0 issues, 1 dropped) → runs/exp/curate/report.json
```

Column names are aliased (`dG_H*`, `dGH`, `delta_G_H`), units are converted
(`meV`→`eV`, `kJ/mol`→`eV`), and a conversion it does not know is reported rather
than guessed. A value outside the plugin's physical range is **dropped from the
records and kept in the report** — the same rule as everywhere else: nothing
vanishes without a trace.

**Cite something that exists.** `{{cite:ABCD1234}}` resolves against a local
Zotero cache; a key Zotero does not return is left visible in the text.

```console
$ mi cite --refresh ABCD1234
$ mi cite --check 'NiFe binds OH too strongly {{cite:ABCD1234}}'
```

The rule is enforced in code, not in a prompt: this module can only emit a
citation that a backend actually gave it.

**A deck that is one file.** `mi report --html deck.html` writes a self-contained
HTML slide deck: inline CSS, inline SVG chart, no script, no network. It opens
from a USB stick.

## The CLI is the whole interface

Everything the web UI does, `mi` does too — the UI is a view over the same API.
Commands that need a long-lived process (jobs, chat) talk to a running server;
the rest work locally.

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

Point any of them at another machine:

```bash
MI_SERVER=http://compute:8099 mi jobs
mi jobs --server http://compute:8099
```

No discovery: a CLI that silently talks to a different host is a debugging trap,
so the target is explicit (`--server`, then `MI_SERVER`, then localhost).

## Running on another machine

Compute nodes live in `~/.mi-harness/compute_nodes.json`, because they belong to
the person rather than the project (`MI_CONFIG_DIR` overrides the location):

```console
$ mi nodes --add gpu1 --kind ssh --host gpu-box --workdir '~/raraiya' --gpus 0,1
$ mi nodes
  gpu1       ssh    gpu-box                ~/raraiya gpus=[0, 1]
* local      local  -
```

Then a stage says where it runs:

```toml
[stages.screen]
cmd = "python3 scripts/screen.py"
node = "gpu1"
gpu = 1
```

The remote protocol is the one plain SSH gives you: `rsync` the project (excluding
`execs`, so the history is not copied every time), start it detached with a small
`sh` wrapper that writes `exit_code.txt`, then poll that file and `kill -0`. The
log is read incrementally, so `mi jobs --watch` works the same local and remote.

Two behaviours worth knowing:

- a vanished process with no `exit_code.txt` is **failed**
  (`process_vanished_without_exit_code`), never a silent success;
- a transient ssh failure keeps the last known state instead of declaring the job
  dead.

GPU slots are claimed with lock files, so two terminals cannot both take GPU 0,
and `CUDA_VISIBLE_DEVICES` is set for you.

## Storage: local records, external bulk

Records are small (a whole screening campaign is a few hundred KB) and are the
truth, so keep them with the code and in git. The bulky output — relaxed
structures, trajectories, DFT scratch — is what belongs on a mounted volume.

```toml
[project]
result_dir = "runs"                  # keep this local and committed
native_dir = "/mnt/nas/proj/native"  # absolute: any mounted filesystem
require_mount = true                 # refuse to run if that mount is absent
```

`require_mount` exists for one specific accident: when a mount is missing, the
directory still exists on the root filesystem, so a run would quietly fill the
system disk. With it on, `mi run` / `mi ingest` refuse instead, and so does a
queue submission over the API. Projects that stay local are unaffected.

```console
$ mi storage
her  require_mount: no
  result_dir  /home/user/proj/runs
              exists=True  mount=False  writable=True  32.7 GB free
  native_dir  /home/user/proj/native
              exists=False mount=False  writable=True  32.7 GB free
```

It exits non-zero when a required mount is missing, so a timer or CI can watch
it. `GET /api/storage` returns the same report for the viewer.

## Workspaces: open a folder, switch, come back

Like an editor. The sidebar header opens a folder picker: navigate to any
directory and open it. Switching changes what the tree, editor, records, notes
and settings act on.

A folder can be three things, and the picker marks them:

| mark | meaning |
| --- | --- |
| ◆ workspace | has `mi.workspace.toml` — several projects |
| ● project | has `mi.toml` — one project with stages |
| ▸ plain folder | neither; files and the editor work, there is just nothing declared |

Opening a plain folder is deliberate: half of "use this for my project" is
reading and editing files before a manifest exists.

```bash
mi serve -w ~/lab --allow-write      # start with one root and allow opening others
```

Roots opened at runtime are kept for the life of the process; `-w` sets the ones
available immediately.
The server remembers the root you last activated (`~/.mi-harness/server-state.json`)
and reopens it on restart, alongside whatever `-w` says; `--no-restore` turns that
off.
 Opening a folder needs `--allow-write`, since it widens
what the file API can reach.

## Web UI

```console
$ mi serve                  # http://127.0.0.1:8099/  (read-only)
$ mi serve --allow-write    # also plan, run, approve, ingest, curate
```

Without `--allow-write` the server serves records, plots, proposals and the
event log and refuses every POST. With it the browser can also do the things the
CLI does; nothing changes about the audit trail, because the server calls the
same functions and writes the same approvals and records. Two rules still hold:
a heavy stage needs a hmodel-an approval (the 実行 pane has the button, and the
approval is the same fingerprinted file `mi approve` writes), and the agent can
write proposals but never a metric.

The sidebar is a navigator, not a file tree: **やること** (pending proposals,
failed jobs, curate drops, plus a 30-day activity strip), **セッション**,
**提案**, **記録**, **ノート**, **ファイル**, and a **3D** structure viewer.
The workspace and the selected project are remembered across restarts and
reloads.

The **アシスタント** pane runs the agent: sessions, model switching, token/cost,
Markdown answers with tool cards, approvals, and an explicit notice when the
model stops because it hit its output limit.

The 実行 pane plans without executing (a dry run: stage, target, estimated
minutes, allowed/denied and why), submits, ingests a CSV, verifies records,
rebuilds the index, creates a project and resolves citations. The 監視 pane shows
watchdog anomalies, agent diagnoses and recoveries after a restart.

### Running it as a service

`~/.config/systemd/user/mi-serve.service` is the deployment used here:

```ini
ExecStart=%h/mi-harness/.venv/bin/mi serve -w %h/mi-test --host 192.0.2.10 --port 8110 --allow-write
```

`systemctl --user enable --now mi-serve.service`. A server bound beyond loopback
should sit behind an authenticating proxy; here that is Nginx Proxy Manager plus
Authentik (SSO) behind Cloudflare Access. The browser UI and the API share the
origin, so `fetch("api/...")` needs no CORS.

## The record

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

Records are the source of truth. `runs/**/result.json` is meant to be committed;
`.mi/index.sqlite` is a cache you can delete and rebuild with `mi collect`.

`artifacts` name the files a record came from, by project-relative path and
sha256 — never an absolute path, so the project can move or live on a mounted
volume. `mi verify` reports an artifact that is missing or no longer matches its
hash; an empty list is fine (older records have none).

## Execution vs record

One execution often produces many results — loading a 6 GB potential once and
screening forty surfaces is one execution and forty records. The harness keeps
them separate: the runner records the execution, and the project's **plugin**
splits the native output into records.

## Project-specific knowledge lives in a plugin

The harness knows nothing about adsorption energies. A plugin does two things:

- `split(ctx)` — native output → records
- `validate(record)` — reject physically impossible values, with a reason
- `run_spec(params)` — map a proposal's parameters onto a stage run, or `None`

and declares which direction is "better" per metric. A plugin may also supply
`aliases`/`descriptive` (CSV column names) and `bounds` (physical ranges) instead
of putting that vocabulary in the harness. See
[`examples/screening`](examples/screening) and [`prompts/new-project.md`](prompts/new-project.md).

This split is what makes the same code usable across projects: the core never
needs editing, only the manifest and (sometimes) the plugin.

## Proposals: what to try next

`mi propose` fits a Gaussian process to the recorded metrics and ranks unseen
parameters by expected improvement:

```console
$ mi propose --metric dG_H --n 3
dG_H (絶対値が最小), 27 observations
  EI=0.0072  pred |dG_H|=0.325 ± 0.177  dG_H: Ni65 Co35
  EI=0.0014  pred |dG_H|=0.248 ± 0.091  dG_H: Ni85 Co15
  EI=0.0007  pred |dG_H|=0.313 ± 0.109  dG_H: Ni69 Co31
wrote 3 proposals
```

A proposal is **not** a result. It is written to `proposals/<id>.json`
(schema `mi.proposal/1`) with its predicted value and the reason, and stays
`proposed` until a hmodel-an promotes it:

```bash
mi proposals                      # list, with status
mi proposals --status approved
mi promote <id> approved          # or rejected / running / done
```

Three deliberate limits:

- **No extrapolation.** The search stays inside the region the data covers. A GP
  has no information outside it, and expected improvement *rewards* that
  ignorance (large variance) — so proposing 98% Fe would look clever and be
  useless. The default sampler is bounded by the observed box; the alpha plugin
  only moves dopant fractions within measured families.
- **Predictions are objectives.** When the best value is zero (a Sabatier
  descriptor), the model is fitted on `|x|`, so a prediction is a distance from
  the optimum and is reported as `pred |dG_H|=0.25`, not `dG_H=+0.25`.
- **Proposals cannot become records.** Different schema, different directory,
  different code path. An agent can write proposals freely and results not at
  all.

The search space itself lives in the plugin (`features` / `candidates`), not the
harness: the optimiser is generic, the encoding is chemistry.

## Policy

```toml
[stages.dft]
cmd = "bash scripts/run_dft.sh \"{targets}\""
target = "machine"
heavy = true
est_min_per_item = 60
```

A stage that is marked `heavy`, estimates above `MI_BUDGET_MIN` (default 120), or
requests two or more GPUs is refused until approved:

```bash
mi plan dft --items 4      # exits 0, says "承認が必要"
mi approve dft --set ...   # grant 30 min for this exact fingerprint
mi run dft --items 4
```

The approval is a file containing the run's fingerprint and an expiry. Change a
parameter and the fingerprint changes, so the approval no longer applies.

## The agent integration

The Pi extension in [`extensions/mi.ts`](extensions/mi.ts) registers 14 tools
that are thin wrappers over the CLI:

| tool | side effects |
| --- | --- |
| `mi_status`, `mi_records`, `mi_record`, `mi_workspace`, `mi_proposals` | none |
| `mi_new`, `mi_plan` | none (dry run) |
| `mi_report` | writes a Markdown file |
| `mi_propose` | proposals only (never results) |
| `mi_promote` | changes a proposal's status |
| `mi_run` | executes, with a confirmation dialog |
| `mi_approve` | grants one bounded approval |
| `mi_curate` | writes records from a CSV |
| `mi_cite` | resolves citations against Zotero |

It also installs a **gate**: if the agent tries `ssh` to the compute box,
`micromamba`, `pw.x`, or a `run_*.sh` directly, the call is blocked and the agent
is told to use `mi_plan` / `mi_run`. Provenance is not optional, and the agent
cannot bypass it by being creative with the shell.

The domain knowledge an agent needs (what a `dG_H` of `-0.46` means, which
failures are known artefacts) lives in [`skills/mi/SKILL.md`](skills/mi/SKILL.md)
as prose, versioned with the code.

## Commands

| command | purpose |
| --- | --- |
| `mi workspace [LIST]` | list the workspace's projects |
| `mi workspace init DIR --name N` | write `mi.workspace.toml` (members auto-detected) |
| `mi workspace add NAME DIR` / `remove` | edit the member list |
| `mi new <name>` | scaffold a project that runs |
| `mi plugins` | list available plugins |
| `mi jobs [--submit S] [--watch ID] [--cancel ID]` | server jobs |
| `mi files {ls,cat,write}` | browse and edit through the server |
| `mi chat [MSG...] [--status] [--abort]` | the embedded agent |
| `mi agent [cloud|local|key|apply]` | which model the agent uses, and its key |
| `mi settings` | the orchestration view |
| `mi curate <csv>` | normalise a CSV into records |
| `mi cite [--check|--refresh]` | resolve citations against Zotero |
| `mi serve [-w PATH ...]` | server: API, queue, events, viewer |
| `mi status` | stages, record and metric counts |
| `mi plan <stage...>` | dry run: command, target, cost, approval |
| `mi run <stage...>` | execute and collect |
| `mi approve <stage>` | grant a bounded approval |
| `mi ingest <stage>` | import existing native output |
| `mi verify` | check records against the plugin |
| `mi collect` | rebuild the index |
| `mi propose [--metric M]` | Bayesian-optimisation proposals |
| `mi proposals [--status S]` | list proposals |
| `mi promote <id> <status>` | approve / reject a proposal |
| `mi records [--metric M]` | list records or a metric series |
| `mi record <id>` | one record with provenance |
| `mi report [--metric M] [--deck] [--html]` | note / Markdown deck / HTML deck |
| `mi nodes [--add N] [--remove N]` | show / add / remove compute nodes |
| `mi methods` | list the models/methods present in the records |
| `mi note [--new TITLE]` | list, create, or render a lab note |
| `mi brief [--json]` | the material for planning: ranges, factor coverage, budget |
| `mi storage` | where the data lives, and whether it is mounted |
| `mi proposals --run ID` | turn an approved proposal into a run |

All commands accept `--json` for machine-readable output and `-C` to point at a
project root.

## Repository layout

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
skills/mi-project/   how to set up and operate a project
skills/raraiya-dev/  how to change the harness itself
prompts/             reusable prompts
examples/screening/        a working example with fixture data
examples/workspace/  three projects, two of them empty
tests/               pytest, including a TypeScript smoke test
```

## Development

```bash
python3 -m pytest tests -q      # 550 tests (incl. 21 Playwright UI tests)
npm install                     # for the extension smoke test + tsc
npx tsc --noEmit                # typecheck the extension
```

The Python package has no third-party dependencies; pytest, Playwright and
TypeScript are only needed for development. The UI smoke tests
(`tests/test_web_ui.py`) drive headless Chromium against a live `mi serve`;
they skip cleanly when Playwright or its browser is not installed.

## License

MIT
