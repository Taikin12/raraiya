"""Smoke tests for the Pi extension.

These compile the TypeScript and exercise the gate in plain Node, so they run
without a model or an API key. The point is to catch the failure modes that
actually matter: a tool with a broken schema, or a gate that lets compute
through.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
EXT = ROOT / "extensions" / "mi.ts"
NODE = shutil.which("node") or "/tmp/opencode/node-v22.19.0-linux-x64/bin/node"
TSC = Path(shutil.which("tsc") or str(ROOT / "node_modules" / ".bin" / "tsc"))

pytestmark = pytest.mark.skipif(
    not Path(NODE).exists() or not TSC.exists(),
    reason="node/tsc not available (npm install in the repo root enables this test)",
)


@pytest.fixture(scope="module")
def built():
    # The compiled module imports `typebox`, so it must live inside the repo to
    # resolve node_modules. Node ESM resolves bare specifiers from the importing
    # file's location, not the process cwd.
    out = ROOT / ".pytest-ext"
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir()
    import os
    env = {**os.environ, "PATH": f"{Path(NODE).parent}:{os.environ.get('PATH', '')}"}
    result = subprocess.run(
        [str(NODE), str(TSC), str(EXT), "--outDir", str(out), "--target", "ES2022",
         "--module", "ESNext", "--moduleResolution", "bundler", "--skipLibCheck", "--noEmit", "false"],
        capture_output=True, text=True, env=env,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    js = out / "mi.js"
    # Strip the host-provided import so plain node can load the module.
    text = js.read_text().replace(
        'import { isToolCallEventType } from "@earendil-works/pi-coding-agent";', ""
    ).replace('if (!isToolCallEventType("bash", event))', 'if (event.toolName !== "bash")')
    js.write_text(text)
    yield js
    shutil.rmtree(out, ignore_errors=True)


def run_node(built, script):
    runner = built.parent / "run.mjs"
    runner.write_text(script)
    result = subprocess.run([NODE, str(runner)], capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


def test_extension_registers_tools_and_gate(built):
    script = (
        f'import ext from "{built}";\n'
        "const tools = []; const handlers = {};\n"
        "const pi = { registerTool: (t) => tools.push(t), on: (n, f) => { handlers[n] = f; },\n"
        "  exec: async () => ({ stdout: '{}', stderr: '', code: 0 }) };\n"
        "const ctx = { cwd: process.cwd(), ui: { confirm: async () => false, notify: () => {}, setStatus: () => {} } };\n"
        "ext(pi);\n"
        "const blocked = await handlers.tool_call({ toolName: 'bash',\n"
        "  input: { command: 'ssh gpu-box micromamba run -n mlp python scripts/screen_batch.py' } }, ctx);\n"
        "const passthrough = await handlers.tool_call({ toolName: 'bash', input: { command: 'ls' } }, ctx);\n"
        "console.log(JSON.stringify({\n"
        "  tools: tools.map((t) => t.name),\n"
        "  wellFormed: tools.every((t) => t.description && t.parameters && typeof t.execute === 'function'),\n"
        "  blocked: blocked?.block === true,\n"
        "  passthrough: passthrough === undefined,\n"
        "}));\n"
    )
    data = json.loads(run_node(built, script))
    # Registration order. Assert as a set to avoid churn when tools are added
    # in a different place, but require every tool to be present.
    assert set(data["tools"]) == {
        "mi_status", "mi_records", "mi_record", "mi_plan", "mi_run",
        "mi_approve", "mi_propose", "mi_proposals", "mi_promote",
        "mi_workspace", "mi_new", "mi_report", "mi_curate", "mi_cite",
        "mi_note",
    }
    assert len(data["tools"]) == len(set(data["tools"]))
    assert data["wellFormed"] is True
    assert data["blocked"] is True, "the gate must block direct compute"
    assert data["passthrough"] is True, "ordinary shell commands must not be blocked"
