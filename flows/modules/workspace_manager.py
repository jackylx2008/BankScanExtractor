"""桌面资料库登记管理：只写配置，不搬移或删除业务数据。"""
from __future__ import annotations

import json
import os
import secrets
from contextlib import ExitStack, contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile

from flows.modules.config_loader import (REGISTRY_NAME, Settings, Workspace, load_environment, load_settings,
                                         output_subdir, read_registry, resolve_path, valid_pdf_names, validate_workspaces)
from flows.modules.instance_lock import InstanceAlreadyRunning, InstanceLock


def portable_path(root: Path, env: dict[str, str], path: Path) -> str:
    cloud = resolve_path(root, env["CLOUDSTATION_ROOT"])
    path = path.resolve()
    if path.is_relative_to(cloud):
        relative = path.relative_to(cloud).as_posix()
        return "${CLOUDSTATION_ROOT}" + ("/" + relative if relative != "." else "")
    if path.is_relative_to(root.resolve()):
        return path.relative_to(root.resolve()).as_posix()
    return str(path)


@contextmanager
def registry_lock(root: Path):
    """同一项目不同启动器之间互斥，避免登记表更新丢失。"""
    try:
        lock = InstanceLock(root / ".runtime" / "workspace-registry")
    except InstanceAlreadyRunning as exc:
        raise ValueError("另一个启动器正在更新资料库或启动后台，请稍后重试") from exc
    try:
        yield
    finally:
        lock.close()


class WorkspaceManager:
    def __init__(self, settings: Settings):
        self.root = settings.root
        self.path = self.root / REGISTRY_NAME
        self.env, overrides = load_environment(self.root)
        if any(k in overrides for k in ("PDF_WORKSPACES", "TARGET_PDF_PATH")):
            raise ValueError("当前进程使用了外部 PDF 环境变量覆盖，请取消覆盖后使用可视化管理")
        with registry_lock(self.root):
            if not self.path.exists():
                items = list(settings.workspaces)
                if not items and settings.workspace_id:
                    items = [Workspace(settings.workspace_id, settings.workspace_name, settings.input_dir, settings.output_dir,
                                       tuple(settings.scan.get("source_files", ())))]
                default = self.env.get("PDF_DEFAULT_WORKSPACE") or (items[0].key if items else None)
                if default not in {w.key for w in items}:
                    default = items[0].key if items else None
                self._write(items, default, output_subdir(self.env.get("PDF_OUTPUT_SUBDIR", "归类后")))

    def read(self):
        return read_registry(self.root, self.env)

    def settings(self, key: str | None = None) -> Settings:
        return load_settings(self.root, workspace=key, allow_empty=True)

    def _write(self, items: list[Workspace], default: str | None, subdir: str):
        validate_workspaces(items)
        payload = {"version": 1, "default_workspace": default, "output_subdir": subdir, "workspaces": [
            {"id": w.key, "name": w.name, "input_dir": portable_path(self.root, self.env, w.input_dir),
             "output_dir": portable_path(self.root, self.env, w.output_dir), "source_files": list(w.source_files)} for w in items]}
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.root, prefix=".workspaces-", suffix=".tmp", delete=False) as stream:
            temp = Path(stream.name)
            try:
                json.dump(payload, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            except Exception:
                stream.close()
                temp.unlink(missing_ok=True)
                raise
        try:
            os.replace(temp, self.path)
        finally:
            temp.unlink(missing_ok=True)

    @staticmethod
    def _find(items, key):
        found = next((w for w in items if w.key == key), None)
        if found is None:
            raise ValueError("资料库已不存在，请刷新列表")
        return found

    @staticmethod
    def _require_idle(stack: ExitStack, workspace: Workspace):
        # Also protects in-flight shutdown and CLI batches, not just published HTTP services.
        if workspace.output_dir.exists():
            try:
                lock = InstanceLock(workspace.output_dir)
            except InstanceAlreadyRunning as exc:
                raise ValueError("该资料库正在运行或收尾，请先关闭工作台并等待后台退出") from exc
            stack.callback(lock.close)

    def save(self, name: str, directory: Path, files=(), *, original: Workspace | None = None,
             make_default: bool = False, allow_missing: bool = False) -> str:
        name = name.strip()
        if not name or not directory.is_dir():
            raise ValueError("请输入资料库名称并选择有效的 PDF 文件夹")
        directory = directory.resolve()
        files = tuple(files)
        if not valid_pdf_names(files):
            raise ValueError("PDF 文件名必须不重复，且不能包含目录路径")
        if not allow_missing and any(not (directory / filename).is_file() for filename in files):
            raise ValueError("指定的 PDF 不存在，请重新选择；合并目标可允许尚未复制的 PDF")
        with registry_lock(self.root), ExitStack() as stack:
            items, default, subdir = self.read()
            if original:
                current = self._find(items, original.key)
                if current != original:
                    raise ValueError("资料库配置已被其他启动器修改，请刷新后重试")
                key = current.key
            else:
                current = None
                key = "ws_" + secrets.token_hex(8)
                while any(w.key == key for w in items):
                    key = "ws_" + secrets.token_hex(8)
            output = current.output_dir if current and current.input_dir == directory else (directory / subdir).resolve()
            if (not current or current.input_dir != directory) and output.parent != directory:
                raise ValueError("结果目录必须位于 PDF 输入目录内")
            item = Workspace(key, name, directory, output, files)
            updated = [item if w.key == key else w for w in items] if current else [*items, item]
            validate_workspaces(updated)
            if current and (current.input_dir != directory or current.source_files != files):
                self._require_idle(stack, current)
            if not current or current.output_dir != output:
                self._require_idle(stack, item)
            self._write(updated, key if make_default or default is None else default, subdir)
            return key

    def remove(self, original: Workspace):
        with registry_lock(self.root), ExitStack() as stack:
            items, default, subdir = self.read()
            current = self._find(items, original.key)
            if current != original:
                raise ValueError("资料库配置已变化，请刷新后重试")
            self._require_idle(stack, current)
            remaining = [w for w in items if w.key != current.key]
            if default == current.key:
                default = remaining[0].key if remaining else None
            self._write(remaining, default, subdir)

    def set_default(self, key: str):
        with registry_lock(self.root):
            items, _, subdir = self.read()
            self._find(items, key)
            self._write(items, key, subdir)
