"""列出已配置资料库，并打开独立持锁的工作台实例。"""
from __future__ import annotations

import subprocess
import sys
import threading
import time
import os
from contextlib import nullcontext

from flows.modules.config_loader import REGISTRY_NAME, Settings, Workspace, load_settings, read_registry
from flows.modules.instance_lock import find_running_instance
from flows.modules.workspace_manager import registry_lock

_launch_lock = threading.Lock()


def workspace_info(settings: Settings) -> dict:
    choices = settings.workspaces or (Workspace(settings.workspace_id, settings.workspace_name, settings.input_dir, settings.output_dir),)
    if uses_registry(settings):
        choices, _, _ = read_registry(settings.root, settings.env)
    name = next((w.name for w in choices if w.key == settings.workspace_id), settings.workspace_name)
    return {"id": settings.workspace_id, "name": name,
            "input_dir": str(settings.input_dir), "output_dir": str(settings.output_dir),
            "source_files": settings.scan.get("source_files", []),
            "choices": [{"id": w.key, "name": w.name} for w in choices]}


def uses_registry(settings: Settings) -> bool:
    return (settings.root / REGISTRY_NAME).exists() and not any(k in os.environ for k in ("PDF_WORKSPACES", "TARGET_PDF_PATH"))


def start_workbench(target: Settings, port: int | None = None) -> str:
    """启动或复用后台服务；桌面窗口及 HTML 切库共用此入口。"""
    with registry_lock(target.root) if uses_registry(target) else nullcontext():
        if uses_registry(target):
            target = load_settings(target.root, workspace=target.workspace_id)
        return _start_workbench(target, port)


def _start_workbench(target: Settings, port: int | None) -> str:
    key = target.workspace_id
    settings = target
    if not target.input_dir.is_dir():
        raise ValueError("此资料库的 PDF 目录不存在，请在启动器中检查路径")
    if any(not (target.input_dir / name).is_file() for name in target.scan.get("source_files", [])):
        raise ValueError("此资料库指定的 PDF 不存在，请在启动器中检查文件选择")
    with _launch_lock:
        url = find_running_instance(target.output_dir, 0)
        if url:
            return url
        logs = settings.root / "logs"
        logs.mkdir(exist_ok=True)
        options = {"creationflags": subprocess.CREATE_NO_WINDOW} if hasattr(subprocess, "CREATE_NO_WINDOW") else {}
        args = [sys.executable, str(settings.root / "bank-scan-extractor.py"), "--no-browser", "--port", str(port if port is not None else 0)]
        if target.workspaces:
            args.extend(["--workspace", key])
        with (logs / f"workspace_{key}_launch.log").open("ab") as stream:
            process = subprocess.Popen(args, cwd=settings.root, stdout=stream, stderr=stream, **options)
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            url = find_running_instance(target.output_dir, 0)
            if url:
                return url
            if process.poll() is not None and process.returncode != 0:
                raise RuntimeError("资料库启动失败，请检查 logs 中对应资料库的启动日志")
            time.sleep(.1)
        raise RuntimeError("资料库启动尚未完成或目录已被批处理占用，请稍后重试")


def open_workspace(settings: Settings, key: str) -> str:
    choices = read_registry(settings.root, settings.env)[0] if uses_registry(settings) else settings.workspaces
    if not isinstance(key, str) or not any(w.key == key for w in choices):
        raise ValueError("资料库未配置，请在启动器中检查工作空间")
    target = load_settings(settings.root, workspace=key)
    return start_workbench(target)
