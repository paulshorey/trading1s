"""The panel page in a browser: find where a condition held, step to it, read outcomes.

Serves a small fake panel in-process, starts the page's Vite server against it and drives
Chromium through `apps/research-web/tests/panel-find.mjs`. Skips when Node, the page's
dependencies or a Playwright browser are missing."""

import json
import os
import shutil
import signal
import socket
import subprocess
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest
from backtest_runner import api_server, bar_cli, panel, studies
from backtest_runner import rules as registry
from backtest_runner.panel_chart import PanelCharts
from test_panel_find import outcome_panel
from test_studies import stored as stored_study_panel

WEB = Path(__file__).resolve().parents[2] / "research-web"
SCRIPT = WEB / "tests" / "panel-find.mjs"
INVENTORY_SCRIPT = WEB / "tests" / "inventory-rules.mjs"
STUDY_SCRIPT = WEB / "tests" / "panel-study.mjs"


def _free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _wait(port, process, seconds=60):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"The page server exited with {process.returncode}")
        with socket.socket() as probe:
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                return
        time.sleep(0.2)
    raise TimeoutError("The page server did not start")


@pytest.mark.slow
def test_find_where_in_the_browser(tmp_path, monkeypatch):
    node, pnpm = shutil.which("node"), shutil.which("pnpm")
    if not node or not pnpm or not (WEB / "node_modules" / "playwright-core").exists():
        pytest.skip("Node, pnpm or the research-web dependencies are not installed")
    outcome_panel(tmp_path / "panel")
    outcome_panel(tmp_path / "panel", "NQ")  # to switch products while a card is pending
    charts = PanelCharts(tmp_path / "panel")
    monkeypatch.setattr(api_server, "panel_charts", lambda: charts)
    api = ThreadingHTTPServer(("127.0.0.1", 0), bar_cli.BarHandler)
    threading.Thread(target=api.serve_forever, daemon=True).start()
    port = _free_port()
    env = os.environ | {"RESEARCH_WEB_PORT": str(port), "RESEARCH_API_PORT": str(api.server_port)}
    page = subprocess.Popen(
        [pnpm, "exec", "vite", "--host", "127.0.0.1"],
        cwd=WEB,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        _wait(port, page)
        shot = os.environ.get("PANEL_BROWSER_SCREENSHOT", "")
        run = subprocess.run(
            [node, str(SCRIPT), f"http://127.0.0.1:{port}", *([shot] if shot else [])],
            cwd=WEB,
            capture_output=True,
            text=True,
            timeout=180,
        )
    finally:
        os.killpg(page.pid, signal.SIGTERM)
        page.wait(timeout=20)
        api.shutdown()
        api.server_close()
    if run.returncode == 77:
        pytest.skip(run.stderr.strip())
    assert run.returncode == 0, run.stdout + run.stderr
    logged = [json.loads(line) for line in (tmp_path / "looks.jsonl").read_text().splitlines()]
    # The lost check, retried from a reopened sheet through a server error, is one entry;
    # the card that arrived after the sheet closed and the product changed is the third.
    assert [(r["condition"], r["span"]) for r in logged] == [
        ("mom_60 < 0", "play"),
        ("mom_60 < 0", "check"),
        ("mom_60 < 0", "play"),
        ("mom_60 < 0", "play"),
        ("mom_60 < 0", "check"),
    ]


@pytest.mark.slow
def test_inventory_shows_closed_side_rule_results_in_the_browser(tmp_path, monkeypatch):
    node, pnpm = shutil.which("node"), shutil.which("pnpm")
    if not node or not pnpm or not (WEB / "node_modules" / "playwright-core").exists():
        pytest.skip("Node, pnpm or the research-web dependencies are not installed")
    outcome_panel(tmp_path / "panel")
    closed = [
        (
            r
            | dict(
                switch="off",
                state="failed",
                results=[["60 minutes", 42, "mean -0.01 (se 0.02)"]],
            )
            if r["id"] == "pivot_60"
            else r
        )
        for r in registry.RULES
    ]
    monkeypatch.setattr(registry, "RULES", tuple(closed))
    from backtest_runner import inventory as inv

    real_inventory = inv.inventory
    monkeypatch.setattr(
        inv, "inventory", lambda: real_inventory(tmp_path / "panel", out=tmp_path / "studies")
    )
    api = ThreadingHTTPServer(("127.0.0.1", 0), bar_cli.BarHandler)
    threading.Thread(target=api.serve_forever, daemon=True).start()
    port = _free_port()
    env = os.environ | {"RESEARCH_WEB_PORT": str(port), "RESEARCH_API_PORT": str(api.server_port)}
    page = subprocess.Popen(
        [pnpm, "exec", "vite", "--host", "127.0.0.1"],
        cwd=WEB,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        _wait(port, page)
        run = subprocess.run(
            [node, str(INVENTORY_SCRIPT), f"http://127.0.0.1:{port}"],
            cwd=WEB,
            capture_output=True,
            text=True,
            timeout=120,
        )
    finally:
        os.killpg(page.pid, signal.SIGTERM)
        page.wait(timeout=20)
        api.shutdown()
        api.server_close()
    if run.returncode == 77:
        pytest.skip(run.stderr.strip())
    assert run.returncode == 0, run.stdout + run.stderr


@pytest.mark.slow
def test_study_traces_on_panel_in_the_browser(tmp_path, monkeypatch):
    import numpy as np

    node, pnpm = shutil.which("node"), shutil.which("pnpm")
    if not node or not pnpm or not (WEB / "node_modules" / "playwright-core").exists():
        pytest.skip("Node, pnpm or the research-web dependencies are not installed")
    panels_root = tmp_path / "panel"
    studies_root = tmp_path / "studies"
    built = stored_study_panel(panels_root / "GC-development-a", "GC", 3, True)
    dates = np.load(built.folder / "base/date.npy").copy()
    dates[dates < 20100607] += 600
    np.save(built.folder / "base/date.npy", dates)
    last_y = int(dates.max()) // 10000
    manifest = built.manifest | dict(
        period="development",
        start="2010-06-07",
        end=f"{last_y}-12-31",
        rolls=[],
        rows=len(dates),
        calendar_edition="test",
    )
    (built.folder / "manifest.json").write_text(json.dumps(manifest))
    assert panel.Panel(built.folder).product == "GC"

    b_kept = studies.run(
        "bracket",
        ["GC"],
        root=panels_root,
        out=studies_root,
        horizon=15,
        every=15,
        first_test=2015,
        entry="next_open",
    )
    v_kept = studies.run(
        "volatility",
        ["GC"],
        root=panels_root,
        out=studies_root,
        horizon=15,
        every=15,
        first_test=2015,
    )
    b_id = Path(b_kept["folder"]).name
    v_id = Path(v_kept["folder"]).name

    charts = PanelCharts(panels_root)
    monkeypatch.setattr(api_server, "panel_charts", lambda: charts)
    monkeypatch.setattr(api_server, "studies_dir", lambda: studies_root)
    api = ThreadingHTTPServer(("127.0.0.1", 0), bar_cli.BarHandler)
    threading.Thread(target=api.serve_forever, daemon=True).start()
    port = _free_port()
    env = os.environ | {"RESEARCH_WEB_PORT": str(port), "RESEARCH_API_PORT": str(api.server_port)}
    page = subprocess.Popen(
        [pnpm, "exec", "vite", "--host", "127.0.0.1"],
        cwd=WEB,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        _wait(port, page)
        run = subprocess.run(
            [node, str(STUDY_SCRIPT), f"http://127.0.0.1:{port}", b_id, v_id],
            cwd=WEB,
            capture_output=True,
            text=True,
            timeout=120,
        )
    finally:
        os.killpg(page.pid, signal.SIGTERM)
        page.wait(timeout=20)
        api.shutdown()
        api.server_close()
    if run.returncode == 77:
        pytest.skip(run.stderr.strip())
    assert run.returncode == 0, run.stdout + run.stderr
