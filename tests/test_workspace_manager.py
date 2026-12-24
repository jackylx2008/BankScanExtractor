"""可视化登记的迁移、隔离、路径可移植性及后台刷新。"""
import json
import re
import threading
from urllib.request import Request, urlopen

import pytest

from flows.modules.config_loader import load_settings
from flows.context import AppContext
from flows.gui.server import create_server
from flows.modules.instance_lock import InstanceLock
from flows.modules.storage import Repository
from flows.modules.workspace_manager import WorkspaceManager
from flows.modules.workspaces import workspace_info
from flows.workflows.scan import ScanWorkflow
from test_workspaces import workspace_config


def test_migration_preserves_ids_paths_files_and_default(tmp_path):
    original = workspace_config(tmp_path)
    env = tmp_path / "pdf.env"
    env.write_text(env.read_text(encoding="utf-8") + 'PDF_FIRST_FILES=["example.pdf"]\n', encoding="utf-8")
    original = load_settings(tmp_path, {})
    original.workspaces[0].output_dir.mkdir()
    state = original.output_dir / "state.jsonl"
    state.write_bytes(b"existing authoritative data\n")
    before = env.read_bytes()
    manager = WorkspaceManager(original)
    items, default, _ = manager.read()
    assert tuple(items) == original.workspaces and default == "first"
    assert manager.settings("second").output_dir == original.workspaces[1].output_dir
    assert manager.settings().scan["source_files"] == ["example.pdf"]
    assert state.read_bytes() == b"existing authoritative data\n" and env.read_bytes() == before
    raw = json.loads(manager.path.read_text(encoding="utf-8"))
    assert raw["workspaces"][0]["input_dir"] == "${CLOUDSTATION_ROOT}/first"
    # Once migrated the legacy file no longer resurrects removed records.
    manager.remove(items[1])
    assert [w.key for w in WorkspaceManager(original).read()[0]] == ["first"]
    assert env.read_bytes() == before


def test_create_edit_remove_default_and_live_choices(tmp_path):
    settings = workspace_config(tmp_path)
    manager = WorkspaceManager(settings)
    directory = tmp_path / "第三 工作空间 # 样例"
    directory.mkdir()
    (directory / "sample.pdf").write_bytes(b"sample")
    key = manager.save("第三库", directory, ["sample.pdf"], make_default=True)
    current = manager.settings(key)
    assert current.workspace_id == key and current.input_dir == directory
    assert current.output_dir == directory / "归类后"
    assert manager.settings().workspace_id == key
    assert key in [item["id"] for item in workspace_info(settings)["choices"]]
    item = next(w for w in current.workspaces if w.key == key)
    assert manager.save("已改名", directory, ["sample.pdf"], original=item) == key
    assert manager.settings(key).workspace_name == "已改名"
    with pytest.raises(ValueError, match="已被其他"):
        manager.save("过期编辑", directory, original=item)
    current = manager.settings(key)
    current.output_dir.mkdir()
    evidence = current.output_dir / "state.jsonl"
    evidence.write_bytes(b"preserve")
    manager.remove(next(w for w in current.workspaces if w.key == key))
    assert evidence.read_bytes() == b"preserve" and (directory / "sample.pdf").exists()
    assert manager.settings().workspace_id == "first"
    assert key not in [item["id"] for item in workspace_info(settings)["choices"]]
    with pytest.raises(ValueError, match="不存在"):
        manager.settings(key)


def test_lock_and_validation_protect_workspace_sources(tmp_path):
    original = workspace_config(tmp_path)
    manager = WorkspaceManager(original)
    item = manager.read()[0][0]
    folder = tmp_path / "new"
    folder.mkdir()
    lock = InstanceLock(item.output_dir)
    try:
        with pytest.raises(ValueError, match="正在运行"):
            manager.save("改路径", folder, original=item)
        with pytest.raises(ValueError, match="正在运行"):
            manager.remove(item)
        manager.set_default("second")
        assert manager.settings().workspace_id == "second"
    finally:
        lock.close()
    with pytest.raises(ValueError, match="相同的 PDF"):
        manager.save("重复", item.input_dir)
    with pytest.raises(ValueError, match="PDF 不存在"):
        manager.save("缺文件", folder, ["future.pdf"])
    key = manager.save("合并目标", folder, ["future.pdf"], allow_missing=True)
    assert manager.settings(key).scan["source_files"] == ["future.pdf"]
    with pytest.raises(ValueError, match="目录路径"):
        manager.save("不安全", folder, ["../escape.pdf"], allow_missing=True)


def test_empty_registry_and_legacy_single_directory_are_supported(tmp_path):
    original = workspace_config(tmp_path)
    (tmp_path / "pdf.env").write_text("TARGET_PDF_PATH=first\n", encoding="utf-8")
    legacy = load_settings(tmp_path, {})
    manager = WorkspaceManager(legacy)
    item = manager.read()[0][0]
    assert item.key == "default" and item.output_dir == tmp_path / "output"
    manager.remove(item)
    assert manager.read()[0] == []
    assert not manager.settings().workspace_id
    with pytest.raises(ValueError, match="尚未创建"):
        load_settings(tmp_path, {})
    key = manager.save("重新添加", original.input_dir)
    assert manager.settings().workspace_id == key


def test_corrupt_registry_does_not_fall_back_to_pdf_env(tmp_path):
    settings = workspace_config(tmp_path)
    manager = WorkspaceManager(settings)
    manager.path.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="workspaces.json"):
        load_settings(tmp_path, {})


def test_no_pdf_env_can_create_first_workspace(tmp_path):
    workspace_config(tmp_path)
    (tmp_path / "pdf.env").unlink()
    settings = load_settings(tmp_path, {}, allow_empty=True)
    assert not settings.workspace_id
    manager = WorkspaceManager(settings)
    assert not manager.read()[0]
    key = manager.save("首个工作空间", tmp_path / "first")
    assert manager.settings().workspace_id == key


def test_running_workbench_status_refreshes_registry_without_switching_database(tmp_path):
    settings = workspace_config(tmp_path)
    manager = WorkspaceManager(settings)
    settings = manager.settings("first")
    server = create_server(ScanWorkflow(AppContext(settings, Repository(settings.output_dir))), 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with urlopen(url) as response:
            token = re.search(r'<meta name="api-token" content="([^"]+)"', response.read().decode())[1]
        folder = tmp_path / "third"
        folder.mkdir()
        key = manager.save("新资料库", folder, make_default=True)
        with urlopen(Request(url + "/api/status", headers={"X-Workbench-Token": token})) as response:
            info = json.load(response)["workspace"]
        assert info["id"] == "first" and info["output_dir"] == str(settings.output_dir)
        assert {choice["id"] for choice in info["choices"]} == {"first", "second", key}
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
