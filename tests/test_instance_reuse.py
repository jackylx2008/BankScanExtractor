"""重复启动复用实际服务，陈旧登记不可绕过进程锁。"""
import importlib.util
import json
import logging
import sys
import threading
from pathlib import Path

import pytest

from flows.gui.server import create_server
from flows.modules.instance_lock import InstanceAlreadyRunning, InstanceLock, find_running_instance
from flows.workflows.scan import ScanWorkflow
from test_core import context


def entry_module():
    path = Path(__file__).resolve().parents[1] / "bank-scan-extractor.py"
    spec = importlib.util.spec_from_file_location("workbench_entry", path)
    entry = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(entry)
    return entry


def test_duplicate_entry_reuses_server_and_no_browser_flag(tmp_path, monkeypatch):
    ctx = context(tmp_path, 1)
    ctx.settings.app["log_level"] = "INFO"
    owner = InstanceLock(ctx.settings.output_dir)
    server = create_server(ScanWorkflow(ctx), 0, owner.instance_id)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    url = f"http://127.0.0.1:{server.server_address[1]}"
    owner.publish(url)
    entry = entry_module()
    opened = []
    monkeypatch.setattr(entry, "load_settings", lambda _: ctx.settings)
    monkeypatch.setattr(entry, "setup_logger", lambda *a, **kw: None)
    monkeypatch.setattr(entry, "get_logger", lambda _: logging.getLogger("reuse-test"))
    monkeypatch.setattr(entry, "open_workbench", opened.append)

    def should_not_start(*args, **kwargs):
        pytest.fail("重复启动不应再次加载数据库或创建服务")

    monkeypatch.setattr(entry, "Repository", should_not_start)
    monkeypatch.setattr(entry, "create_server", should_not_start)
    try:
        assert find_running_instance(ctx.settings.output_dir, 0) == url
        monkeypatch.setattr(sys, "argv", ["bank-scan-extractor.py"])
        assert entry.main() == 0 and opened == [url]
        monkeypatch.setattr(sys, "argv", ["bank-scan-extractor.py", "--no-browser"])
        assert entry.main() == 0 and opened == [url]
        with pytest.raises(InstanceAlreadyRunning):
            InstanceLock(ctx.settings.output_dir)
        path = ctx.settings.output_dir / ".workbench.instance.json"
        record = json.loads(path.read_text())
        record["instance_id"] = "stale-instance"
        path.write_text(json.dumps(record))
        assert find_running_instance(ctx.settings.output_dir, 0) is None
    finally:
        server.shutdown()
        server.server_close()
        worker.join()
        owner.close()


def test_close_cleans_own_registration_and_stale_lock_file_reopens(tmp_path):
    first = InstanceLock(tmp_path)
    first.publish("http://127.0.0.1:1")
    first.close()
    assert not (tmp_path / ".workbench.instance.json").exists()
    second = InstanceLock(tmp_path)
    second.close()


@pytest.mark.parametrize("url", ["http://example.com:80", "https://127.0.0.1:1", "http://user@127.0.0.1:1", "http://127.0.0.1:1/path"])
def test_registry_cannot_redirect_browser_outside_verified_service(tmp_path, url):
    (tmp_path / ".workbench.instance.json").write_text(json.dumps({"url": url, "instance_id": "sample"}))
    assert find_running_instance(tmp_path, 0) is None
