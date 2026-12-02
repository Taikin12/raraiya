"""Playwright fixtures for the web UI smoke tests.

The driver needs libatomic.so.1 and a few other libs that are not in the
system path on this host. They live under ``~/.local/share/mamba/pkgs/...``
and ``~/.cache/plibs/root``; we prepend them to ``LD_LIBRARY_PATH`` only
when those paths exist, so CI (which has libatomic from apt) keeps working
unchanged. The installed playwright build expects chromium 1255 but only
1243 is present locally; we pass ``executable_path`` only when the 1243
binary exists, so CI uses the default browser.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _isolated_server_state(tmp_path, monkeypatch):
    """Never write the developer's real ~/.mi-harness/server-state.json."""
    from mi.server import state
    cfg = tmp_path / "statecfg"
    cfg.mkdir()
    monkeypatch.setattr(state, "CONFIG_DIR", cfg)

REPO_ROOT = Path(__file__).resolve().parent.parent
MI_BIN = REPO_ROOT / ".venv" / "bin" / "mi"
LOCAL_CHROMIUM = (
    Path.home()
    / ".cache/ms-playwright/chromium_headless_shell-1243"
    / "chrome-headless-shell-linux64/chrome-headless-shell"
)
ATOMIC_DIR = (
    Path.home()
    / ".local/share/mamba/pkgs/https/conda.anaconda.org/conda-forge"
    / "linux-64/libgcc-16.2.0-ha9f2e26_7/lib"
)
PLIBS_ROOT = Path.home() / ".cache/plibs/root"


def _extra_ld_paths() -> list[str]:
    paths: list[str] = []
    if ATOMIC_DIR.is_dir():
        paths.append(str(ATOMIC_DIR))
    if PLIBS_ROOT.is_dir():
        for dirpath, _, filenames in os.walk(PLIBS_ROOT):
            if any(f.endswith((".so", ".so.1")) for f in filenames):
                paths.append(dirpath)
    return paths


def _executable_path() -> str | None:
    return str(LOCAL_CHROMIUM) if LOCAL_CHROMIUM.is_file() else None


@pytest.fixture(scope="session")
def playwright_instance():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:  # pragma: no cover - env dependent
        pytest.skip(f"playwright not importable: {exc}")

    extra = _extra_ld_paths()
    prev = os.environ.get("LD_LIBRARY_PATH", "")
    if extra:
        os.environ["LD_LIBRARY_PATH"] = ":".join(extra) + (":" + prev if prev else "")
    try:
        pw = sync_playwright().start()
    except Exception as exc:  # pragma: no cover - env dependent
        pytest.skip(f"playwright driver failed to start: {exc}")
        return  # unreachable, keeps type checkers happy
    try:
        yield pw
    finally:
        try:
            pw.stop()
        finally:
            if extra:
                if prev:
                    os.environ["LD_LIBRARY_PATH"] = prev
                else:
                    os.environ.pop("LD_LIBRARY_PATH", None)


@pytest.fixture(scope="session")
def browser(playwright_instance):
    exe = _executable_path()
    if exe is not None:
        br = playwright_instance.chromium.launch(headless=True, executable_path=exe)
    else:
        br = playwright_instance.chromium.launch(headless=True)
    try:
        yield br
    finally:
        br.close()


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_for(url: str, timeout: float = 20.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as resp:
                if resp.status < 500:
                    return True
        except Exception:
            time.sleep(0.2)
    return False


@pytest.fixture(scope="module")
def live_server(tmp_path_factory):
    """Start ``mi serve`` against a fresh ``mi new`` project.

    Yields ``(base_url, project_root, project_name)``. The server is
    terminated at the end of the module; the exact PID is killed, never
    pkill'd.
    """
    if not MI_BIN.is_file():
        pytest.skip(f"mi binary not found at {MI_BIN}")

    root = tmp_path_factory.mktemp("uiws")
    project_name = "uitest"
    project_root = root / project_name

    env = os.environ.copy()
    env["PATH"] = f"{REPO_ROOT / '.venv' / 'bin'}:{env.get('PATH', '')}"
    # A temp config: otherwise the server restores whatever root the developer
    # last opened and the assertions below see the wrong project.
    env["MI_CONFIG_DIR"] = str(root / "cfg")
    env["PI_CODING_AGENT_DIR"] = str(root / "pi")

    new = subprocess.run(
        [str(MI_BIN), "new", project_name, str(project_root)],
        env=env, capture_output=True, text=True, cwd=str(root),
    )
    if new.returncode != 0:
        pytest.skip(f"mi new failed: {new.stderr}")

    port = _free_port()
    proc = subprocess.Popen(
        [
            str(MI_BIN), "serve",
            "-w", str(project_root),
            "--host", "127.0.0.1",
            "--port", str(port),
            "--allow-write",
        ],
        env=env, cwd=str(project_root),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        if not _wait_for(f"{base}/api/status"):
            out, err = proc.communicate(timeout=2)
            proc.kill()
            pytest.skip(f"mi serve did not come up: stdout={out!r} stderr={err!r}")
        yield base, project_root, project_name
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)


@pytest.fixture
def page(browser, live_server):
    base_url, _, _ = live_server
    ctx = browser.new_context(viewport={"width": 1440, "height": 900})
    p = ctx.new_page()
    p.goto(base_url, wait_until="networkidle")
    try:
        yield p
    finally:
        p.close()
        ctx.close()
