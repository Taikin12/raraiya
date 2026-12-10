"""``mi`` — the command line, and the primary interface.

Everything the web UI does is available here. Commands split in two:

* **local** — status, brief, records, plan, run, approve, propose, report, note, new:
  they read the project and write records directly.
* **server-backed** — jobs, chat, files, settings: they talk to a running
  ``mi serve`` (``--server``, ``$MI_SERVER``, or localhost:8099), because they
  need a long-lived process.

Every subcommand speaks JSON with ``--json`` so an agent or a UI can consume the
same output a human sees. Exit codes:

  0 success · 1 user error · 2 refused by policy · 3 verification failure
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import __version__
from . import brief as brief_mod
from . import client as client_mod
from . import manifest as manifest_mod
from . import curate as curate_mod
from . import literature as lit_mod
from . import nodes as nodes_mod
from . import notes as notes_mod
from . import optimize, policy, proposal as proposal_mod, registry, report, runner, scaffold, workspace as workspace_mod
from .plugin import ExecContext, load as load_plugin
from .record import RecordError, discover, write_record


def _project(args):
    """Resolve the project for a command.

    ``-C`` wins. Otherwise, if the command names a member of the enclosing
    workspace, use that member: ``mi --ws her status`` from the workspace root is
    the natural way to talk about several projects.
    """
    if args.project:
        return manifest_mod.load(args.project)
    member = getattr(args, "member", None)
    if member:
        ws = workspace_mod.load()
        found = ws.get(member)
        if found is None:
            raise manifest_mod.ManifestError(f"workspace {ws.name} has no member {member!r}")
        if not found.ok:
            raise manifest_mod.ManifestError(f"{member}: {found.error}")
        return found.project
    return manifest_mod.load()


def _db(project):
    return registry.connect(project.root / ".mi" / "index.sqlite")


def _actor(args) -> str:
    from .identity import resolve
    return resolve(explicit=getattr(args, "actor", "") or "").name


def _client(args):
    return client_mod.Client(getattr(args, "server", "") or "")


def emit(obj, as_json: bool, pretty_fn=None) -> None:
    if as_json:
        print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))
    elif pretty_fn:
        pretty_fn(obj)
    else:
        print(obj)


# ---------------------------------------------------------------- commands

def _workspace_root(args) -> Path:
    """`--path` wins, else the single positional (list/init), else here."""
    if args.path:
        return Path(args.path).expanduser().resolve()
    rest = args.rest or []
    if len(rest) > 1:
        raise manifest_mod.ManifestError("too many arguments")
    return Path(rest[0] if rest else ".").expanduser().resolve()


def _workspace_init(args) -> int:
    try:
        root = _workspace_root(args)
    except manifest_mod.ManifestError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if not args.name:
        print("workspace init needs --name", file=sys.stderr)
        return 2
    existing = root / workspace_mod.WORKSPACE_FILE
    if existing.is_file() and not args.force:
        print(f"{existing} already exists (use --force to rewrite)", file=sys.stderr)
        return 1
    members = list(args.members)
    if not members:
        members = sorted(
            p.name for p in root.iterdir()
            if p.is_dir() and (p / "mi.toml").is_file()
        ) if root.is_dir() else []
    workspace_mod.write(root, args.name, members)
    emit({"workspace": args.name, "root": str(root), "members": members}, args.json,
         lambda d: print(f"wrote {Path(d['root'])/workspace_mod.WORKSPACE_FILE} "
                         f"({len(d['members'])} members: {', '.join(d['members']) or 'none'})"))
    return 0


def _workspace_member(args) -> int:
    rest = args.rest or []
    if not rest:
        print(f"workspace {args.action} needs a project name", file=sys.stderr)
        return 2
    name = rest[0]
    try:
        root = Path(rest[1] if len(rest) > 1 else (args.path or ".")).expanduser().resolve()
    except (IndexError, TypeError):
        root = Path(".").resolve()
    try:
        if args.action == "add":
            path = workspace_mod.add_member(root, name)
        else:
            path = workspace_mod.remove_member(root, name)
    except manifest_mod.ManifestError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    ws = workspace_mod.load(root)
    emit({"workspace": ws.name, "members": [m.path.name for m in ws.members]}, args.json,
         lambda d: print(f"{d['workspace']}: {', '.join(d['members'])}"))
    return 0


_WORKSPACE_ACTIONS = ("list", "init", "add", "remove")


def cmd_workspace(args) -> int:
    # `mi workspace <path>` predates the sub-actions and must keep working, so a
    # first positional that is not an action is read as the root.
    if args.action not in _WORKSPACE_ACTIONS:
        args.rest = [args.action, *(args.rest or [])]
        args.action = "list"
    if args.action == "init":
        return _workspace_init(args)
    if args.action in ("add", "remove"):
        return _workspace_member(args)
    try:
        ws = workspace_mod.load(_workspace_root(args))
    except manifest_mod.ManifestError as exc:
        print(f"{exc}", file=sys.stderr)
        print("create one with: mi workspace init <dir> --name materials --members alpha gamma", file=sys.stderr)
        return 1
    payload = {
        "workspace": ws.name,
        "root": str(ws.root),
        "members": [
            {
                "name": m.name,
                "path": str(m.path),
                "ok": m.ok,
                "error": m.error,
                "stages": sorted(m.project.stages) if m.project else [],
                "plugin": m.project.plugin if m.project else "",
            }
            for m in ws.members
        ],
    }

    def pretty(data):
        print(f"{data['workspace']}  ({data['root']})")
        for m in data["members"]:
            if m["ok"]:
                print(f"  ok    {m['name']:<14} plugin={m['plugin']:<10} stages={', '.join(m['stages'])}")
            else:
                print(f"  FAIL  {m['name']:<14} {m['error']}")

    emit(payload, args.json, pretty)
    return 0


def cmd_workspace_init(args) -> int:
    root = Path(args.path or ".").expanduser().resolve()
    members = list(args.members or [])
    path = workspace_mod.write(root, args.name or root.name, members)
    print(f"wrote {path}")
    for name in members:
        member_dir = root / name
        if (member_dir / "mi.toml").is_file():
            print(f"  {name}: existing project")
            continue
        if args.create:
            written = scaffold.create(member_dir, name, plugin=args.plugin)
            print(f"  {name}: scaffolded ({len(written)} files)")
        else:
            print(f"  {name}: no mi.toml yet (use --create)")
    return 0


def cmd_new(args) -> int:
    root = Path(args.path or args.name).expanduser().resolve()
    try:
        written = scaffold.create(root, args.name, plugin=args.plugin, force=args.force)
    except FileExistsError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    emit(
        {"project": args.name, "root": str(root), "files": [str(p) for p in written]},
        args.json,
        lambda d: print(f"created {d['project']} at {d['root']}\n  "
                        + "\n  ".join(str(Path(f).relative_to(d["root"])) for f in d["files"])),
    )
    return 0


def cmd_plugins(args) -> int:
    """List the plugins the harness can load."""
    from importlib import resources

    bundled = []
    base = resources.files("mi").joinpath("plugins")
    for entry in sorted(p.name for p in base.iterdir() if p.name.endswith(".py")):
        if entry == "__init__.py":
            continue
        plugin = load_plugin(entry[:-3])
        bundled.append({
            "name": plugin.name,
            "source": "builtin",
            "better": plugin.better,
            "references": sorted(getattr(plugin, "references", set())),
        })

    external = []
    for path in args.path or []:
        directory = Path(path).expanduser()
        if not directory.is_dir():
            continue
        for file in sorted(directory.glob("*.py")):
            if file.name.startswith("_"):
                continue
            import os
            os.environ["MI_PLUGIN_PATH"] = str(directory)
            plugin = load_plugin(file.stem)
            external.append({"name": plugin.name, "source": str(file), "better": plugin.better})

    payload = bundled + external
    def pretty(rows):
        for r in rows:
            print(f"{r['name']:<14} {r['source']}")
            if r.get("better"):
                print(f"  better: {r['better']}")
    emit(payload, args.json, pretty)
    return 0


def cmd_jobs(args) -> int:
    """List, submit, cancel, or watch jobs on a running server."""
    client = _client(args)
    if args.cancel:
        emit(client.cancel(args.cancel), args.json, lambda r: print(f"cancelled: {r}"))
        return 0
    if args.submit:
        job = client.submit(
            args.submit,
            project=getattr(args, "member", "") or "",
            params=dict(args.set or {}),
        )
        emit(job, args.json, lambda j: print(f"submitted {j.get('id')} ({j.get('stage')})"))
        return 0
    if args.watch is not None:
        return _watch_job(client, args)
    jobs = client.jobs()
    def pretty(rows):
        if not rows:
            print("(no jobs)")
            return
        for j in rows:
            exit_code = j.get("exit_code")
            print(f"{j['id']:<10} {j.get('status',''):<9} {j.get('stage',''):<12} "
                  f"{('exit ' + str(exit_code)) if exit_code is not None else '':<8} "
                  f"{j.get('actor') or ''}")
    emit(jobs, args.json, pretty)
    return 0


def _watch_job(client, args) -> int:
    """Follow a job to completion, printing only new log lines.

    The server sends the log *snapshot* with each event (so a reconnecting client
    can rebuild it), which means printing the payload verbatim would repeat every
    earlier line. Track how many lines were printed per job and show the rest.
    """
    printed: dict[str, int] = {}
    # Start from "now": replaying the whole history would immediately report an
    # older job as the one we were waiting for.
    last_id = client.events_last_id()
    for event in client.events(last_id=last_id):
        payload = event.get("payload") or {}
        job_id = payload.get("id") or ""
        kind = event.get("kind")

        if kind == "job.log":
            lines = payload.get("log") or []
            already = printed.get(job_id, 0)
            for line in lines[already:]:
                print(line)
            printed[job_id] = len(lines)

        elif kind == "job.heartbeat":
            # A quiet job should still look alive.
            print(f"  … {payload.get('elapsed', 0)}s", file=sys.stderr)

        elif kind == "job.anomaly":
            print(f"\n[{payload.get('anomaly')}] {payload.get('detail')}", file=sys.stderr)

        elif kind == "job.diagnosis":
            if payload.get("skipped"):
                print(f"  診断なし: {payload['skipped']}", file=sys.stderr)
            elif payload.get("reply"):
                print(f"  診断: {payload['reply']}", file=sys.stderr)

        elif kind == "job.cancelled":
            print(f"{job_id}: cancelled", file=sys.stderr)

        elif kind == "job.finished":
            if args.watch and job_id != args.watch:
                continue
            print(f"{job_id}: {payload.get('status')} (exit {payload.get('exit_code')})")
            return 0 if payload.get("exit_code") == 0 else 1
    return 0


def cmd_files(args) -> int:
    """List, read, or write files through the server."""
    client = _client(args)
    project = getattr(args, "member", "") or ""
    if args.action == "ls":
        data = client.tree(args.path or "", project=project)
        entries = data.get("entries") or []
        def pretty(rows):
            for e in rows:
                size = f"{e['size']:>9}" if e["kind"] == "file" else "        -"
                print(f"{'dir ' if e['kind'] == 'dir' else 'file'} {size}  {e['name']}")
        emit(entries, args.json, pretty)
        return 0
    if args.action == "cat":
        if not args.path:
            print("cat needs a path", file=sys.stderr)
            return 1
        data = client.read(args.path, project=project)
        emit(data, args.json, lambda d: print(d.get("text", ""), end=""))
        return 0
    if args.action == "write":
        if not args.path:
            print("write needs a path", file=sys.stderr)
            return 1
        text = sys.stdin.read() if args.stdin else (args.text or "")
        sha = None
        if args.expect_sha:
            current = client.read(args.path, project=project)
            sha = current.get("sha256")
        result = client.write(args.path, text, sha256=sha, project=project)
        emit(result, args.json, lambda r: print(f"wrote {r['path']} ({r['size']} bytes)"))
        return 0
    print("usage: mi files {ls,cat,write}", file=sys.stderr)
    return 1


def cmd_agent(args) -> int:
    """Configure which model the embedded agent talks to."""
    from . import agentconfig as ac

    action = args.action

    def show(payload=None):
        data = payload or ac.status()
        if args.json:
            emit(data, True)
            return 0
        if not data.get("ok"):
            print(f"設定エラー: {data.get('error')}", file=sys.stderr)
            return 1
        cfg = data["config"]
        print(f"モデル: {cfg['describe']}")
        if cfg["kind"] != "none":
            print(f"  種類    : {cfg['kind']}")
            if cfg["kind"] == "local":
                print(f"  接続先  : {cfg['base_url']}  ({cfg['api']})")
            else:
                print(f"  プロバイダ: {cfg['provider']}")
            print(f"  APIキー : {'あり' if cfg['has_key'] else 'なし'}")
        applied = cfg.get("applied") or {}
        if cfg["ready"] and not applied.get("ok"):
            # Configured, but Pi will not see it. Saying "準備完了: はい" here
            # would send the user looking in the wrong place.
            print("  準備完了: いいえ")
            print(f"           {applied.get('reason') or 'models.json に反映されていません'}")
        else:
            print(f"  準備完了: {'はい' if cfg['ready'] else 'いいえ'}")
        probe = data.get("probe") or {}
        if cfg["kind"] == "local":
            print(f"  疎通    : {'OK' if probe.get('ok') else 'NG'} {probe.get('note') or probe.get('error') or ''}".rstrip())
        models = ac.models_json_path()
        print(f"  models.json: {models} {'(あり)' if models.is_file() else '(なし)'}")
        return 0

    if action == "keys":
        rows = ac.list_keys()
        if args.json:
            emit({"keys": rows, "current": ac.load().key_id()}, True)
            return 0
        if not rows:
            print("保存されたキーはありません")
            return 0
        print(f"現在のプロバイダ: {ac.load().key_id() or '(未設定)'}")
        for row in rows:
            mark = "*" if row.get("in_use") else " "
            extra = " (旧形式)" if row.get("legacy") else ""
            print(f" {mark} {row['id']:<28} {row['hint']}{extra}")
        print("\n切り替え: mi agent use-key <id>   （保存済みのキーを今の設定に適用）")
        return 0

    if action == "use-key":
        target = args.name or args.model
        if not target:
            print("usage: mi agent use-key <provider>", file=sys.stderr)
            return 2
        secret = ac.read_key(target)
        if not secret:
            print(f"{target} のキーは保存されていません。保存済み: "
                  + ", ".join(r["id"] for r in ac.list_keys() if not r.get("legacy")),
                  file=sys.stderr)
            return 1
        current = ac.load()
        if current.kind == "cloud":
            current.provider = target
            ac.save(current)
        print(f"{target} のキーを使います（{len(secret)} 文字）", file=sys.stderr)
        return show()

    if action == "models":
        result = ac.probe(models=True)
        if args.json:
            emit(result, True)
            return 0 if result.get("ok") else 1
        for name in result.get("models") or []:
            print(name)
        if not result.get("ok"):
            print(result.get("error") or "取得できません", file=sys.stderr)
        return 0 if result.get("ok") else 1

    if action in ("show", "providers"):
        if action == "providers":
            rows = [{"name": k, **v} for k, v in ac.CLOUD_PROVIDERS.items()]
            if args.json:
                emit({"providers": rows, "local": ac.LOCAL_PRESETS}, True)
            else:
                print("クラウド（--provider に指定）:")
                for name, meta in ac.CLOUD_PROVIDERS.items():
                    print(f"  {name:<12} {meta['label']:<12} ${meta['env']}")
                print("ローカル（Web UI のプリセット）:")
                for name, meta in ac.LOCAL_PRESETS.items():
                    print(f"  {name:<12} {meta['baseUrl']}")
            return 0
        return show()

    if action == "clear":
        ac.clear_key()
        ac.save(ac.AgentConfig())
        return show({"ok": True, "config": ac.load().public(), "probe": {"ok": False, "error": "未設定"}})

    try:
        current = ac.load()
    except ac.AgentConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    if action == "set":
        if not args.model:
            print("usage: mi agent set --model <id>", file=sys.stderr)
            return 2
        current.model = args.model
        if not current.kind or current.kind == "none":
            print("先に `mi agent cloud --provider ...` か `mi agent local --base-url ...` を実行してください",
                  file=sys.stderr)
            return 2
    elif action == "cloud":
        if not args.provider:
            print("usage: mi agent cloud --provider openai --model <id>", file=sys.stderr)
            return 2
        current.kind = "cloud"
        current.provider = args.provider
        meta = ac.CLOUD_PROVIDERS.get(args.provider, {})
        # An unknown provider id with a URL is a deliberate "other endpoint"
        # (a gateway, a proxy, a rented GPU): Pi requires baseUrl + api for any
        # provider it does not ship, so refuse early rather than write a
        # models.json entry that Pi silently ignores.
        if not meta and not args.base_url:
            print(f"unknown provider {args.provider!r}. "
                  "For a custom endpoint pass --base-url (and --api if it is not "
                  "OpenAI-compatible).", file=sys.stderr)
            return 2
        current.api = args.api if args.api != "openai-completions" else meta.get("api", args.api)
        current.base_url = args.base_url
        if args.model:
            current.model = args.model
    elif action == "local":
        current.kind = "local"
        current.provider = ""
        current.base_url = args.base_url or current.base_url or ac.LOCAL_PRESETS["ollama"]["baseUrl"]
        current.api = args.api
        if args.model:
            current.model = args.model
        # A model is not required: connect first, list what the endpoint serves
        # with `mi agent models`, then pick. Forcing the id up front made the
        # first step impossible.
    elif action == "key":
        # First positional (if any) names the provider this key belongs to.
        provider_for_key = args.name or args.provider or ""
        secret = args.key
        if not secret and not sys.stdin.isatty():
            secret = sys.stdin.read().strip()
        if not secret:
            print("usage: mi agent key --key <KEY>   (or pipe it on stdin)", file=sys.stderr)
            return 2
        path = ac.set_key(secret, provider_for_key)
        stored_for = provider_for_key or ac.load().key_id()
        print(f"保存しました: {path} (0600) — {stored_for}", file=sys.stderr)
    elif action == "apply":
        changed = ac.apply_to_pi()
        models = ac.write_models_json(current)
        if args.json:
            emit({"settings_changed": changed, "models_json": str(models) if models else None}, True)
        else:
            print(f"settings.json 更新: {', '.join(changed) if changed else '変更なし'}")
            print(f"models.json: {models or 'なし'}")
        return 0

    if args.extra:
        current.extra_models = sorted(set(current.extra_models) | set(args.extra))
    try:
        ac.save(current)
    except ac.AgentConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return show()


def cmd_chat(args) -> int:
    """Talk to the embedded agent through a running server."""
    client = _client(args)
    if args.status:
        emit(client.chat_status(), args.json, lambda s: print(
            f"{'connected' if s.get('connected') else 'not connected'}"
            + (f" · {s.get('command')}" if s.get("command") else "")
            + (f" · {s.get('error')}" if s.get("error") else "")))
        return 0 if client.chat_status().get("connected") else 1
    if args.abort:
        emit(client.abort(), args.json, lambda r: print(r))
        return 0
    message = " ".join(args.message).strip()
    if not message:
        print("nothing to send", file=sys.stderr)
        return 1

    project = getattr(args, "member", "") or ""
    started = client.chat(message, project=project)
    if started.get("error"):
        print(started["error"], file=sys.stderr)
        return 1
    if args.no_wait:
        emit(started, args.json, lambda r: print(f"started {r.get('id')}"))
        return 0

    # Print the reply as it streams, so this behaves like a chat prompt rather
    # than "send and then discover nothing happened".
    for event in client.events():
        kind = event.get("kind")
        payload = event.get("payload") or {}
        if kind == "chat.delta":
            sys.stdout.write(payload.get("text", ""))
            sys.stdout.flush()
        elif kind == "chat.tool":
            if payload.get("phase") == "start":
                print(f"\n[{payload.get('name')}]", file=sys.stderr)
        elif kind == "chat.approval":
            print(f"\n[approval] {payload.get('title')}: {payload.get('message')}",
                  file=sys.stderr)
            prompt = "許可しますか? [y/N] "
            answer = input(prompt).strip().lower() if sys.stdin.isatty() else "n"
            client.answer(payload.get("id", ""), confirmed=answer in ("y", "yes"))
        elif kind == "chat.error":
            print(f"\n{payload.get('message')}", file=sys.stderr)
            return 1
        elif kind in ("chat.done", "chat.agent_end"):
            print()
            return 0
    return 0


def cmd_settings(args) -> int:
    """Show the orchestration settings.

    Prefers a running server (so it reflects the same view the UI uses), but
    falls back to reading mi.toml directly, because "show me my settings" must
    work before anything is deployed.
    """
    client = _client(args)
    if args.server or client.alive():
        data = client.settings(project=getattr(args, "member", "") or "")
        emit(data, args.json, _print_settings)
        return 0
    project = _project(args)
    from . import config as config_mod
    view = config_mod.view(project.root)
    emit(view, args.json, _print_settings)
    return 0


def _print_settings(view: dict) -> None:
    project = view.get("project") or {}
    print(f"project: {project.get('name')}  plugin={project.get('plugin', 'generic')}")
    print("targets:")
    for name, t in sorted((view.get("targets") or {}).items()):
        print(f"  {name:<12} {t.get('kind'):<8} {t.get('host') or ''}")
    print("stages:")
    for name, st in sorted((view.get("stages") or {}).items()):
        flags = []
        if st.get("heavy"):
            flags.append("heavy")
        if st.get("gpu"):
            flags.append(f"gpu{st['gpu']}")
        print(f"  {name:<12} {st.get('target'):<10} {st.get('est_min_per_item') or 0:>6} min  "
              f"{' '.join(flags)}")
        if st.get("deps"):
            print(f"  {'':<12} deps: {', '.join(st['deps'])}")


def cmd_nodes(args) -> int:
    """Show, add, or remove compute nodes."""
    if args.add:
        registry = _quiet_load_nodes()
        spec = {"kind": args.kind}
        if args.host:
            spec["host"] = args.host
        if args.workdir:
            spec["workdir"] = args.workdir
        if args.gpus:
            spec["gpus"] = [int(g) for g in args.gpus.replace(",", " ").split()]
        registry[args.add] = nodes_mod._parse(args.add, spec)
        path = nodes_mod.write(registry, default=args.default or nodes_mod.default_node())
        print(f"wrote {path}")
        return 0
    if args.remove:
        registry = _quiet_load_nodes()
        if args.remove not in registry:
            print(f"no such node: {args.remove}", file=sys.stderr)
            return 1
        if args.remove == "local":
            print("the local node is built in and cannot be removed", file=sys.stderr)
            return 1
        del registry[args.remove]
        nodes_mod.write(registry, default=nodes_mod.default_node())
        print(f"removed {args.remove}")
        return 0

    registry = _quiet_load_nodes()
    default = nodes_mod.default_node()
    payload = {
        "path": str(nodes_mod.nodes_path()),
        "default": default,
        "nodes": [{**n.as_dict(), "default": n.name == default, "held_gpus": nodes_mod.GpuAllocator().held(n)}
                  for n in registry.values()],
    }
    def pretty(p):
        print(f"registry: {p['path']}")
        for n in sorted(p["nodes"], key=lambda n: n["name"]):
            mark = "*" if n["default"] else " "
            gpus = f" gpus={n['gpus']}" if n["gpus"] else ""
            held = f" in-use={n['held_gpus']}" if n["held_gpus"] else ""
            print(f"{mark} {n['name']:<10} {n['kind']:<6} {n['host'] or '-':<20}"
                  f" {n['workdir'] or ''}{gpus}{held}")
    emit(payload, args.json, pretty)
    return 0


def _quiet_load_nodes():
    try:
        return nodes_mod.load()
    except nodes_mod.NodeError as exc:
        print(f"{exc}", file=sys.stderr)
        raise SystemExit(1)


def cmd_curate(args) -> int:
    """Normalise a raw CSV into records, with a report of what was flagged."""
    project = _project(args)
    source = Path(args.source).expanduser()
    if not source.is_file():
        print(f"no such file: {source}", file=sys.stderr)
        return 1

    plugin = load_plugin(project.plugin)
    bounds: dict | None = None
    plugin_bounds = getattr(plugin, "bounds", None)
    if plugin_bounds:
        bounds = dict(plugin_bounds)
    if args.bounds:
        if bounds is None:
            bounds = {}
        for pair in args.bounds:
            if "=" not in pair:
                print(f"--bounds expects metric=lo,hi, got {pair!r}", file=sys.stderr)
                return 1
            name, rng = pair.split("=", 1)
            lo, _, hi = rng.partition(",")
            bounds[name.strip()] = (float(lo), float(hi))

    targets = {}
    for pair in args.unit or []:
        if "=" not in pair:
            print(f"--unit expects name=unit, got {pair!r}", file=sys.stderr)
            return 1
        name, unit = pair.split("=", 1)
        targets[name.strip()] = unit.strip()

    try:
        rows, report = curate_mod.curate(source, plugin=plugin,
                                         unit_targets=targets, bounds=bounds)
    except curate_mod.CurateError as exc:
        print(f"{exc}", file=sys.stderr)
        return 1

    if args.dry_run:
        payload = {"rows": len(rows), "report": report.as_dict()}
        emit(payload, args.json, lambda p: print(
            f"{p['rows']} rows curated, "
            f"{len(p['report']['issues'])} issues, {len(p['report']['dropped'])} dropped"))
        return 0

    written = curate_mod.write_curated(project.root, rows, report,
                                       stage=args.stage, project=project.name)
    db = _db(project)
    try:
        registry.collect(project.root, project.result_dir, db)
    finally:
        db.close()
    written["project"] = project.name
    emit(written, args.json, lambda w: print(
        f"wrote {w['records']} records ({w['rows_in']} rows in, "
        f"{w['issues']} issues, {w['dropped']} dropped) → {w['report']}"))
    for issue in report.dropped[:10]:
        print(f"  dropped row {issue.row} {issue.column}={issue.value}: {issue.reason}",
              file=sys.stderr)
    return 0


def cmd_cite(args) -> int:
    """Check, refresh, or list citations from Zotero."""
    project = _project(args)
    workspace = project.root
    cache = lit_mod.load_cache(workspace)

    if args.check:
        zotero = lit_mod.Zotero()
        available = zotero.available()
        body = args.check
        resolution = lit_mod.resolve(body, zotero=zotero, cache=cache)
        payload = {**resolution.as_dict(), "backend_available": available}
        def pretty(p):
            print(p["body"])
            if p["bibliography"]:
                print("\n文献:")
                for line in p["bibliography"]:
                    print(f"  {line}")
            if p["unresolved"]:
                print(f"\n未解決: {', '.join(p['unresolved'])}", file=sys.stderr)
                if not p["backend_available"]:
                    print("  （Zotero に接続できません: ZOTERO_API_KEY か "
                          "デスクトップ版を起動してください）", file=sys.stderr)
        emit(payload, args.json, pretty)
        return 3 if resolution.unresolved else 0

    if args.refresh:
        keys = [k.strip() for k in args.refresh.replace(",", " ").split() if k.strip()]
        result = lit_mod.refresh_cache(keys, workspace=workspace)
        emit(result, args.json, lambda r: print(
            "Zotero 未接続" if not r["available"]
            else f"found {len(r['found'])}, missing {len(r['missing'])}"))
        return 0 if result["available"] else 1

    items = cache
    payload = [{"key": k, **v} for k, v in sorted(items.items())]
    emit(payload, args.json, lambda rows: [print(f"{r['key']}  {r.get('year', ''):<6} {r.get('title', '')[:70]}")
                                          for r in rows] or print("(cache is empty)"))
    return 0


def cmd_serve(args) -> int:
    """Run the resident server: API, events, and the viewer."""
    from .server.http import serve

    # --workspace is repeatable; a single root is the common case.
    roots: list[Path] = []
    for entry in (args.workspace or []):
        roots.append(Path(entry).expanduser())
    if not roots:
        try:
            root = _project(args).root
            roots = [root.parent if (root.parent / "mi.workspace.toml").is_file() else root]
        except manifest_mod.ManifestError:
            found = workspace_mod.find()
            roots = [found or Path.cwd()]

    serve(
        roots=roots,
        host=args.host,
        port=args.port,
        workers=args.workers,
        allow_write=args.allow_write,
        token=os.getenv("MI_SERVER_TOKEN", "") if args.token is None else args.token,
        agent_command=args.agent or os.getenv("MI_AGENT_COMMAND", ""),
        restore=not getattr(args, "no_restore", False),
    )
    return 0


def cmd_status(args) -> int:
    project = _project(args)
    db = _db(project)
    records = db.execute("SELECT COUNT(*) c FROM records WHERE project=?", (project.name,)).fetchone()["c"]
    metrics = db.execute(
        "SELECT COUNT(DISTINCT name) c FROM metrics m JOIN records r ON r.id=m.record_id WHERE r.project=?",
        (project.name,),
    ).fetchone()["c"]
    execs = db.execute(
        "SELECT COUNT(*) c FROM executions WHERE project=?", (project.name,)
    ).fetchone()["c"]
    payload = {
        "project": project.name,
        "root": str(project.root),
        "stages": sorted(project.stages),
        "records": records,
        "metrics": metrics,
        "executions": execs,
    }
    def pretty(p):
        print(f"{p['project']}  ({p['root']})")
        print(f"  stages: {', '.join(p['stages']) or '—'}")
        print(f"  records: {p['records']}  metrics: {p['metrics']}  executions: {p['executions']}")
    emit(payload, args.json, pretty)
    return 0


def cmd_collect(args) -> int:
    project = _project(args)
    db = _db(project)
    plugin = load_plugin(project.plugin)
    result = registry.collect(project.root, project.result_dir, db)
    emit({"project": project.name, **result}, args.json,
         lambda r: print(f"collected {r['records']} records from {r['project']}"))
    return 0


def cmd_storage(args) -> int:
    """Where the data lives, and whether those places are really there."""
    from . import storage

    project = _project(args)
    data = storage.report(project)
    if args.json:
        emit(data, True)
        return 1 if data["problems"] else 0

    print(f"{data['project']}  require_mount: {'yes' if data['require_mount'] else 'no'}")
    for entry in data["entries"]:
        free = ""
        if entry.get("free_bytes") is not None:
            free = f"  {entry['free_bytes'] / 1e9:.1f} GB free"
        print(f"  {entry['name']:<11} {entry['path']}")
        print(f"              exists={entry['exists']}  mount={entry['mount']}"
              f"  writable={entry['writable']}{free}")
    for problem in data["problems"]:
        print(f"  NG: {problem}", file=sys.stderr)
    return 1 if data["problems"] else 0


def cmd_ingest(args) -> int:
    """Turn existing native output into records without running anything.

    This is the adoption path: a project already has results on disk and wants
    them under the harness. It is also what the tests use.
    """
    project = _project(args)
    from . import storage as storage_mod
    try:
        storage_mod.ensure(project)
    except storage_mod.StorageError as exc:
        print(f"storage: {exc}", file=sys.stderr)
        return 1
    plugin = load_plugin(args.plugin or project.plugin)
    stage = args.stage
    ctx = ExecContext(
        project_root=project.root,
        project=project.name,
        exec_id=args.exec_id or "import",
        stage=stage,
        params={**project.stage(stage).params, **dict(args.set or {})},
        targets=[],
        env={"host": "import", "argv": "mi ingest"},
        argv=["mi", "ingest"],
        native_paths=[],
    )
    records = plugin.split(ctx)
    db = _db(project)
    written, rejected = 0, []
    for record in records:
        try:
            warnings = plugin.validate(record)
        except RecordError as exc:
            rejected.append(str(exc))
            continue
        for w in warnings:
            print(f"  warn  {w}", file=sys.stderr)
        target = (project.root / project.result_dir / record.stage /
                  record.exec_id / str(record.record).replace("/", "__"))
        path = write_record(target, record)
        registry.upsert(db, record, path)
        written += 1
    db.commit()
    payload = {"project": project.name, "imported": written, "rejected": rejected}
    emit(payload, args.json,
         lambda p: print(f"imported {p['imported']} records"
                         + (f", {len(p['rejected'])} rejected" if p["rejected"] else "")))
    return 3 if rejected else 0


def cmd_verify(args) -> int:
    project = _project(args)
    plugin = load_plugin(args.plugin or project.plugin)
    found = discover(project.root, project.result_dir)
    errors, warnings = [], []
    from . import artifacts as artifacts_mod
    for path, record in found:
        try:
            warnings.extend(plugin.validate(record))
        except RecordError as exc:
            errors.append({"path": str(path), "error": str(exc)})
        for art in record.artifacts:
            problem = artifacts_mod.verify(project.root, art)
            if problem:
                warnings.append(f"{record.record}: {problem}")
    by_metric: dict[str, list[dict]] = {}
    db = None
    try:
        db = _db(project)
        for name in {m.name for _p, rec in found for m in rec.metrics}:
            by_metric[name] = registry.series(db, name, project.name)
    finally:
        if db is not None:
            db.close()
    warnings.extend(plugin.cross_check(by_metric))
    payload = {"project": project.name, "checked": len(found), "errors": errors, "warnings": warnings}
    def pretty(p):
        print(f"checked {p['checked']} records")
        for e in p["errors"]:
            print(f"  ERROR {e['path']}: {e['error']}")
        for w in p["warnings"]:
            print(f"  warn  {w}")
    emit(payload, args.json, pretty)
    return 3 if errors else 0


def cmd_records(args) -> int:
    project = _project(args)
    db = _db(project)
    if args.metric:
        rows = registry.series(db, args.metric, project.name, args.method)
        emit(rows, args.json, lambda rs: _print_table(rs))
        return 0
    if args.method:
        q = ("SELECT r.id, r.stage, r.status FROM records r "
             "JOIN metrics m ON m.record_id = r.id "
             "WHERE r.project=? AND m.method=? GROUP BY r.id ORDER BY r.id")
        rows = [dict(r) for r in db.execute(q, (project.name, args.method))]
        emit(rows, args.json, lambda rs: _print_table(rs, ["id", "stage", "status"]))
        return 0
    q = "SELECT id, stage, status FROM records WHERE project=?"
    rows = [dict(r) for r in db.execute(q, (project.name,))]
    emit(rows, args.json, lambda rs: _print_table(rs, ["id", "stage", "status"]))
    return 0


def cmd_methods(args) -> int:
    project = _project(args)
    db = _db(project)
    q = ("SELECT m.method, COUNT(*) c FROM metrics m JOIN records r ON r.id=m.record_id "
         "WHERE r.project=? AND m.method != '' GROUP BY m.method ORDER BY c DESC")
    rows = [{"method": r["method"], "metrics": r["c"]} for r in db.execute(q, (project.name,))]
    emit(rows, args.json,
         lambda rs: [print(f"{r['method']:<14} {r['metrics']} metrics") for r in rs] or print("(none)"))
    return 0


def cmd_record(args) -> int:
    project = _project(args)
    db = _db(project)
    detail = registry.record_detail(db, args.id)
    if detail is None:
        print(f"no such record: {args.id}", file=sys.stderr)
        return 1
    emit(detail, args.json, lambda d: print(json.dumps(d, ensure_ascii=False, indent=2)))
    return 0


def _print_table(rows: list[dict], cols: list[str] | None = None) -> None:
    if not rows:
        print("(none)")
        return
    if cols is None:
        base = ["record", "params", "value", "unit", "sd"]
        cols = [c for c in base if c in rows[0]] or list(rows[0])
    for row in rows:
        cells = []
        for c in cols:
            v = row.get(c)
            if isinstance(v, dict):
                v = report.composition(v) if "at_frac" in v else json.dumps(v, ensure_ascii=False)
            elif isinstance(v, float):
                v = report.fmt(v)
            cells.append(str(v))
        print("  ".join(cells))


def cmd_plan(args) -> int:
    project = _project(args)
    stages = manifest_mod.order(project, args.stage)
    plan = []
    for name in stages:
        stage = project.stage(name)
        fp = runner.fingerprint(project, stage, args.set or {}, [])
        verdict = policy.check(project, stage, fp, args.items)
        plan.append({
            "stage": name,
            "target": stage.target,
            "argv": runner.build_argv(project, stage, project.targets[stage.target], args.set or {}),
            "estimated_min": round(policy.estimate_min(stage, args.items), 1),
            **verdict.as_dict(),
        })
    total = sum(p["estimated_min"] for p in plan)
    def pretty(p):
        for step in p:
            mark = "ok " if step["allowed"] else "NO "
            print(f"{mark}{step['stage']:<12} {step['estimated_min']:>6.1f} min  {step['reason']}")
            print(f"     $ {' '.join(step['argv'])}")
        print(f"total ≈ {total:.0f} min")
    emit(plan, args.json, pretty)
    return 0


def cmd_run(args) -> int:
    project = _project(args)
    from . import storage as storage_mod
    try:
        storage_mod.ensure(project)
    except storage_mod.StorageError as exc:
        print(f"storage: {exc}", file=sys.stderr)
        return 1
    stages = manifest_mod.order(project, args.stage)
    for name in stages:
        stage = project.stage(name)
        params = dict(args.set or {})
        fp = runner.fingerprint(project, stage, params, [])
        verdict = policy.check(project, stage, fp, args.items)
        if not verdict.allowed:
            emit({"stage": name, **verdict.as_dict()}, args.json,
                 lambda v: print(f"refused: {v['stage']} — {v['reason']}"))
            return 2
        result = runner.run(project, stage, params, dry_run=args.dry_run, skip_existing=not args.force)
        status = "skipped" if result.skipped else ("ok" if result.ok else "failed")
        summary = {"stage": name, "exec": result.exec_id, "status": status, "log": str(result.log_path)}
        if args.json:
            # one compact object per line: callers stream and parse per stage
            print(json.dumps(summary, ensure_ascii=False))
        else:
            print(f"{status}: {name} ({result.exec_id})")
        if not result.ok and not args.dry_run:
            print(runner.tail(result.log_path), file=sys.stderr)
            return 1
        if not result.skipped and not args.dry_run:
            ctx = ExecContext(
                project_root=project.root,
                project=project.name,
                exec_id=result.exec_id,
                stage=name,
                params={**stage.params, **params},
                targets=[p.stem for p in (project.root / "data" / "surfaces").glob("*.extxyz")],
                env={"host": result.target, "argv": " ".join(result.argv)},
                argv=result.argv,
                native_paths=[],
            )
            plugin = load_plugin(stage.plugin or project.plugin)
            records = plugin.split(ctx)
            if records and not args.no_collect:
                db = _db(project)
                written = 0
                for record in records:
                    warnings = plugin.validate(record)
                    for w in warnings:
                        print(f"  warn  {w}", file=sys.stderr)
                    path = write_record(project.root / project.result_dir / record.stage / record.exec_id
                                        / str(record.record).replace("/", "__"), record)
                    registry.upsert(db, record, path)
                    written += 1
                db.commit()
                print(f"collected {written} records", file=sys.stderr)
    return 0


def _from_objective(value: float, metric: str, plugin) -> float:
    """Undo ``optimize.objective`` for display/persistence.

    The GP is fitted on the minimisation objective, so a "max" metric comes back
    negated. Reporting that raw number would tell the user the best candidate has
    a *negative* ECSA (or retention), which is exactly the confusion the
    max-direction fix was meant to remove.
    """
    return -value if plugin.better.get(metric, "abs") == "max" else value


def cmd_approve(args) -> int:
    project = _project(args)
    stages = manifest_mod.order(project, [args.stage])
    for name in stages:
        stage = project.stage(name)
        fp = runner.fingerprint(project, stage, args.set or {}, [])
        path = policy.grant(project, fp)
        print(f"approved {name} ({fp}) → {path}")
    return 0


def _propose_multi(args, project, plugin, db) -> int:
    """Pareto proposals: several objectives at once, no single winner picked."""
    metrics = [m.strip() for m in args.objectives.split(",") if m.strip()]
    if len(metrics) < 2:
        print("--objectives needs at least two metrics", file=sys.stderr)
        return 2

    # Join one series per objective on the record id: a row only counts when it
    # measured every objective, since a Pareto point needs all of them.
    merged: dict[str, dict] = {}
    for m in metrics:
        for row in registry.series(db, m, project.name, args.method):
            if row.get("value") is None:
                continue
            entry = merged.setdefault(row["record"], {
                "params": row["params"], "values": {}, "sd": None,
                "record": row["record"],
            })
            entry["values"][m] = row["value"]
    rows = [r for r in merged.values() if len(r["values"]) == len(metrics)]
    try:
        found = optimize.propose_multi(plugin, rows, metrics, n=args.n, seed=args.seed,
                                       samples=args.samples)
    except ValueError as exc:
        print(f"cannot propose: {exc}", file=sys.stderr)
        return 1

    out = []
    for cand in found:
        params = {k: v for k, v in cand.params.items() if not k.startswith("_")}
        description = plugin.describe(params) if hasattr(plugin, "describe") else str(params)
        predicted = {m: round(_from_objective(v, m, plugin), 4)
                     for m, v in cand.predicted.items()}
        prop = proposal_mod.Proposal(
            project=project.name,
            id=proposal_mod.make_id(params, "+".join(metrics)),
            title=f"{' + '.join(metrics)}: {description}",
            rationale=(
                f"観測 {len(rows)} 点で目的ごとに GP を学習し、予測点のパレート寄与で順位付け。"
                f"予測: {', '.join(f'{m}={v:.3f}' for m, v in predicted.items())}。"
                "η10 のような見かけの指標ではなく、分離した目的を同時に見る。"
                "探索は測定済みの範囲内に限定（外挿しない）。"
            ),
            params=params,
            predicted={**predicted, "pareto": cand.pareto},
            metric="+".join(metrics),
            kind="bo-pareto",
            proposed_by="mi propose --objectives",
            model="GP-RBF (stdlib), Pareto",
        )
        if not args.dry_run:
            out.append(str(proposal_mod.write(project.root, prop)))
        else:
            out.append(None)

    payload = {
        "project": project.name,
        "metrics": metrics,
        "observations": len(rows),
        "proposals": [
            {"title": f"{' + '.join(metrics)}: " + (
                plugin.describe({k: v for k, v in c.params.items() if not k.startswith("_")})
                if hasattr(plugin, "describe") else str(c.params)),
             "predicted": {**{m: round(_from_objective(v, m, plugin), 4)
                              for m, v in c.predicted.items()},
                           "pareto": c.pareto}}
            for c in found
        ],
        "written": [p for p in out if p],
    }

    def pretty(d):
        print(f"{' + '.join(d['metrics'])}, {d['observations']} observations (パレート)")
        for prop in d["proposals"]:
            flag = "★" if prop["predicted"].get("pareto") else " "
            preds = ", ".join(f"{k}={v:.3f}" for k, v in prop["predicted"].items()
                              if k != "pareto")
            print(f" {flag} {preds}  {prop['title']}")
        if d["written"]:
            print(f"wrote {len(d['written'])} proposals")
    emit(payload, args.json, pretty)
    return 0


def cmd_propose(args) -> int:
    project = _project(args)
    plugin = load_plugin(project.plugin)
    db = _db(project)
    if getattr(args, "objectives", ""):
        return _propose_multi(args, project, plugin, db)
    available = [
        r["name"] for r in db.execute(
            "SELECT DISTINCT name FROM metrics m JOIN records r ON r.id=m.record_id WHERE r.project=?",
            (project.name,),
        )
    ]
    metric = report.pick_metric(available, args.metric)
    if not metric:
        print("no metrics collected; run `mi collect` first", file=sys.stderr)
        return 1
    rows = [
        r for r in registry.series(db, metric, project.name, args.method)
        if r.get("value") is not None
    ]
    try:
        found = optimize.propose(plugin, rows, metric, n=args.n, seed=args.seed,
                                 samples=args.samples)
    except ValueError as exc:
        print(f"cannot propose: {exc}", file=sys.stderr)
        return 1

    label = plugin.better_label(metric)
    # The GP is fitted on the *objective*: |x| when the best value is zero (so a
    # prediction is a distance from the optimum, not a signed value), and -x for
    # "max" (so the prediction must be flipped back before it is reported).
    mode = plugin.better.get(metric, "abs")
    target = f"|{metric}|" if mode == "abs" else metric
    out = []
    for cand in found:
        params = {k: v for k, v in cand.params.items() if not k.startswith("_")}
        description = plugin.describe(params) if hasattr(plugin, "describe") else str(params)
        predicted_value = _from_objective(cand.predicted, metric, plugin)
        prop = proposal_mod.Proposal(
            project=project.name,
            id=proposal_mod.make_id(params, metric),
            title=f"{metric}: {description}",
            rationale=(
                f"観測 {len(rows)} 点で GP (RBF, noise=1.5·sd) を学習。"
                f"期待改善量 EI={cand.ei:.4f}、予測 {target} = {predicted_value:.3f} ± {cand.sd:.3f}。"
                "探索は測定済みの範囲内に限定（外挿しない）。"
            ),
            params=params,
            predicted={metric: predicted_value, "sd": cand.sd, "ei": cand.ei},
            metric=metric,
            kind="bo",
            proposed_by="mi propose",
            model="GP-RBF (stdlib)",
        )
        if not args.dry_run:
            path = proposal_mod.write(project.root, prop)
            out.append(str(path))
        else:
            out.append(None)
    payload = {
        "project": project.name,
        "metric": metric,
        "direction": label,
        "observations": len(rows),
        "proposals": [
            {"title": prop["title"], "predicted": prop["predicted"]}
            for prop in (
                {
                    "title": f"{metric}: "
                    + (plugin.describe({k: v for k, v in c.params.items() if not k.startswith("_")}))
                    if hasattr(plugin, "describe")
                    else f"{metric}: {c.params}",
                    "predicted": {metric: _from_objective(c.predicted, metric, plugin),
                                  "sd": c.sd, "ei": c.ei},
                }
                for c in found
            )
        ],
        "written": [p for p in out if p],
    }
    def pretty(d):
        print(f"{d['metric']} ({d['direction']}), {d['observations']} observations")
        for prop in d["proposals"]:
            pred = prop["predicted"]
            target = f"|{d['metric']}|" if d["direction"] == "絶対値が最小" else d["metric"]
            print(f"  EI={pred['ei']:.4f}  pred {target}={pred[d['metric']]:.3f} ± {pred['sd']:.3f}  {prop['title']}")
        if d["written"]:
            print(f"wrote {len(d['written'])} proposals")
    emit(payload, args.json, pretty)
    return 0


def cmd_proposals(args) -> int:
    project = _project(args)
    if args.run:
        return _run_proposal(project, args)
    items = proposal_mod.discover(project.root)
    if args.status:
        items = [(path, p) for path, p in items if p.status == args.status]
    payload = [
        {
            "id": p.id,
            "title": p.title,
            "status": p.status,
            "metric": p.metric,
            "predicted": p.predicted,
            "params": p.params,
            "proposed_by": p.proposed_by,
            "rationale": p.rationale,
        }
        for _path, p in items
    ]
    def pretty(rows):
        if not rows:
            print("(no proposals)")
            return
        for r in rows:
            print(f"{r['status']:<9} {r['id']}  {r['title']}")
    emit(payload, args.json, pretty)
    return 0


def _run_proposal(project, args) -> int:
    proposal = proposal_mod.load(project.root, args.run)
    if proposal is None:
        print(f"no such proposal: {args.run}", file=sys.stderr)
        return 1
    spec = load_plugin(project.plugin).run_spec(proposal.params)
    if spec is None:
        print("このプロジェクトは提案から実行する方法を定義していません", file=sys.stderr)
        return 1
    stage = project.stage(spec.get("stage"))
    params = spec.get("params") or {}
    fp = runner.fingerprint(project, stage, params, [])
    verdict = policy.check(project, stage, fp, 1)
    if not verdict.allowed:
        emit({"stage": stage.name, **verdict.as_dict()}, args.json,
             lambda v: print(f"refused: {v['stage']} — {v['reason']}"))
        return 2
    actor = _actor(args)
    result = runner.run(project, stage, params, actor=actor)
    proposal_mod.set_status(project.root, proposal.id, "running", actor=actor)
    print(result.exec_id)
    return 0 if result.ok or result.skipped else 1


def cmd_promote(args) -> int:
    """Approve or reject a proposal."""
    project = _project(args)
    if args.status not in proposal_mod.STATUSES:
        print(f"invalid status; expected one of {proposal_mod.STATUSES}", file=sys.stderr)
        return 1
    try:
        prop = proposal_mod.set_status(project.root, args.id, args.status, actor=_actor(args))
    except proposal_mod.ProposalError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    emit({"id": prop.id, "status": prop.status}, args.json,
         lambda p: print(f"{p['id']} → {p['status']}"))
    return 0


def cmd_note(args) -> int:
    """Create, list, or show lab notes (records-backed prose)."""
    project = _project(args)
    plugin = load_plugin(project.plugin)

    if args.action == "list" or (args.action is None and not args.id and not args.new):
        items = notes_mod.discover(project.root)
        emit([n.as_dict() | {"body": None} for n in items], args.json,
             lambda rows: [print(f"{r['id']:<32} {r['created'] or '—':<12} {r['author']:<6} {r['title']}")
                           for r in rows] or print("(no notes)"))
        return 0

    if args.new:
        note = notes_mod.create(project.root, args.new, body=args.body or "",
                                author=args.author or _actor(args))
        emit(note.as_dict(), args.json, lambda n: print(f"created notes/{n['id']}.md"))
        return 0

    note = notes_mod.load(project.root, args.id)
    if note is None:
        print(f"no such note: {args.id}", file=sys.stderr)
        return 1
    db = _db(project)
    try:
        resolved = notes_mod.resolve(note.body, db, project.name, plugin)
    finally:
        db.close()
    payload = {**note.as_dict(), "rendered": resolved}
    def pretty(p):
        print(p["rendered"]["body"])
        if p["rendered"]["unresolved"]:
            print(f"\n未解決の参照 {len(p['rendered']['unresolved'])} 件: "
                  + ", ".join(p["rendered"]["unresolved"]), file=sys.stderr)
    emit(payload, args.json, pretty)
    return 3 if resolved["unresolved"] else 0


def cmd_brief(args) -> int:
    """Print the deterministic planning brief."""
    project = _project(args)
    db = _db(project)
    try:
        data = brief_mod.build(project, db)
    finally:
        db.close()
    if args.json:
        emit(data, True)
    else:
        print(brief_mod.render(data))
    return 0


def cmd_report(args) -> int:
    project = _project(args)
    plugin = load_plugin(project.plugin)
    db = _db(project)
    available = [
        r["name"] for r in db.execute(
            "SELECT DISTINCT name FROM metrics m JOIN records r ON r.id=m.record_id WHERE r.project=?",
            (project.name,),
        )
    ]
    metric = report.pick_metric(available, args.metric)
    if not metric:
        print("no metrics collected; run `mi collect` first", file=sys.stderr)
        return 1
    rows = registry.series(db, metric, project.name, args.method)
    text = report.make_note(
        project, plugin, args.title or project.name, metric, rows,
        stage=args.stage or "",
        source=f"{project.root}/{project.result_dir}" + (f" (method={args.method})" if args.method else ""),
    )
    # Only write the Markdown note when asked for: `--html` alone must not drop
    # a file into whatever directory the user happened to be in.
    written: list[str] = []
    if args.out or not (args.deck or args.html):
        out = Path(args.out or f"{project.name}-{metric}.md")
        report.write_note(out, text)
        written.append(str(out))
    if args.deck:
        deck = report.make_deck(project, plugin, args.title or project.name, metric, rows)
        dpath = Path(args.deck).with_suffix(".md")
        dpath.parent.mkdir(parents=True, exist_ok=True)
        dpath.write_text(deck)
        written.append(str(dpath))

    if args.html:
        from . import literature as lit_mod
        cache = lit_mod.load_cache(project.root)
        citations: list[str] = []
        if args.note:
            note = notes_mod.load(project.root, args.note)
            if note is None:
                print(f"no such note: {args.note}", file=sys.stderr)
                return 1
            resolution = notes_mod.resolve(note.body, db, project.name, plugin, cites=cache)
            citations = resolution.get("citations", {}).get("bibliography", [])
        html = report.make_html_deck(
            project, plugin, args.title or project.name, metric, rows,
            citations=citations,
        )
        hpath = Path(args.html).with_suffix(".html")
        hpath.parent.mkdir(parents=True, exist_ok=True)
        hpath.write_text(html)
        written.append(str(hpath))
    payload = {"project": project.name, "metric": metric, "records": len(rows), "written": written}
    emit(payload, args.json, lambda p: [print(f"wrote {w}") for w in p["written"]])
    return 0


# ---------------------------------------------------------------- parser

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="mi", description="Raraiya: a harness for computational research")
    p.add_argument("--version", action="version", version=f"Raraiya {__version__} (mi)")
    p.add_argument("-C", "--project", help="project root (default: search upward for mi.toml)")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.add_argument("--member", metavar="NAME", nargs="?", help=argparse.SUPPRESS)
    p.add_argument("--actor", default="", metavar="NAME",
                   help="who is doing this (default: $MI_ACTOR, then the OS user)")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("storage", help="where the data lives, and whether it is mounted")
    s.set_defaults(func=cmd_storage)

    s = sub.add_parser("status", help="project summary")
    s.set_defaults(func=cmd_status)

    s = sub.add_parser("collect", help="rebuild the index from result.json files")
    s.set_defaults(func=cmd_collect)

    s = sub.add_parser("ingest", help="import existing native output as records")
    s.add_argument("stage")
    s.add_argument("--plugin")
    s.add_argument("--exec-id")
    s.add_argument("--set", action="append", metavar="k=v", default=[])
    s.set_defaults(func=cmd_ingest)

    s = sub.add_parser("verify", help="check records against the plugin's rules")
    s.add_argument("--plugin")
    s.set_defaults(func=cmd_verify)

    s = sub.add_parser("records", help="list records or one metric's series")
    s.add_argument("--metric")
    s.add_argument("--method", help="restrict to one model/method, e.g. model-a")
    s.set_defaults(func=cmd_records)

    s = sub.add_parser("record", help="show one record")
    s.add_argument("id")
    s.set_defaults(func=cmd_record)

    s = sub.add_parser("plan", help="dry-run: what would run, and may it?")
    s.add_argument("stage", nargs="+")
    s.add_argument("--set", action="append", metavar="k=v", default=[])
    s.add_argument("--items", type=int, default=1)
    s.set_defaults(func=cmd_plan)

    s = sub.add_parser("run", help="execute stages")
    s.add_argument("stage", nargs="+")
    s.add_argument("--set", action="append", metavar="k=v", default=[])
    s.add_argument("--items", type=int, default=1)
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--force", action="store_true")
    s.add_argument("--no-collect", action="store_true")
    s.set_defaults(func=cmd_run)

    s = sub.add_parser("approve", help="grant approval for a heavy stage")
    s.add_argument("stage")
    s.add_argument("--set", action="append", metavar="k=v", default=[])
    s.set_defaults(func=cmd_approve)

    s = sub.add_parser("propose", help="propose the next experiments (Bayesian optimisation)")
    s.add_argument("--metric")
    s.add_argument("--objectives", default="",
                   help="comma-separated metrics to optimise together (Pareto)")
    s.add_argument("--method", help="restrict the training data to one model, e.g. model-a")
    s.add_argument("--n", type=int, default=5)
    s.add_argument("--seed", type=int, default=0)
    s.add_argument("--samples", type=int, default=4000,
                   help="candidates to score (higher = slower, wider search)")
    s.add_argument("--dry-run", action="store_true")
    s.set_defaults(func=cmd_propose)

    s = sub.add_parser("proposals", help="list proposals")
    s.add_argument("--status")
    s.add_argument("--run", metavar="ID", help="run the stage a proposal maps to")
    s.set_defaults(func=cmd_proposals)

    s = sub.add_parser("promote", help="set a proposal's status")
    s.add_argument("id")
    s.add_argument("status")
    s.set_defaults(func=cmd_promote)

    s = sub.add_parser("workspace", help="list or edit a workspace's projects")
    # `mi workspace [list|init] [ROOT]` and `mi workspace add|remove NAME [ROOT]`.
    # The root is optional, so argparse cannot tell a bare ROOT from a bare NAME;
    # keeping them separate (positional root for list/init, --path for add/remove)
    # is less surprising than making the caller quote a dot to disambiguate.
    s.add_argument("action", nargs="?", default="list")
    s.add_argument("rest", nargs="*", help="[ROOT] for list/init, [NAME] for add/remove")
    s.add_argument("--path", help="workspace root (default: search upward / here)")
    s.add_argument("--name", help="workspace name (init)")
    s.add_argument("--members", nargs="+", default=[], help="members (init)")
    s.add_argument("--force", action="store_true", help="overwrite an existing workspace file")
    s.set_defaults(func=cmd_workspace)

    s = sub.add_parser("new", help="scaffold a new project")
    s.add_argument("name")
    s.add_argument("path", nargs="?")
    s.add_argument("--plugin")
    s.add_argument("--force", action="store_true")
    s.set_defaults(func=cmd_new)

    s = sub.add_parser("plugins", help="list plugins the harness can load")
    s.add_argument("--path", action="append", help="extra directory of plugins")
    s.set_defaults(func=cmd_plugins)

    s = sub.add_parser("jobs", help="list / submit / cancel / watch server jobs")
    s.add_argument("--server", default="", help="base URL (default: $MI_SERVER or localhost:8099)")
    s.add_argument("--submit", metavar="STAGE")
    s.add_argument("--set", action="append", metavar="k=v", default=[])
    s.add_argument("--cancel", metavar="JOB_ID")
    s.add_argument("--watch", metavar="JOB_ID", nargs="?", const="")
    s.set_defaults(func=cmd_jobs)

    s = sub.add_parser("files", help="list / read / write files through the server")
    s.add_argument("action", choices=["ls", "cat", "write"])
    s.add_argument("path", nargs="?")
    s.add_argument("--server", default="")
    s.add_argument("--text", default="")
    s.add_argument("--stdin", action="store_true", help="write: read content from stdin")
    s.add_argument("--expect-sha", action="store_true", help="write: refuse if the file changed")
    s.set_defaults(func=cmd_files)

    s = sub.add_parser("chat", help="talk to the embedded agent")
    s.add_argument("message", nargs="*")
    s.add_argument("--server", default="")
    s.add_argument("--status", action="store_true", help="is an agent attached?")
    s.add_argument("--abort", action="store_true", help="stop the current run")
    s.add_argument("--no-wait", action="store_true", help="return once the run starts")
    s.set_defaults(func=cmd_chat)

    s = sub.add_parser("agent", help="configure the model the embedded agent uses")
    s.add_argument("action", nargs="?", default="show",
                   choices=["show", "set", "cloud", "local", "key", "clear", "apply",
                            "providers", "models", "keys", "use-key"])
    # The model is a flag, not a positional: argparse cannot mix an optional
    # positional (nargs="*") with options after it, and `mi agent cloud
    # --provider openai <model>` is the natural order to type.
    s.add_argument("--model", default="", metavar="ID", help="model id")
    s.add_argument("--name", default="", metavar="ID",
                   help="provider name for `key` / `use-key`")
    s.add_argument("--provider", default="", help="cloud provider, e.g. openai (cloud)")
    s.add_argument("--base-url", default="", help="OpenAI-compatible endpoint (local)")
    s.add_argument("--api", default="openai-completions",
                   help="API dialect for a local endpoint (default: openai-completions)")
    s.add_argument("--key", default="", help="API key; omit to read stdin")
    s.add_argument("--extra", action="append", default=[], metavar="MODEL",
                   help="additional model ids to expose from the same provider")
    s.set_defaults(func=cmd_agent)

    s = sub.add_parser("settings", help="show the orchestration settings")
    s.add_argument("action", nargs="?", default="show", choices=["show"])
    s.add_argument("--server", default="")
    s.set_defaults(func=cmd_settings)

    s = sub.add_parser("nodes", help="show / add / remove compute nodes")
    s.add_argument("--add", metavar="NAME")
    s.add_argument("--remove", metavar="NAME")
    s.add_argument("--kind", default="ssh", choices=["local", "ssh"])
    s.add_argument("--host")
    s.add_argument("--workdir")
    s.add_argument("--gpus", help="comma or space separated, e.g. 0,1")
    s.add_argument("--default", metavar="NAME")
    s.set_defaults(func=cmd_nodes)

    s = sub.add_parser("curate", help="normalise a raw CSV into records")
    s.add_argument("source")
    s.add_argument("--stage", default="curated")
    s.add_argument("--unit", action="append", metavar="name=unit", default=[])
    s.add_argument("--bounds", action="append", metavar="metric=lo,hi", default=[])
    s.add_argument("--dry-run", action="store_true")
    s.set_defaults(func=cmd_curate)

    s = sub.add_parser("cite", help="resolve {{cite:KEY}} against Zotero")
    s.add_argument("--check", metavar="TEXT", help="resolve the text and report")
    s.add_argument("--refresh", metavar="KEYS", help="look up keys and cache what exists")
    s.set_defaults(func=cmd_cite)

    s = sub.add_parser("serve", help="run the resident server (API + viewer)")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8099)
    s.add_argument("--workers", type=int, default=1,
                   help="concurrent stage executions (keep at 1 for one GPU)")
    s.add_argument("--allow-write", action="store_true",
                   help="permit POST /api/jobs and proposal promotion from the browser")
    s.add_argument("--token", default=None,
                   help="require this bearer token for writes (default: $MI_SERVER_TOKEN)")
    s.add_argument("--workspace", "-w", action="append", metavar="PATH",
                   help="root to open (repeatable); defaults to the project or workspace above cwd")
    s.add_argument("--agent", default="",
                   help="command for the chat agent, e.g. \"pi --mode rpc\" (default: $MI_AGENT_COMMAND)")
    s.add_argument("--no-restore", action="store_true",
                   help="ignore the workspace remembered from the last run")
    s.add_argument("--verbose", action="store_true")
    s.set_defaults(func=cmd_serve)

    s = sub.add_parser("methods", help="list the models/methods present in the records")
    s.set_defaults(func=cmd_methods)

    s = sub.add_parser("note", help="list, create, or render a lab note")
    s.add_argument("action", nargs="?", choices=["list", "show"], help="default: list, or show with an id")
    s.add_argument("id", nargs="?")
    s.add_argument("--new", metavar="TITLE")
    s.add_argument("--body", default="")
    s.add_argument("--author")
    s.set_defaults(func=cmd_note)

    s = sub.add_parser("brief", help="deterministic brief for planning experiments")
    s.set_defaults(func=cmd_brief)

    s = sub.add_parser("report", help="generate a note (and optionally a deck)")
    s.add_argument("--metric")
    s.add_argument("--method", help="restrict to one model/method, e.g. model-a")
    s.add_argument("--title")
    s.add_argument("--stage")
    s.add_argument("--out")
    s.add_argument("--deck")
    s.add_argument("--html", help="self-contained HTML slide deck")
    s.add_argument("--note", help="attach a note's citations to the HTML deck")
    s.set_defaults(func=cmd_report)

    return p


def _parse_set(pairs: list[str]) -> dict:
    out = {}
    for pair in pairs:
        if "=" not in pair:
            raise SystemExit(f"--set expects k=v, got {pair!r}")
        k, v = pair.split("=", 1)
        out[k] = v
    return out


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    # ``--json`` reads naturally at the end (``mi status --json``) but argparse
    # only defines it on the top-level parser. Hoist it so both orders work.
    if "--json" in argv:
        argv = ["--json"] + [a for a in argv if a != "--json"]
    parser = build_parser()
    args = parser.parse_args(argv)
    if hasattr(args, "set"):
        args.set = _parse_set(args.set)
    try:
        return args.func(args)
    except manifest_mod.ManifestError as exc:
        print(f"manifest: {exc}", file=sys.stderr)
        return 1
    except RecordError as exc:
        print(f"record: {exc}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
