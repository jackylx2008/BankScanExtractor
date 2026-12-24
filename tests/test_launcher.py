"""桌面启动窗口及后台安全退出。"""
import json
import os
import sys
import threading
import time
from types import SimpleNamespace

try:
    import tkinter as tk
except ImportError:
    tk = None

import pytest

from flows.context import AppContext
from flows.gui.server import create_server
from flows.modules.config_loader import load_settings
from flows.modules.instance_lock import InstanceLock, find_running_instance
from flows.modules.launcher_control import LauncherControl
from flows.modules.storage import Repository
from flows.workflows.scan import ScanWorkflow
from test_core import context
from test_instance_reuse import entry_module
from test_workspaces import workspace_config


def test_default_entry_opens_launcher_without_loading_database(tmp_path, monkeypatch):
    ctx = context(tmp_path, 1)
    ctx.settings.app["log_level"] = "INFO"
    entry = entry_module()
    calls = []
    monkeypatch.setattr(entry, "load_settings", lambda _, **kwargs: ctx.settings)
    monkeypatch.setattr(entry, "setup_logger", lambda *a, **kw: None)
    monkeypatch.setitem(sys.modules, "flows.gui.launcher", SimpleNamespace(
        run_launcher=lambda settings, port: calls.append((settings, port)) or 0))

    def forbidden(*args, **kwargs):
        pytest.fail("点击启动前不应加载数据库或创建后台服务")

    monkeypatch.setattr(entry, "Repository", forbidden)
    monkeypatch.setattr(entry, "InstanceLock", forbidden)
    monkeypatch.setattr(sys, "argv", ["bank-scan-extractor.py"])
    assert entry.main() == 0
    assert calls == [(ctx.settings, None)]


def test_stop_all_waits_for_cleanup_and_leaves_unconfigured_service_running(tmp_path):
    first = workspace_config(tmp_path)
    second = load_settings(tmp_path, {}, workspace="second")
    (tmp_path / "unrelated").mkdir()
    unrelated_ctx = context(tmp_path / "unrelated", 1)
    settings_list = [first, second, unrelated_ctx.settings]
    owners, servers, workers = [], [], []
    release = threading.Event()
    try:
        for index, settings in enumerate(settings_list):
            owner = InstanceLock(settings.output_dir)
            owners.append(owner)
            workflow = ScanWorkflow(AppContext(settings, Repository(settings.output_dir)))
            server = create_server(workflow, 0, owner.instance_id)
            servers.append(server)

            def run(s=server, lock=owner, pause=index == 1):
                s.serve_forever(poll_interval=.05)
                s.server_close()
                if pause:
                    release.wait(3)
                lock.close()

            worker = threading.Thread(target=run, daemon=True)
            workers.append(worker)
            worker.start()
            owner.publish(f"http://127.0.0.1:{server.server_address[1]}")
        messages, errors = [], []

        def stop():
            try:
                LauncherControl(first).stop_all(progress=messages.append, timeout=4)
            except Exception as exc:
                errors.append(exc)

        stopper = threading.Thread(target=stop)
        stopper.start()
        deadline = time.monotonic() + 3
        while not messages and time.monotonic() < deadline:
            time.sleep(.02)
        assert messages and stopper.is_alive()
        assert find_running_instance(unrelated_ctx.settings.output_dir, 0)
        release.set()
        stopper.join(4)
        assert not stopper.is_alive() and not errors
        assert not (first.output_dir / ".workbench.instance.json").exists()
        assert not (second.output_dir / ".workbench.instance.json").exists()
        assert find_running_instance(unrelated_ctx.settings.output_dir, 0)
    finally:
        release.set()
        for server in servers:
            server.shutdown()
            server.server_close()
        for worker in workers:
            worker.join(4)
        for owner in owners:
            owner.close()


def test_stale_registry_does_not_delay_exit(tmp_path):
    ctx = context(tmp_path, 1)
    (ctx.settings.output_dir / ".workbench.instance.json").write_text(
        json.dumps({"url": "http://127.0.0.1:1", "instance_id": "stale", "pid": 1}), encoding="utf-8")
    LauncherControl(ctx.settings).stop_all(timeout=0)


def tk_root():
    if tk is None:
        pytest.skip("当前 Python 未安装 Tk")
    try:
        from flows.gui.launcher import create_root
        root = create_root()
    except RuntimeError as exc:
        if os.name == "nt":
            raise
        pytest.skip(f"当前环境没有 Tk 桌面显示：{exc}")
    root.withdraw()
    return root


def pump(root, predicate, seconds=3):
    deadline = time.monotonic() + seconds
    while not predicate() and time.monotonic() < deadline:
        root.update()
        time.sleep(.01)
    assert predicate()


def test_launcher_start_exit_and_window_close_are_responsive(tmp_path):
    ctx = context(tmp_path, 1)
    events = []
    released = threading.Event()

    class Control:
        def status(self, key):
            return None

        def start(self, key):
            events.append("started")
            released.wait(2)
            return "http://127.0.0.1:12345"

        def stop_all(self, progress):
            events.append("stopped")
            progress("正在保存记录")

    root = tk_root()
    from flows.gui.launcher import LauncherWindow
    ui = LauncherWindow(root, ctx.settings, Control(), lambda url: events.append(url))
    try:
        ui.start_button.invoke()
        ui.exit()  # Clicking X during startup schedules cleanup instead of abandoning the child.
        assert ui.exit_requested and not ui.destroyed
        released.set()
        pump(root, lambda: ui.destroyed)
        assert events[0] == "started" and "stopped" in events
    finally:
        if not ui.destroyed:
            root.destroy()


def test_launcher_can_reopen_browser_and_retains_exit_on_browser_failure(tmp_path):
    ctx = context(tmp_path, 1)
    calls = []

    class Control:
        def status(self, key):
            return "http://127.0.0.1:12345"

        def start(self, key):
            calls.append(key)
            return "http://127.0.0.1:12345"

        def stop_all(self, progress):
            calls.append("exit")

    def browser(url):
        raise OSError("browser unavailable")

    root = tk_root()
    from flows.gui.launcher import LauncherWindow
    ui = LauncherWindow(root, ctx.settings, Control(), browser)
    try:
        ui.start_button.invoke()
        pump(root, lambda: not ui.busy)
        assert "手动打开" in ui.status_text.get()
        ui.start_button.invoke()
        pump(root, lambda: not ui.busy)
        assert len(calls) == 2
        ui.exit_button.invoke()
        pump(root, lambda: ui.destroyed)
        assert calls[-1] == "exit"
    finally:
        if not ui.destroyed:
            root.destroy()


def test_launcher_registry_management_and_dialog(tmp_path, monkeypatch):
    from flows.gui.launcher import LauncherWindow, WorkspaceDialog
    from flows.modules.workspace_manager import WorkspaceManager
    settings = workspace_config(tmp_path)
    manager = WorkspaceManager(settings)
    folder = tmp_path / "new"
    folder.mkdir()
    pdf = folder / "example.pdf"
    pdf.touch()
    root = tk_root()
    ui = LauncherWindow(root, manager.settings(), manager=manager)
    try:
        assert len(ui.selector.get_children()) == 2
        dialog = WorkspaceDialog(root, manager, None, ui.refresh)
        dialog.mode.set("files")
        dialog.update_mode()
        monkeypatch.setattr("flows.gui.launcher.filedialog.askopenfilenames", lambda **_: (str(pdf),))
        dialog.pick_files()
        dialog.name.set("GUI 新库")
        dialog.default.set(True)
        dialog.save()
        assert len(ui.selector.get_children()) == 3
        key = ui.key()
        assert manager.settings().workspace_id == key
        assert manager.settings(key).scan["source_files"] == ["example.pdf"]
        monkeypatch.setattr("flows.gui.launcher.messagebox.askyesno", lambda *a, **kw: True)
        ui.remove()
        assert len(ui.selector.get_children()) == 2 and pdf.exists()
    finally:
        root.destroy()
