"""Web UI smoke tests.

These tests drive the real ``mi/web/app.js`` in headless Chromium against
a live ``mi serve`` started from a freshly scaffolded project. They exist
to catch the class of regression that has bitten us before: a drawer that
stranded the sidebar 260px off-screen, a mobile layout that hid the
sidebar with ``display:none`` (making files and settings unreachable),
the tab count ballooning to eight on load. Each test asserts something a
human clicking around would notice.
"""

from __future__ import annotations

import json
import re
import time
import urllib.request
from pathlib import Path

import pytest


# ------------------------------------------------------------------ helpers


def _post_json(base: str, path: str, body: dict) -> dict:
    data = json.dumps(body).encode()
    req = urllib.request.Request(
        f"{base}{path}",
        data=data,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode())


def _get_json(base: str, path: str) -> dict:
    req = urllib.request.Request(f"{base}{path}", headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode())


def _wait_for(predicate, timeout: float = 20.0, interval: float = 0.25):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        try:
            last = predicate()
            if last:
                return last
        except Exception:
            pass
        time.sleep(interval)
    raise AssertionError(f"predicate not true within {timeout}s (last={last!r})")


# -------------------------------------------------------------------- tests


def test_starts_with_one_tab(page):
    """After load, exactly one tab exists and its text starts with ホーム."""
    tabs = page.locator("#tabs .tab").all()
    assert len(tabs) == 1, f"expected 1 tab, got {len(tabs)}"
    text = tabs[0].inner_text()
    assert text.startswith("ホーム"), f"tab text was {text!r}"


def test_home_nav_opens_every_pane(page):
    """The seven home-nav buttons exist with the right labels and open panes."""
    expected = ["アシスタント", "記録", "ノート", "提案", "ジョブ", "実行", "監視"]
    buttons = page.locator(".home-nav-btn").all()
    labels = [b.inner_text() for b in buttons]
    assert labels == expected, f"labels were {labels!r}"

    pane_ids = ["assistant", "records", "notes", "proposals", "jobs", "run", "monitoring"]
    for label, name in zip(expected, pane_ids):
        # Each click hides the home pane, so re-activate the ホーム tab first.
        page.locator("#tabs .tab").filter(has_text="ホーム").click()
        pane_home = page.locator("#pane-home")
        _wait_for(lambda: not pane_home.is_hidden(), timeout=5.0)
        page.locator(".home-nav-btn").filter(has_text=label).click()
        pane = page.locator(f"#pane-{name}")
        _wait_for(lambda: not pane.is_hidden(), timeout=5.0)
        assert not pane.is_hidden(), f"pane #{name} did not become visible"


def test_gear_opens_settings(page):
    """Clicking the gear opens a 設定 tab and the settings pane."""
    gear = page.locator("#ws-edit")
    assert gear.get_attribute("aria-label") == "設定"
    gear.click()
    tab = page.locator("#tabs .tab").filter(has_text="設定")
    _wait_for(lambda: tab.count() >= 1, timeout=5.0)
    assert tab.count() >= 1
    pane = page.locator("#pane-settings")
    _wait_for(lambda: not pane.is_hidden(), timeout=5.0)
    assert not pane.is_hidden()


def test_todo_sidebar_empty_and_six_entries(page):
    """A fresh project has six sidebar entries and an empty やること list."""
    labels = [
        b.evaluate("el => el.childNodes[0].textContent.trim()")
        for b in page.locator(".side-switch button").all()
    ]
    assert labels[:6] == ["やること", "セッション", "提案", "記録", "ノート", "ファイル"], (
        f"sidebar tabs were {labels!r}"
    )

    todo = page.locator("#side-todo")
    _wait_for(lambda: "やることはありません" in todo.inner_text(), timeout=10.0)
    text = todo.inner_text()
    assert "やることはありません" in text
    assert "提案・失敗したジョブ・取り込みの除外がここに出ます" in text


def test_todo_pane_has_activity_strip_and_plan_button(page):
    """The やること pane renders a 30-day activity strip and a plan button."""
    strip = page.locator("#side-todo #activity-heatmap")
    assert strip.count() == 1
    _wait_for(lambda: strip.locator(".activity-cell").count() == 30, timeout=10.0)

    button = page.locator("#side-todo #plan-draft-btn")
    assert button.count() == 1
    assert button.get_attribute("type") == "button"
    assert button.inner_text() == "計画の下書きを作る"


def test_job_row_shows_log(page, live_server):
    """A failed job's stderr line and exit code appear in the jobs pane."""
    base_url, project_root, project_name = live_server

    # Replace the scaffolded run.py with one that fails deterministically.
    scripts_dir = project_root / "scripts"
    scripts_dir.mkdir(exist_ok=True)
    (scripts_dir / "run.py").write_text(
        "import sys\n"
        "print('MARKER-OK')\n"
        "print('MARKER-ERR', file=sys.stderr)\n"
        "sys.exit(3)\n"
    )

    # Submit via the API (do not drive the UI form).
    resp = _post_json(base_url, "/api/jobs", {"stage": "run", "project": project_name, "params": {}})
    job_id = resp["id"]

    # Poll until terminal.
    def terminal_status():
        jobs = _get_json(base_url, "/api/jobs")
        match = next((j for j in jobs if j["id"] == job_id), None)
        if match and match["status"] in {"failed", "done", "cancelled"}:
            return match
        return None

    job = _wait_for(terminal_status, timeout=30.0)
    assert job["status"] == "failed", f"job ended as {job['status']!r}"
    assert job.get("exit_code") == 3, f"exit_code was {job.get('exit_code')!r}"

    # Open the jobs pane via the home nav.
    page.locator(".home-nav-btn").filter(has_text="ジョブ").click()
    jobs_pane = page.locator("#pane-jobs")
    _wait_for(lambda: not jobs_pane.is_hidden(), timeout=5.0)

    # Click the row for our job.
    row = page.locator(f"#jobs tr.job-row[data-job='{job_id}']")
    _wait_for(lambda: row.count() >= 1, timeout=10.0)
    row.click()

    # The detail view should render with the marker and exit code.
    detail = page.locator("#job-detail")
    _wait_for(lambda: "MARKER-OK" in detail.inner_text(), timeout=10.0)
    detail_text = detail.inner_text()
    assert "MARKER-OK" in detail_text
    assert "3" in detail_text  # exit code shown in the meta list


def test_mobile_drawer_and_no_overflow(page, live_server):
    """Mobile drawer behaviour and the off-screen-sidebar regression."""
    base_url, _, _ = live_server

    # --- mobile viewport -------------------------------------------------
    page.set_viewport_size({"width": 390, "height": 844})
    page.reload(wait_until="networkidle")
    page.wait_for_timeout(300)

    mobile_bar = page.locator("#mobile-bar")
    assert mobile_bar.is_visible(), "mobile-bar should be visible at 390px"

    sidebar = page.locator("#sidebar")
    box = sidebar.bounding_box()
    assert box is not None
    # Sidebar is off-screen: its right edge is at or left of the viewport.
    assert box["x"] + box["width"] <= 0, (
        f"sidebar should be off-screen while closed, got box={box}"
    )

    # Nothing in the sidebar is reachable while the drawer is closed -- not
    # even the switch itself, so this must be asserted by geometry, not by
    # clicking.
    rows_in_view = page.locator("#sidebar .row").evaluate_all(
        "(els) => els.map(e => e.getBoundingClientRect()).filter(r => r.right > 0 && r.left < window.innerWidth).length"
    )
    assert rows_in_view == 0, f"{rows_in_view} sidebar rows were reachable while drawer closed"

    # --- open the drawer -------------------------------------------------
    page.locator("#mb-menu").click()
    page.wait_for_timeout(300)

    def sidebar_reachable():
        b = sidebar.bounding_box()
        return b is not None and b["x"] >= 0

    _wait_for(sidebar_reachable, timeout=5.0)
    scrim = page.locator("#scrim")
    assert scrim.is_visible(), "scrim should be visible when drawer is open"

    # Now the switch is on screen; choose ファイル so the tree has rows.
    page.locator(".side-switch button[data-side='files']").click()
    page.wait_for_timeout(200)

    # Click a file row inside the drawer; the drawer should close afterwards.
    file_row = page.locator("#tree .row").first
    _wait_for(lambda: file_row.count() >= 1, timeout=5.0)
    file_row.click()
    page.wait_for_timeout(300)

    def drawer_closed():
        return not page.locator("body").evaluate("b => b.classList.contains('drawer-open')")

    _wait_for(drawer_closed, timeout=5.0)

    # --- no horizontal overflow on the home pane -------------------------
    def no_overflow():
        return page.evaluate(
            "() => document.documentElement.scrollWidth <= window.innerWidth"
        )

    # Return to the home tab so the home-nav buttons are visible again.
    page.locator("#tabs .tab").filter(has_text="ホーム").click()
    _wait_for(lambda: not page.locator("#pane-home").is_hidden(), timeout=5.0)
    assert no_overflow(), "home pane has horizontal overflow at 390px"

    # Open 記録 / 実行 via the home nav and check overflow.
    for label in ["記録", "実行"]:
        page.locator(".home-nav-btn").filter(has_text=label).click()
        page.wait_for_timeout(300)
        assert no_overflow(), f"{label} pane has horizontal overflow at 390px"
        # Return to home for the next iteration.
        page.locator("#tabs .tab").filter(has_text="ホーム").click()
        _wait_for(lambda: not page.locator("#pane-home").is_hidden(), timeout=5.0)

    # 設定 via the gear in the mobile bar.
    page.locator("#mb-settings").click()
    page.wait_for_timeout(300)
    assert no_overflow(), "settings pane has horizontal overflow at 390px"

    # --- resize back to desktop: sidebar must be at x=0, position static --
    page.set_viewport_size({"width": 1440, "height": 900})
    page.wait_for_timeout(300)

    def desktop_sidebar():
        b = sidebar.bounding_box()
        if b is None:
            return None
        pos = sidebar.evaluate("el => getComputedStyle(el).position")
        return b["x"], pos

    def ok():
        v = desktop_sidebar()
        return v is not None and v[0] == 0 and v[1] == "static"

    _wait_for(ok, timeout=5.0)
    x, pos = desktop_sidebar()
    assert x == 0, f"desktop sidebar x was {x} (the off-screen regression)"
    assert pos == "static", f"desktop sidebar position was {pos!r}"

    # The same assertion with transitions switched off. A transition declared
    # only inside a media query can survive the query no longer matching, and
    # then the sidebar animates toward -100% of the *desktop* width and freezes
    # there whenever the compositor is paused (background tab, minimised
    # window). Headless runs a transition to completion, so the check above
    # passes regardless; killing the transition is what exposes it.
    page.add_style_tag(content="*,*::before,*::after{transition:none!important;animation:none!important}")
    page.set_viewport_size({"width": 390, "height": 844})
    page.wait_for_timeout(200)
    page.set_viewport_size({"width": 1440, "height": 900})
    page.wait_for_timeout(200)
    x, pos = desktop_sidebar()
    assert x == 0, f"with transitions disabled the sidebar sits at x={x}"
    assert pos == "static", f"with transitions disabled position is {pos!r}"


def test_assistant_pane_and_sidebar_tabs(page, live_server):
    """The assistant pane has a model select and composer; the sidebar has six tabs."""
    # Sidebar tabs
    side_tabs = page.locator(".side-switch button").all()
    side_labels = [b.evaluate("el => el.childNodes[0].textContent.trim()") for b in side_tabs]
    # The first six are the navigator. Other panels may be added next to them
    # (a 3D structure view, for example), so assert the core prefix rather than
    # the exact set.
    assert side_labels[:6] == ["やること", "セッション", "提案", "記録", "ノート", "ファイル"], (
        f"sidebar tabs were {side_labels!r}"
    )

    # Open the assistant pane via the home nav
    page.locator(".home-nav-btn").filter(has_text="アシスタント").click()
    pane = page.locator("#pane-assistant")
    _wait_for(lambda: not pane.is_hidden(), timeout=5.0)

    # Model select and composer exist
    model_select = page.locator("#assistant-model")
    assert model_select.count() == 1
    composer = page.locator("#assistant-input")
    assert composer.count() == 1
    send_btn = page.locator("#assistant-send")
    assert send_btn.count() == 1

    # With no agent attached, the sessions list shows "エージェント未接続"
    page.locator(".side-switch button[data-side='sessions']").click()
    sessions = page.locator("#side-sessions")
    _wait_for(lambda: "エージェント未接続" in sessions.inner_text() or sessions.locator(".side-row").count() > 0, timeout=5.0)
    # In a fresh scaffold with no agent, we expect the disconnected message
    text = sessions.inner_text()
    assert "エージェント未接続" in text or "セッションがありません" in text, f"sessions text was {text!r}"


# ------------------------------------------------------- structural UI (no browser)


WEB_ROOT = Path(__file__).resolve().parent.parent / "mi" / "web"


def test_assistant_save_note_button_is_disabled_on_fresh_project():
    html = (WEB_ROOT / "index.html").read_text()
    tag = re.search(r'<button[^>]*id="assistant-save-note"[^>]*>', html)
    assert tag is not None, "assistant pane needs a #assistant-save-note button"
    markup = tag.group(0)
    assert 'type="button"' in markup
    assert "disabled" in markup
    assert "ノートに保存" in html


def test_proposals_pane_structure_present():
    html = (WEB_ROOT / "index.html").read_text()
    assert 'id="pane-proposals"' in html
    assert 'id="proposals"' in html
    assert 'id="propose-btn"' in html


def test_proposals_run_ui_is_wired():
    js = (WEB_ROOT / "app.js").read_text()
    assert "data-run-proposal" in js
    assert "/proposals/${encodeURIComponent(id)}/run" in js
    assert "承認すると実行できます" in js


def test_assistant_pane_offers_model_and_save_note(page, live_server):
    base_url, _, _ = live_server
    page.goto(base_url, wait_until="networkidle")
    page.locator(".home-nav-btn").filter(has_text="アシスタント").click()
    page.wait_for_timeout(500)
    assert page.locator("#pane-assistant").is_visible()
    assert page.locator("#assistant-model").count() == 1
    assert page.locator("#assistant-input").count() == 1
    save = page.locator("#assistant-save-note")
    assert save.count() == 1
    assert save.is_disabled(), "nothing has been answered yet"


def test_plan_draft_prefills_the_assistant_with_the_brief(page, live_server):
    """The button must not auto-send: it fills the composer and stops."""
    base_url, _, _ = live_server
    page.goto(base_url, wait_until="networkidle")
    page.locator(".side-switch button[data-side='todo']").click()
    page.wait_for_timeout(300)
    page.locator("#plan-draft-btn").click()
    page.wait_for_timeout(800)
    assert page.locator("#pane-assistant").is_visible()
    value = page.locator("#assistant-input").input_value()
    assert "次の現状をもとに" in value
    assert "--- brief ---" in value


def test_approved_runnable_proposal_offers_run(page, live_server):
    """Route the proposal API so the card can be exercised without a real plugin."""
    base_url, _, _ = live_server
    page.route(
        "**/api/proposals*",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=(
                '[{"id":"p1","title":"try x=1","status":"approved","runnable":true,'
                '"metric":"m","predicted":{},"params":{"x":1},"rationale":""},'
                '{"id":"p2","title":"try x=2","status":"proposed","runnable":true,'
                '"metric":"m","predicted":{},"params":{"x":2},"rationale":""}]'
            ),
        ),
    )
    page.route(
        "**/api/proposals/p1/run*",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body='{"job":{"id":"job-9999"},"proposal":{"id":"p1","status":"running"}}',
        ),
    )
    page.goto(base_url, wait_until="networkidle")
    page.locator(".home-nav-btn").filter(has_text="提案").click()
    page.wait_for_timeout(600)

    approved = page.locator("#proposals .card", has_text="try x=1")
    proposed = page.locator("#proposals .card", has_text="try x=2")
    assert approved.locator("[data-run-proposal='p1']").count() == 1
    assert proposed.locator("[data-run-proposal='p2']").count() == 0
    assert "承認すると実行できます" in proposed.inner_text()

    approved.locator("[data-run-proposal='p1']").click()
    page.wait_for_timeout(800)
    assert page.locator("#pane-jobs").is_visible()


def test_assistant_renders_markdown_tables(page, live_server):
    base_url, _, _ = live_server
    page.goto(base_url, wait_until="networkidle")
    html = page.evaluate("() => window.__mi.renderMarkdown('| a | b |\\n|---|---|\\n| 1 | 2 |')")
    assert "<table" in html
    assert "<th>a</th>" in html
    assert "<td>1</td>" in html


def test_streaming_deltas_are_rendered_as_markdown(page, live_server):
    """A long answer must not stay raw text while it streams."""
    base_url, _, _ = live_server
    page.goto(base_url, wait_until="networkidle")
    page.locator(".home-nav-btn").filter(has_text="アシスタント").click()
    page.wait_for_timeout(300)
    page.evaluate("() => window.__mi.appendDelta('**bold**')")
    page.wait_for_timeout(400)
    assert page.locator("#assistant-log .msg.assistant .body strong").count() == 1


def test_busy_state_recovers_when_the_server_is_not_streaming(page, live_server):
    """A lost chat.done must not leave the send button on 実行中… forever."""
    base_url, _, _ = live_server
    page.goto(base_url, wait_until="networkidle")
    page.locator(".home-nav-btn").filter(has_text="アシスタント").click()
    page.wait_for_timeout(300)
    page.evaluate("() => { window.__mi.state.assistant.streaming = true; window.__mi.setAssistantBusy(true); }")
    assert page.locator("#assistant-send").inner_text().startswith("実行中")
    # Two polls at 4s each; no agent is attached, so the server says not streaming.
    page.wait_for_timeout(9500)
    assert page.locator("#assistant-send").inner_text().strip() == "送信"
    assert page.locator("#assistant-abort").is_hidden()


def test_the_selected_project_is_remembered(page, live_server):
    base_url, _, project_name = live_server
    page.goto(base_url, wait_until="networkidle")
    page.wait_for_timeout(300)
    assert page.evaluate("() => localStorage.getItem('mi.project')") == project_name


def test_a_remembered_project_that_vanished_falls_back(page, live_server):
    """A stale name must not stop the app from booting."""
    base_url, _, project_name = live_server
    page.goto(base_url, wait_until="networkidle")
    page.evaluate("() => localStorage.setItem('mi.project', 'ghost-project')")
    page.reload(wait_until="networkidle")
    page.wait_for_timeout(500)
    assert page.title().startswith(project_name), page.title()
    assert page.evaluate("() => localStorage.getItem('mi.project')") == project_name


def test_records_table_has_a_time_column(page, live_server):
    base_url, _, _ = live_server
    page.goto(base_url, wait_until="networkidle")
    page.locator(".home-nav-btn").filter(has_text="記録").click()
    page.wait_for_timeout(500)
    headers = page.locator("#table thead th").all_inner_texts()
    assert "日時" in headers, headers


def test_note_preview_renders_markdown(page, live_server):
    """A note opens as a rendered article, and 編集 brings the source back."""
    base_url, _, _ = live_server
    resp = page.request.post(
        base_url + "/api/notes",
        data=json.dumps({"title": "MD test", "body": "# 見出し\n\n**強調**\n\n- 項目\n"}),
        headers={"Content-Type": "application/json"},
    )
    assert resp.ok, resp.text()
    page.goto(base_url, wait_until="networkidle")
    page.locator(".home-nav-btn").filter(has_text="ノート").click()
    page.wait_for_timeout(700)
    page.locator("#note-items .note-item").filter(has_text="MD test").first.click()
    page.wait_for_timeout(600)
    assert page.locator("#note-preview h1").filter(has_text="見出し").count() == 1
    assert page.locator("#note-preview strong").filter(has_text="強調").count() == 1
    assert page.locator("#note-preview li").count() >= 1
    assert page.locator("#note-body").is_hidden()
    page.locator("#note-mode-edit").click()
    page.wait_for_timeout(150)
    assert page.locator("#note-body").is_visible()
