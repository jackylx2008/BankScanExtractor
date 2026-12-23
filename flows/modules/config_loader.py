"""集中加载环境、应用配置与跨平台路径。"""
from __future__ import annotations

import os
import json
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
class Workspace:
    key: str
    name: str
    input_dir: Path
    output_dir: Path
    source_files: tuple[str, ...] = ()


@dataclass(frozen=True)
class Settings:
    root: Path
    env: dict[str, str]
    app: dict
    scan: dict
    input_dir: Path
    output_dir: Path
    workspace_id: str = "default"
    workspace_name: str = "默认资料库"
    workspaces: tuple[Workspace, ...] = ()


def load_settings(root: Path, environ: dict[str, str] | None = None, *, workspace: str | None = None) -> Settings:
    env: dict[str, str] = {}
    for name in ("common.env", "pdf.env"):
        env.update({k: v for k, v in dotenv_values(root / name, interpolate=False).items() if v is not None})
    env.update(dict(os.environ) if environ is None else environ)
    suffix = {"Windows": "WINDOWS", "Darwin": "MACOS", "Linux": "LINUX"}.get(platform.system(), "LINUX")
    env.setdefault("CLOUDSTATION_ROOT", env.get(f"CLOUDSTATION_ROOT_{suffix}", ""))
    env = {k: expand(v, env) for k, v in env.items()}
    if not env.get("CLOUDSTATION_ROOT"):
        raise ValueError("请在 common.env 配置 CLOUDSTATION_ROOT 或当前平台根目录")
    workspaces = []
    selected = None
    if env.get("PDF_WORKSPACES", "").strip():
        keys = [part.strip() for part in env["PDF_WORKSPACES"].split(",")]
        if len(set(keys)) != len(keys) or any(not re.fullmatch(r"[a-z][a-z0-9_]{0,31}", key) for key in keys):
            raise ValueError("PDF_WORKSPACES 需为不重复的小写英文标识，以逗号分隔")
        subdir = env.get("PDF_OUTPUT_SUBDIR", "归类后").strip()
        if not subdir or subdir in (".", "..") or any(c in subdir for c in '/\\:'):
            raise ValueError("PDF_OUTPUT_SUBDIR 必须为输入目录下的一个文件夹名")
        for key in keys:
            prefix = f"PDF_{key.upper()}_"
            path = env.get(prefix + "PATH", "").strip()
            if not path:
                raise ValueError(f"请在 pdf.env 设置 {prefix}PATH")
            source = resolve_path(root, path)
            source_files = (source.name,) if source.suffix.lower() == ".pdf" else ()
            directory = source.parent if source_files else source
            if env.get(prefix + "FILES"):
                try:
                    names = json.loads(env[prefix + "FILES"])
                except ValueError as exc:
                    raise ValueError(f"{prefix}FILES 需为 PDF 文件名的 JSON 数组") from exc
                if (source_files or not isinstance(names, list) or not names
                        or any(not isinstance(name, str) or Path(name).suffix.lower() != ".pdf"
                               or any(c in name for c in '/\\:') for name in names)
                        or len({name.casefold() for name in names}) != len(names)):
                    raise ValueError(f"{prefix}FILES 需为目录下不重复的 PDF 文件名")
                source_files = tuple(names)
            output = (directory / subdir).resolve()
            if output.parent != directory:
                raise ValueError("资料库输出目录必须位于对应输入目录内")
            workspaces.append(Workspace(key, env.get(prefix + "NAME", key).strip() or key, directory, output, source_files))
        if len({w.input_dir for w in workspaces}) != len(workspaces):
            raise ValueError("不同资料库不能使用相同的 PDF 输入目录")
        for item in workspaces:
            if any(other.key != item.key and (other.input_dir == item.output_dir or item.output_dir in other.input_dir.parents)
                   for other in workspaces):
                raise ValueError("另一个资料库的输入目录不能位于本资料库的归类结果目录中")
        choice = workspace or env.get("PDF_DEFAULT_WORKSPACE", keys[0])
        selected = next((w for w in workspaces if w.key == choice), None)
        if selected is None:
            raise ValueError("资料库不存在，请检查 --workspace 和 PDF_DEFAULT_WORKSPACE")
        env["TARGET_PDF_PATH"] = str(selected.input_dir)
        env["OUTPUT_DIR"] = str(selected.output_dir)
    elif workspace not in (None, "default"):
        raise ValueError("请先在 pdf.env 配置 PDF_WORKSPACES 和对应路径")
    data = yaml.safe_load(expand((root / "config.yaml").read_text(encoding="utf-8"), env))
    app, scan = data["app"], data["flows"]["scan"]
    if not scan.get("input_path"):
        raise ValueError("请在 pdf.env 设置 TARGET_PDF_PATH")
    for key in ("LLAMACPP_STDOUT_LOG_PATH", "LLAMACPP_STDERR_LOG_PATH"):
        value = env.get(key, "")
        if value.startswith(("log/", "log\\")):
            env[key] = "logs/" + value[4:]
    input_dir = selected.input_dir if selected else resolve_path(root, scan["input_path"])
    output_dir = selected.output_dir if selected else resolve_path(root, app.get("output_dir", "output"))
    scan["input_path"], app["output_dir"] = str(input_dir), str(output_dir)
    if selected:
        scan["source_files"] = list(selected.source_files)
    return Settings(root, env, app, scan, input_dir, output_dir,
                    selected.key if selected else "default", selected.name if selected else "默认资料库", tuple(workspaces))
