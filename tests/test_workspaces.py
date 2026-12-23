"""多资料库配置、跨库隔离与独立后台实例。"""
import json
import os
import re
import threading
import time
from pathlib import Path
from urllib.request import Request, urlopen

import pytest

from flows.context import AppContext
from flows.gui.server import create_server
from flows.modules.config_loader import load_settings
from flows.modules.instance_lock import InstanceAlreadyRunning, InstanceLock, find_running_instance
from flows.modules.pdf_source import discover
from flows.modules.storage import Repository
from flows.modules.workspaces import open_workspace
from flows.workflows.scan import ScanWorkflow
from test_core import pair, pdf


def workspace_config(tmp_path):
    (tmp_path / "common.env").write_text("CLOUDSTATION_ROOT=.\n", encoding="utf-8")
    (tmp_path / "pdf.env").write_text(
        "PDF_WORKSPACES=first,second\nPDF_DEFAULT_WORKSPACE=first\n"
        "PDF_FIRST_NAME=示例资料库一\nPDF_FIRST_PATH=first\nPDF_SECOND_NAME=示例资料库二\nPDF_SECOND_PATH=second\n",
        encoding="utf-8")
    (tmp_path / "config.yaml").write_text(
        "app:\n  output_dir: ${OUTPUT_DIR:-output}\nflows:\n  scan:\n    input_path: ${TARGET_PDF_PATH}\n", encoding="utf-8")
    for name in ("first", "second"):
        directory = tmp_path / name
        directory.mkdir()
        pdf(directory / "2026-01-01_被告发来银行流水_示例银行.pdf", 1)
    return load_settings(tmp_path, {})


def test_workspace_paths_are_derived_and_legacy_remains_supported(tmp_path):
    first = workspace_config(tmp_path)
    second = load_settings(tmp_path, {"OUTPUT_DIR": "must-not-share"}, workspace="second")
    assert first.input_dir == tmp_path / "first"
    assert first.output_dir == first.input_dir / "归类后"
    assert second.output_dir == second.input_dir / "归类后"
    assert second.output_dir != first.output_dir
    assert second.workspace_name == "示例资料库二"
    assert second.scan["input_path"] == str(second.input_dir)
    assert second.app["output_dir"] == str(second.output_dir)
    assert len(first.workspaces) == 2
    with pytest.raises(ValueError, match="不存在"):
        load_settings(tmp_path, {}, workspace="unknown")
    (tmp_path / "pdf.env").write_text("TARGET_PDF_PATH=first\n", encoding="utf-8")
    assert load_settings(tmp_path, {}).output_dir == tmp_path / "output"


def test_explicit_pdf_profile_does_not_include_other_files_or_change_legacy_policy(tmp_path):
    workspace_config(tmp_path)
    source = tmp_path / "second" / "example_工商银行流水.pdf"
    pdf(source, 1)
    settings = load_settings(tmp_path, {"PDF_SECOND_PATH": str(source)}, workspace="second")
    assert settings.input_dir == source.parent
    assert settings.output_dir == source.parent / "归类后"
    assert settings.scan["source_files"] == [source.name]
    rows, ignored = discover(settings.input_dir, settings.scan["source_files"])
    assert [r["name"] for r in rows] == [source.name]
    assert rows[0]["bank_name"] == "工商银行" and not ignored
    legacy, ignored = discover(settings.input_dir)
    assert source.name in ignored and len(legacy) == 1
    with pytest.raises(ValueError):
        discover(settings.input_dir, ["../example.pdf"])
    source.unlink()
    with pytest.raises(ValueError, match="不存在"):
        discover(settings.input_dir, settings.scan["source_files"])


def test_profile_can_select_two_pdf_names_in_one_directory(tmp_path):
    workspace_config(tmp_path)
    names = ["报告 A.pdf", "报告 B.pdf"]
    for name in names:
        pdf(tmp_path / "first" / name)
    settings = load_settings(tmp_path, {"PDF_FIRST_FILES": json.dumps(names)}, workspace="first")
    sources, _ = discover(settings.input_dir, settings.scan["source_files"])
    assert [row["name"] for row in sources] == names


@pytest.mark.parametrize("override", [
    {"PDF_WORKSPACES": "first,first"},
    {"PDF_WORKSPACES": "first,../escape"},
    {"PDF_OUTPUT_SUBDIR": "../shared"},
    {"PDF_SECOND_PATH": "first"},
    {"PDF_SECOND_PATH": "first/归类后/child"},
    {"PDF_SECOND_PATH": ""},
])
def test_workspace_configuration_rejects_ambiguous_or_unsafe_paths(tmp_path, override):
    workspace_config(tmp_path)
    with pytest.raises(ValueError):
        load_settings(tmp_path, override)


def test_identical_source_and_transaction_ids_stay_isolated_between_databases(tmp_path):
    first = workspace_config(tmp_path)
    second = load_settings(tmp_path, {}, workspace="second")
    repos = [Repository(s.output_dir) for s in (first, second)]
    a, b = pair()
    # If databases were mixed, these two legs could form a transfer.
    repos[0].save_page("a" * 64, 1, [a], status="done")
    repos[1].save_page("a" * 64, 1, [b], status="done")
    repos[0].edit_objection(a["transaction_id"], "仅属于第一个资料库", 0)
    repos[0].verify_selected([{"transaction_id": a["transaction_id"], "revision": 0}])
    assert not repos[0].links() and not repos[1].links()
    assert not repos[1].of_type("correction")
    assert repos[1].of_type("transaction")[0]["review_status"] == "pending"
    assert not repos[1].of_type("transaction")[0].get("objection")
    locks = [InstanceLock(s.output_dir) for s in (first, second)]
    try:
        with pytest.raises(InstanceAlreadyRunning):
            InstanceLock(first.output_dir)
    finally:
        for lock in locks:
            lock.close()
    restored = Repository(first.output_dir).of_type("transaction")[0]
    assert restored["objection"] == "仅属于第一个资料库"


def test_api_describes_only_current_workspace_database(tmp_path):
    settings = workspace_config(tmp_path)
    repo = Repository(settings.output_dir)
    repo.save_page("a" * 64, 1, [pair()[0]], status="done")
    server = create_server(ScanWorkflow(AppContext(settings, repo)), 0)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}"
        with urlopen(url) as response:
            token = re.search(r'<meta name="api-token" content="([^"]+)"', response.read().decode())[1]
        headers = {"X-Workbench-Token": token}
        with urlopen(Request(url + "/api/data", headers=headers)) as response:
            data = json.load(response)
        assert data["workspace"]["id"] == "first"
        assert len(data["workspace"]["choices"]) == 2
        assert len(data["transactions"]) == 1
        assert data["workspace"]["output_dir"] == str(settings.output_dir)
    finally:
        server.shutdown()
        server.server_close()
        worker.join()


def test_real_workspace_child_launch_reuses_instance(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[1]
    for name in ("first", "second"):
        (tmp_path / name).mkdir()
    overrides = {"CLOUDSTATION_ROOT": str(tmp_path), "PDF_WORKSPACES": "first,second",
                 "PDF_DEFAULT_WORKSPACE": "first", "PDF_FIRST_PATH": str(tmp_path / "first"),
                 "PDF_SECOND_PATH": str(tmp_path / "second"), "PDF_OUTPUT_SUBDIR": "归类后",
                 "LLAMACPP_BASE_URL": "http://127.0.0.1:1/v1"}
    for key, value in overrides.items():
        monkeypatch.setenv(key, value)
    settings = load_settings(root)
    target = load_settings(root, workspace="second")
    with pytest.raises(ValueError):
        open_workspace(settings, "not_configured")
    url = open_workspace(settings, "second")
    try:
        assert open_workspace(settings, "second") == url
        assert find_running_instance(settings.output_dir, 0) is None
        assert (target.output_dir / ".workbench.instance.json").exists()
        assert not (settings.output_dir / ".workbench.instance.json").exists()
        with urlopen(url) as response:
            html = response.read().decode()
        token = re.search(r'<meta name="api-token" content="([^"]+)"', html)[1]
        headers = {"X-Workbench-Token": token, "Content-Type": "application/json"}
        with urlopen(Request(url + "/api/data", headers=headers)) as response:
            data = json.load(response)
        assert data["workspace"]["id"] == "second"
        assert not data["transactions"]
    finally:
        with urlopen(Request(url + "/api/shutdown", headers=headers, data=b"{}")):
            pass
        deadline = time.monotonic() + 5
        while (target.output_dir / ".workbench.instance.json").exists() and time.monotonic() < deadline:
            time.sleep(.05)
        assert not (target.output_dir / ".workbench.instance.json").exists()


@pytest.mark.skipif(os.environ.get("RUN_BROWSER_TESTS") != "1", reason="可选浏览器测试")
def test_workspace_switch_saves_drafts_and_navigates_to_isolated_database(tmp_path, monkeypatch):
    from playwright.sync_api import sync_playwright
    first = workspace_config(tmp_path)
    second = load_settings(tmp_path, {}, workspace="second")
    repos = [Repository(s.output_dir) for s in (first, second)]
    a, b = pair()
    repos[0].save_page("a" * 64, 1, [a], status="done")
    repos[1].save_page("a" * 64, 1, [b], status="done")
    servers = [create_server(ScanWorkflow(AppContext(s, repo)), 0) for s, repo in zip((first, second), repos)]
    threads = [threading.Thread(target=server.serve_forever, daemon=True) for server in servers]
    for worker in threads:
        worker.start()
    urls = [f"http://127.0.0.1:{server.server_address[1]}" for server in servers]

    def open_target(settings, key):
        assert key == "second"
        return urls[1]

    monkeypatch.setattr("flows.gui.server.open_workspace", open_target)
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(urls[0])
            page.wait_for_function("()=>document.querySelector('#workspace-switch').options.length===2")
            assert page.locator('#workspace-switch').input_value() == 'first'
            assert '示例资料库一' in page.title()
            page.locator('[data-view="transactions"]').click()
            page.locator('[data-objection]').click()
            page.locator('#objection-text').fill('应保存在原资料库')
            page.locator('#stage-objection').click()
            page.locator('#workspace-switch').select_option('second')
            page.wait_for_url(urls[1] + '/')
            page.wait_for_function("()=>document.querySelector('#workspace-switch').value==='second'")
            assert repos[0].of_type('transaction')[0]['objection'] == '应保存在原资料库'
            assert not repos[1].of_type('transaction')[0].get('objection')
            assert '示例资料库二' in page.title()
            assert not errors
            browser.close()
    finally:
        for server in servers:
            server.shutdown()
            server.server_close()
        for worker in threads:
            worker.join()
