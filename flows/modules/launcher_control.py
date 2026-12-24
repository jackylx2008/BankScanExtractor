"""桌面启动器的后台服务控制，不依赖 Tk 或浏览器关闭事件。"""
from __future__ import annotations

import json
import re
import time
from dataclasses import replace
from urllib.request import Request, ProxyHandler, build_opener

from flows.modules.config_loader import Settings, load_settings
from flows.modules.instance_lock import InstanceAlreadyRunning, InstanceLock, NoRedirect, find_running_instance
from flows.modules.workspaces import start_workbench, uses_registry


class LauncherControl:
    def __init__(self, settings: Settings, port: int | None = None):
        self.settings = settings
        self.port = port

    def target(self, key: str) -> Settings:
        if uses_registry(self.settings):
            return load_settings(self.settings.root, workspace=key)
        if key == self.settings.workspace_id:
            return self.settings
        choice = next((w for w in self.settings.workspaces if w.key == key), None)
        if choice is None:
            raise ValueError("资料库未配置")
        return replace(self.settings, input_dir=choice.input_dir, output_dir=choice.output_dir,
                       workspace_id=choice.key, workspace_name=choice.name,
                       app={**self.settings.app, "output_dir": str(choice.output_dir)},
                       scan={**self.settings.scan, "input_path": str(choice.input_dir), "source_files": list(choice.source_files)})

    def start(self, key: str) -> str:
        target = self.target(key)
        port = self.port if self.port is not None else int(target.app.get("port", 8765))
        return start_workbench(target, port)

    def status(self, key: str) -> str | None:
        return find_running_instance(self.target(key).output_dir, 0)

    def stop_all(self, progress=None, timeout: float | None = None) -> None:
        """仅关闭当前项目配置且身份验证通过的服务，等待其释放目录锁。"""
        settings = load_settings(self.settings.root, allow_empty=True) if uses_registry(self.settings) else self.settings
        choices = settings.workspaces or ((settings,) if settings.workspace_id else ())
        pending, failures = [], []
        opener = build_opener(ProxyHandler({}), NoRedirect())
        for choice in choices:
            key = choice.key if settings.workspaces else settings.workspace_id
            target = self.target(key)
            registry = target.output_dir / ".workbench.instance.json"
            try:
                url = find_running_instance(target.output_dir, 0)
                if not url:
                    # A service may already be finishing an in-flight AI request.
                    if registry.exists():
                        try:
                            probe = InstanceLock(target.output_dir)
                        except InstanceAlreadyRunning:
                            record = json.loads(registry.read_text(encoding="utf-8"))
                            pending.append((target.workspace_name, registry, record.get("instance_id")))
                        else:
                            probe.close()
                    continue
                record = json.loads(registry.read_text(encoding="utf-8"))
                with opener.open(url, timeout=5) as response:
                    html = response.read().decode("utf-8")
                match = re.search(r'<meta name="api-token" content="([^"]+)"', html)
                if not match:
                    raise RuntimeError("无法取得工作台退出令牌")
                request = Request(url + "/api/shutdown", data=b"{}",
                                  headers={"X-Workbench-Token": match[1], "Content-Type": "application/json"})
                with opener.open(request, timeout=5):
                    pass
                pending.append((target.workspace_name, registry, record.get("instance_id")))
            except (OSError, ValueError, RuntimeError) as exc:
                failures.append(f"{target.workspace_name}：{exc}")
        wait_seconds = timeout if timeout is not None else float(settings.env.get("LLAMACPP_TIMEOUT_SEC", "180")) + 15
        deadline = time.monotonic() + wait_seconds
        while pending:
            remaining = []
            for name, registry, identity in pending:
                try:
                    if json.loads(registry.read_text(encoding="utf-8")).get("instance_id") == identity:
                        remaining.append((name, registry, identity))
                except FileNotFoundError:
                    pass
                except (OSError, ValueError):
                    remaining.append((name, registry, identity))
            pending = remaining
            if not pending:
                break
            if progress:
                progress("正在退出：" + "、".join(item[0] for item in pending) + "；等待当前请求结束并保存记录…")
            if time.monotonic() >= deadline:
                failures.append("部分后台仍在收尾，请稍后再次点击退出")
                break
            time.sleep(.2)
        if failures:
            raise RuntimeError("；".join(failures))
