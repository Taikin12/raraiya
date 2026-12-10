# Changelog

## [0.10.0] - The assistant becomes a workspace, and plans become runs

This release is mostly about the loop around the records: who writes them, how
you find them, how a plan turns into one.

**The agent is configurable from inside the tool.** A model/provider can be set
from `mi agent` or the settings screen, including an arbitrary OpenAI/Anthropic/
Google-compatible URL; keys are stored per provider (0600) and passed through the
environment, never written into `models.json`. `mi agent models` asks the
endpoint what it serves, so a model can be chosen instead of remembered.

**The assistant is a pane, not a strip.** Sessions, model switching, tokens/cost,
Markdown (including pipe tables), tool cards with arguments and results,
approvals, and an explicit "output limit reached" notice when the model stops
because of `length`. A lost terminal event no longer leaves 実行中… forever: the
client asks the server and recovers.

**The sidebar navigates the project, not the filesystem.** やること (pending
proposals, failed jobs, curate drops), セッション, 提案, 記録, ノート, ファイル,
and a 3D structure viewer. The last workspace and project are remembered across
restarts and reloads.

**Planning is material, not invention.** `mi brief` assembles metric ranges,
factor coverage (including factors that never varied), replicates, budget and
heavy stages; the `mi-planning` skill turns that into a plan; the result can be
saved as a note through `mi_note`. `run_spec` lets an approved proposal become a
real job through the normal submission path, so approvals and provenance are not
bypassed.

**Records say when they appeared**, from the execution's start time, the file's
mtime for imports, or `collected_at` as a last resort.

**Storage.** `result_dir`/`native_dir` may live on a mounted volume;
`require_mount` refuses to run when the mount is missing instead of filling the
root disk, and `mi storage` reports what is there.

**Search.** Mixed spaces (log concentrations, ratios, one-hot, integers) with a
constraint hook, constrained EI when feasibility labels exist, and
`mi propose --objectives a,b,c` for a Pareto front instead of one weighted sum.
`optimize.objective()` now honours `better = "max"` (it was minimising it).

## [0.9.3] - `mi workspace init` exists now, and the docs stopped lying

`mi workspace` with no workspace file printed "create one with: mi workspace init
--name materials --members alpha beta", and there was no such command. Added
`init` / `add` / `remove`; `init` discovers members from the mi.toml files
already present, refuses to clobber without `--force`, and exits 2 without
`--name`. The pre-existing `mi workspace <dir>` form still lists.

README: the Web UI section claimed read-only-by-design and that running and
approving stay in the CLI, which stopped being true two releases ago. It now
documents what `--allow-write` unlocks, the two rules that still hold (a heavy
stage needs the same fingerprinted approval as `mi approve`; the agent writes
proposals, never metrics), and the systemd unit as deployed.

362 tests.
## [0.9.2] - Close the last CLI-only capabilities

Three write actions had no server path, so the UI could not reach them:

- `POST /api/projects` — scaffold a project inside the active workspace root and
  add it as a member. Path escapes are refused (400), an existing mi.toml is 422.
- `POST /api/approve` — the human action the plan table has been pointing at.
  Same fingerprint/approval file as `mi approve`, so a later plan reports
  `needs_approval: false`.
- `POST /api/propose` — Bayesian proposals, same code path as `mi propose`;
  422 when there are too few records.
- `GET /api/cite` — resolve `{{cite:KEY}}` against the cache, reporting
  `backend_available` instead of calling Zotero when there is no key.

The 実行 pane gains プロジェクト作成, 承認 and a citation checker; the 提案 pane
gains a generate toolbar. Every result container is `aria-live`, every button
disables while its request is in flight.

### Fixed (found by an independent verification pass)

- `agent._on_exit` read `proc.poll()` after EOF, which can still be `None`
  because the child is not reaped yet. It reported `agent exited (None)` and
  made the exit-code test flaky (1 in ~6 runs). It now waits for the real status.
- Saving settings did not reload the workspace root, so a plan immediately after
  a save still used the old manifest (old cost, old approval state). The root is
  reopened after every settings write.

355 tests, six consecutive clean runs.

## [0.9.1] - Recovery after a restart

A job started with `start_new_session` survives the daemon, but the daemon did not
survive its own memory: the queue is in-process, so after a restart the running
job was missing from the list, its result was never collected, and re-submitting
the stage would run it twice.

`mi/server/recovery.py` reconciles at startup and then watches:

- `execs/*/exec.json` with `status: running` are the orphans;
- an `exit_code.txt` wins over "is the pid alive" — it is written by the child
  just before it goes away;
- a live pid is adopted **only if** `started_after` says the process began after
  the run was recorded. A pid is reused by the OS, so `kill -0` succeeding proves
  only that *something* has that number;
- anything else is marked `failed` with the reason (`process_vanished_without_exit_code`,
  or `pid was reused by another process`), never silently dropped;
- a finished orphan is collected through the same plugin splitter as a live run.

Adopted runs are watched by their own thread, not the job queue: they are already
in flight, and queueing them would be the double-run this prevents.

### Fixed (found by restarting a real server mid-run)

- The local backend never wrote `exit_code.txt`, so recovery declared completed
  runs "vanished". The SSH backend always wrote one; the asymmetry was invisible
  until a restart was actually tested.
- The wrapper that writes the exit code reported its own status. It now runs
  `cmd; code=$?; echo $code > f; exit $code`, so a failing stage is still a
  failure to the caller.

Verified by killing the server while a 60-second stage ran: the job kept running,
the restarted server adopted it, and on completion the record was collected and
served over the API.

334 tests.

## [0.9.0] - Wave 3 and 4

### curate (mi/curate.py, `mi curate`)

A CSV of measurements becomes `mi.result/1` records through a pipeline that is
boring on purpose: alias the columns, convert units, flag what is impossible,
write a report next to the records.

- Column aliases (`dG_H*`, `dGH`, `delta_G_H`) and unit conversion
  (`meV`→`eV`, `kJ/mol`→`eV`, `cm^2/s`→`m^2/s`). An unknown conversion is an
  issue, not a guess.
- A value outside the plugin's physical range is dropped from the records **and
  kept in the report**, with the CSV line number.
- Excel's U+2212 minus sign is accepted.
- The report (`mi.curate/1`) is written even when it is clean: "we looked and
  found nothing" is information.

### literature (mi/literature.py, `mi cite`)

`{{cite:KEY}}` resolves against a local Zotero cache. A key the backend did not
return stays visible in the text.

The anti-fabrication rule is in code, not in a prompt: the only way a citation
label is emitted is that a backend returned the item. `refresh_cache` writes the
cache and writes nothing for a key it could not find, so an offline note cannot
drift into invented references.

Zotero keys are shape-checked (8 upper-case alphanumerics) before any request.

### HTML deck (`mi report --html`)

A single file: inline CSS, inline SVG chart, no `<script>`, no external
requests. It opens from a USB stick or an email attachment. The Markdown deck
stays for reveal.js; this exists for the case where there is no server.

### notifier (mi/server/notify.py)

Three events, not more: `policy.blocked` → 承認待ち, `job.anomaly` → 異常,
`records.collected` → サイクル完了. Configuration in
`~/.mi-harness/notifications.json`; no file means no thread and no requests.

- Slack and Discord payload shapes, generic JSON for anything else.
- Per-(url, kind) throttling, so a flapping job cannot spam.
- A failing webhook is reported in the result, never raised into the server.

### Fixed

- `mi curate` wrote records under the directory name instead of the manifest's
  `[project] name`, so `mi records` could not see them.
- `notes.resolve` crashed on a citation-only note with no index; citations now
  resolve before any database access.
- The metric-reference regex matched `{{cite:...}}`, so a citation was looked up
  as a metric named "cite".
- CSV column matching was case-sensitive, so `dG_H*` in a real spreadsheet was
  not recognised.

316 tests.

## [0.8.1] - Renamed to Raraiya

The product is **Raraiya**. The distribution is `raraiya` (free on PyPI, npm and
GitHub, unlike `cairn`).

The `mi` prefix is unchanged on purpose: the command is still `mi`, the manifest
`mi.toml`, and the schema `mi.result/1`. Renaming those would orphan every
existing project and record; only the name people say out loud changed.

## [0.8.0] - Wave 2: limits and the watchdog

### Hard limits (policy)

- `max_attempts` and `max_total_min` per stage, settable in `mi.toml`; defaults
  are 1 attempt and 240 minutes. Attempts are counted from `execs/*/exec.json`,
  so a loop of failures is what trips it.
- Both are checked **before approval**: a signature is authority, not a budget
  waiver, and no approval should authorise a runaway loop.
- `Verdict` now carries attempt / spent / limits so `mi plan` can explain itself.

### Watchdog

Three failure modes, two of which the exit code cannot see:

- `crash` — nonzero exit;
- `vanished` — pid gone with no exit code (the specified case);
- `stalled` — running but no heartbeat for 15 minutes;
- `suspicious` — the run **succeeds** and logs a physically impossible number.

That last one is the reason this exists: a collapsed slab exits 0 and reports
-8.8 eV, and a job list shows it as fine. The bounds are the plugin's own, so
there is one definition of "impossible", not two.

The model is not in the loop by default. Rules detect; then `watchdog.diagnose`
calls the agent **once** per anomaly, and only inside a budget
(`MI_MAX_DIAGNOSES_PER_JOB`, default 2; `MI_MAX_DIAGNOSES_PER_HOUR`, default 10).
Without an agent it says so rather than inventing a diagnosis. The prompt tells
it not to run anything; its suggestions go through the same policy as any run.

Fixed: `bus.publish("job.anomaly", **anomaly.as_dict())` collided with publish's
own `kind` parameter; the anomaly kind is now namespaced as `anomaly`. The job's
`exit_code` was being lost on failure (reported -1); the worker's return value
now reaches the job record, and a cancelled run reports `cancelled`.

267 tests, including end-to-end: a stage that logs -8.85 eV raises
`job.anomaly` / `job.diagnosis` over SSE, and a clean -0.46 eV run stays quiet.

## [0.7.2] - Wave 1.3: the worker publishes while the job runs

The worker used to run a stage to completion and then publish the last 40 lines.
That is fine for a script and wrong for a console: the job pane was empty for
thirteen minutes and then showed a wall of text.

Now it uses `runner.start` plus a polling loop:

- `job.log` carries the log snapshot each tick, so `mi jobs --watch` and the
  viewer stream live;
- `job.heartbeat` every 5s, so a quiet job still looks alive and a stalled one is
  visible (which is what the watchdog will key on);
- the in-memory log is bounded at 2000 lines and each event carries at most
  16k characters — the file on disk remains the full record;
- `job.finished` reports the real exit code and the exec id.

Cancellation now works on a *running* job: `queue.cancel` flags it and the worker
owns the stopping, because it is the only place holding the Execution. A queued
job is still cancelled outright.

Fixed while wiring the CLI to it:
- `mi jobs --watch` printed `(no jobs)`: `--watch` takes an optional id, so with
  no value it was `""` and falsy. Now checked with `is not None`.
- Watching replayed the whole event history and immediately "finished" on an
  older job. A watcher starts from the newest id
  (`GET /api/events/last-id`).
- Each event carries the log snapshot (good for reconnects), so the CLI tracks
  how many lines it has printed per job instead of dumping the payload.

235 tests, including live-log, heartbeat, cancel-while-running, and
no-duplicate-lines.

## [0.7.1] - Wave 1.2: remote nodes

### Compute nodes

``mi/nodes.py`` reads ``~/.mi-harness/compute_nodes.json`` (override with
``MI_CONFIG_DIR``): named nodes with a kind (local/ssh), host, remote workdir,
GPU indices, and rsync excludes. A missing file means "local only", which is a
working configuration — the harness does not require a registry.

``mi nodes`` lists them, ``--add``/``--remove`` edit them, and a stage selects one
with ``node = "gpu1"`` in ``mi.toml``. A node wins over the target's kind, because
the registry is where real addresses live.

### GPU allocation

``GpuAllocator`` hands out ``CUDA_VISIBLE_DEVICES`` values through exclusive-create
lock files, so two terminals (or two servers) cannot both take GPU 0. Locks record
the owning pid and a stale lock is reclaimed — otherwise a crash would leak a slot
forever. The slot is released in ``wait`` and also if the launch fails.

### SshExecution

rsync the project (excluding ``execs``, or every run would copy the history of
every previous run) → nohup the command in a POSIX sh wrapper that writes
``exit_code.txt`` → poll that file and ``kill -0``. The log is read incrementally
with ``tail -c +OFFSET``.

Per the agreed specification, a vanished pid with no ``exit_code.txt`` reports
``failed`` / ``process_vanished_without_exit_code``. A transient ssh failure is
*not* treated as job failure: the last known state is kept rather than inventing
one. ``cleanup()`` keeps the remote directory, because it holds the only evidence
of what happened.

### Fixed

- A failed launch (unreachable node) used to escape as a traceback. ``start()``
  now writes ``status: failed`` with ``launch_failed: ...`` and returns, so the
  reason is readable in ``exec.json`` and the viewer.
- ``ssh`` timeouts are reported as a run failure, not a ``TimeoutExpired`` stack.
- The execution record is built *before* launching, so a launch failure has
  somewhere to be recorded.

226 tests. The SSH backend is tested against shims that record the command line,
so the protocol (rsync flags, wrapper script, exit-code handling, kill semantics)
is verified without a reachable machine.

## [0.7.0] - Phase 1 / Wave 1 (in progress)

### Execution is now an interface

`runner.run` was a single blocking `subprocess.run`. That is right for a laptop
and wrong for jobs that outlive the server, work on a remote box, and need a
watchdog to look at them *while they run*.

`mi/execution.py` introduces four verbs — `start`, `poll`, `tail`, `stop` — with
two backends:

- `LocalExecution` runs a detached child (`start_new_session=True`) writing to a
  log file rather than a pipe: a pipe would block the child when nobody reads it,
  which is exactly the state during a server restart.
- `DetachedExecution` observes a run only through its pid, its log, and an
  optional `exit_code.txt`. If the pid is gone and no exit code was written it
  reports `failed` / `process_vanished_without_exit_code`, per the agreed
  specification, rather than guessing zero.

`exec.json` gains `status`, `reason`, `pid`, `node`, and `started_at` is written
at start (not only at the end), so a restarted server can re-attach with
`runner.reattach`. Files written before this release still load: `exec` is
accepted in place of `exec_id`, and a missing `status` is inferred from
`exit_code`.

`runner.start` + `runner.wait` are the new seam; `runner.run` is unchanged in
behaviour and now literally `start` then `wait`.

Found by running the CLI, not the unit tests: `wait` was missing `import time`.
A CLI-level test now covers the path a user actually takes.

202 tests.

## [0.6.0] - 2026-11-27

### The CLI is now the whole interface

The web UI had capabilities the CLI lacked (files, jobs, chat, settings), which
made the CLI half an interface and the UI a second implementation. Now `mi`
covers everything and the UI is a view over the same API.

- `mi/client.py`: a stdlib HTTP client for a running server. Target is explicit:
  `--server`, then `MI_SERVER`, then localhost:8099. No discovery.
- `mi jobs` (list / `--submit` / `--watch` / `--cancel`), `mi files`
  (`ls` / `cat` / `write` with an optimistic sha check), `mi chat` (streams the
  agent's answer; asks on the terminal for approvals), `mi settings`.
- These work against a remote server; the local commands keep working with no
  server at all.

### Fixed

- A refusal was being returned as HTTP 200 with `{"error": ...}`, so a client
  could not tell a rejection from a success. It is now 403 via a typed
  `ReadOnly` exception.
- `Client.get(path, ...)` collided with a query parameter named `path`; renamed
  to `endpoint`.

180 tests, including the client exercised against a real in-process server.

## [0.5.0] - 2026-11-27

### Runs on someone else's machine

- `Dockerfile` + `docker-compose.yml`: `docker compose up` serves the bundled
  example; `docker-compose.rw.yml` mounts your own folder read/write. No Python
  or Node to install.
- The index falls back to an in-memory database when the project is mounted
  read-only, which is the normal container case. A read-only mount had made the
  viewer fail with "unable to open database file".
- CI on Python 3.11/3.12/3.13, the extension typecheck + smoke test, and a
  container job that runs the image and asserts the API answers.

### Attribution

- `mi/identity.py`: resolve who is acting from an explicit flag, a reverse-proxy
  header (Cloudflare Access, Authentik, X-Auth-Request-*), `MI_ACTOR`, or the OS
  user. Unknown is a reported answer, not a guess.
- The actor is carried into `exec.json`, records, note authorship, and
  `approved_by` on proposals.

### Notes and settings

- Notes under `<project>/notes/` with `{{metric}}` / `{{median:metric}}`
  references filled from records; unresolved references stay visible.
- `mi/config.py` edits `mi.toml` by replacing only the touched table, so
  comments survive. Guard rails: a stage in use cannot be removed, a target in
  use cannot be removed, a stage must keep a command and a defined target, and
  every write is versioned by sha256.
- Workspaces can be opened at runtime; a folder with no manifest opens as plain
  files.

### Fixed

- `mi/cli.py` defined four commands twice each (the later copy won, so the older
  implementation was running). A test now rejects duplicate top-level functions.
- `GET /api/settings` handler had also been inserted into `do_POST`, and
  `Bus.publish("config.saved", kind=…)` collided with its own parameter.

## [0.4.0] - 2026-11-27

### Rename: Raraiya

A cairn is a stack of stones marking the path for whoever comes next; every
computed number leaves a marker with the evidence of how it was made.

The product is **Raraiya**. The distribution is `raraiya` (the bare names were
taken on PyPI and npm), and the CLI, config file (`mi.toml`) and schema
(`mi.result/1`) keep the `mi` prefix so existing projects are untouched.

### Resident server

- `mi serve` now runs the server, not a read-only sidecar: API, job queue, event
  stream, and viewer in one long-lived process. The CLI and the agent are
  clients of the same API.
- `mi/server/events.py` — bounded-replay event bus (SSE, future webhooks).
- `mi/server/queue.py` — one worker by default (one GPU, one compute box);
  in-memory, because a job is a request and the record is the artifact.
- `mi/server/worker.py` — resolves, runs, streams the log tail, collects.
- `mi/server/http.py` — stdlib server; GET reads, POST jobs/promotions gated by
  `--allow-write` and an optional bearer token.
- Removed a `cmd_serve` that had been duplicated three times by earlier edits.

## [0.3.0] - 2026-11-27

### Ecosystem layer

- **Workspaces**: `mi.workspace.toml` lists member projects. `mi workspace` shows
  them with their status, `mi --member NAME <cmd>` targets one from the workspace
  root, and `mi serve` gets a project picker. Members stay independent, so each
  project is still usable on its own.
- **`mi new <name>`**: scaffolds a project that already runs — manifest, plugin
  stub, example stage, README. It uses the generic plugin by default so
  `mi run`, `mi ingest` and `mi report` work before any custom code is written.
- **`mi plugins`**: lists built-in and local plugins. A project plugin shadows a
  bundled one of the same name, so `her` can be forked locally.
- **`mi serve`**: a read-only web UI (no build step, DADS tokens, no external
  requests) with records, plots, proposals, and an empty state that says what to
  run next. Running and approving stay in the CLI.

### Fixes found by running against real data

- `mi propose` hung on 66 observations: the plugin's sample count was being
  passed the proposal count (`n*40` per proposal), and candidate de-duplication
  re-encoded every candidate inside an O(n²) loop.
- `mi records`/`report` mixed MLP models in one ranking. Added `--method` and
  `mi methods`; the UI defaults to the best-covered method instead of blending
  approximations.
- Replicate seeds are grouped (`NiFe25s3_111` → `NiFe25_111`) and reported as
  mean ± sample sd with n, which reproduces HER's `summary.csv` means exactly.
- Generic plugin used the directory name as the project name, so a project whose
  directory differed from `[project] name` appeared to have no records.
- `mi serve` shared one sqlite connection across request threads; it now opens
  one per request.
- The plugin cache was keyed by name only, so `MI_PLUGIN_PATH` could not shadow
  a bundled plugin that had already been loaded.

## [0.2.0] - 2026-11-27

### Bayesian optimisation

- `mi propose` fits a Gaussian process (RBF kernel, per-point noise) to recorded
  metrics and ranks unseen parameters by expected improvement. Pure Python, no
  numpy.
- Proposals are written to `proposals/<id>.json` with the `mi.proposal/1` schema,
  with a predicted value, its uncertainty, and the reason. They are **not**
  records: separate schema, directory, and code path, so an agent can create
  proposals freely and results not at all.
- `mi proposals` and `mi promote` list and decide them.
- The search space lives in the plugin (`features` / `candidates`). The default
  sampler is bounded by the observed box; the HER plugin varies dopant fractions
  only within measured binary families.
- Proposals report the objective (`pred |dG_H|=0.25`), not a signed metric, when
  the best value is zero.
- Pi tools: `mi_propose`, `mi_proposals`, `mi_promote`.

## [0.1.0] - 2026-11-26

Initial release.

### Core

- `mi.toml` manifest: stages, dependencies, targets (local / ssh / docker),
  declared cost.
- `mi.result/1` record contract, validated on read and write.
- Execution with provenance (`exec.json`: argv, git revision, host, exit code,
  timings), deterministic fingerprints, and idempotent re-runs.
- SQLite index that is disposable: `mi collect` rebuilds it from records.
- Plugin interface for project-specific parsing and validation, with a
  `generic` fallback and a bundled `her` plugin.
- Cost estimation and fingerprinted, time-limited approvals for heavy stages.
- Note and deck generation from records.

### Agent integration

- Pi extension with seven tools over the CLI.
- A gate that blocks direct compute (ssh/micromamba/pw.x/run_*.sh) so results
  cannot bypass the record contract.
- A `mi` skill describing the domain: Sabatier direction, known foundation-MLP
  failures, benchmark materials, seed spread.

### Example and tests

- `examples/screening` with fixture data covering ingest, verify, collect, report.
- 57 tests, including a TypeScript smoke test that compiles the extension and
  exercises the gate without needing a model.
