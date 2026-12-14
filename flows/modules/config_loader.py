"""集中加载环境、应用配置与跨平台路径。"""
from __future__ import annotations

import os
import platform
import re
from dataclasses import dataclass
from pathlib import Path

import yaml
from dotenv import dotenv_values


def expand(value: str, env: dict[str, str]) -> str:
    pattern = re.compile(r"\$\{([A-Z_][A-Z_0-9]*)(?::-([^}]*))?\}")
    for _ in range(12):
        updated = pattern.sub(lambda m: env.get(m[1], m[2] or ""), value)
        if updated == value:
            return updated
        value = updated
    raise ValueError("配置变量循环引用")


def resolve_path(root: Path, value: str) -> Path:
    path = Path(value).expanduser()
    return (path if path.is_absolute() else root / path).resolve()


@dataclass(frozen=True)
class Settings:
    root: Path
    env: dict[str, str]
    app: dict
    scan: dict
    input_dir: Path
    output_dir: Path


def load_settings(root: Path, environ: dict[str, str] | None = None) -> Settings:
    env: dict[str, str] = {}
    for name in ("common.env", "pdf.env"):
        env.update({k: v for k, v in dotenv_values(root / name, interpolate=False).items() if v is not None})
    env.update(dict(os.environ) if environ is None else environ)
    suffix = {"Windows": "WINDOWS", "Darwin": "MACOS", "Linux": "LINUX"}.get(platform.system(), "LINUX")
    env.setdefault("CLOUDSTATION_ROOT", env.get(f"CLOUDSTATION_ROOT_{suffix}", ""))
    env = {k: expand(v, env) for k, v in env.items()}
    if not env.get("CLOUDSTATION_ROOT"):
        raise ValueError("请在 common.env 配置 CLOUDSTATION_ROOT 或当前平台根目录")
    data = yaml.safe_load(expand((root / "config.yaml").read_text(encoding="utf-8"), env))
    app, scan = data["app"], data["flows"]["scan"]
    if not scan.get("input_path"):
        raise ValueError("请在 pdf.env 设置 TARGET_PDF_PATH")
    for key in ("LLAMACPP_STDOUT_LOG_PATH", "LLAMACPP_STDERR_LOG_PATH"):
        value = env.get(key, "")
        if value.startswith(("log/", "log\\")):
            env[key] = "logs/" + value[4:]
    return Settings(root, env, app, scan, resolve_path(root, scan["input_path"]),
                    resolve_path(root, app.get("output_dir", "output")))
