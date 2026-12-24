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


REGISTRY_NAME = "workspaces.json"


def valid_workspace_key(key) -> bool:
    return isinstance(key, str) and bool(re.fullmatch(r"[a-z][a-z0-9_]{0,31}", key))


def valid_pdf_names(names) -> bool:
    return (isinstance(names, (list, tuple))
            and all(isinstance(name, str) and Path(name).suffix.lower() == ".pdf"
                    and not any(c in name for c in '/\\:\x00') for name in names)
            and len({name.casefold() for name in names}) == len(names))


def validate_workspaces(workspaces: list[Workspace] | tuple[Workspace, ...]):
    if len({w.key for w in workspaces}) != len(workspaces):
        raise ValueError("资料库标识不能重复")
    if len({w.input_dir for w in workspaces}) != len(workspaces):
        raise ValueError("不同资料库不能使用相同的 PDF 输入目录")
    if len({w.output_dir for w in workspaces}) != len(workspaces):
        raise ValueError("不同资料库不能使用相同的结果目录")
    for item in workspaces:
        if item.output_dir == item.input_dir or item.output_dir in item.input_dir.parents:
            raise ValueError("结果目录不能是输入目录或其上级目录")
        if any(other.key != item.key and
               (other.input_dir == item.output_dir or item.output_dir in other.input_dir.parents
                or item.output_dir in other.output_dir.parents)
               for other in workspaces):
            raise ValueError("另一个资料库不能位于本资料库的归类结果目录中")


def output_subdir(value: str) -> str:
    subdir = value.strip()
    if not subdir or subdir in (".", "..") or any(c in subdir for c in '/\\:\x00'):
        raise ValueError("结果子目录必须为输入目录下的一个文件夹名")
    return subdir


def read_registry(root: Path, env: dict[str, str]) -> tuple[list[Workspace], str | None, str]:
    """读取已迁移的登记表；损坏时拒绝回退到旧配置，避免误打开旧库。"""
    try:
        raw = json.loads((root / REGISTRY_NAME).read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or raw.get("version") != 1 or not isinstance(raw.get("workspaces"), list):
            raise ValueError("资料库登记表格式或版本不正确")
        subdir = output_subdir(raw.get("output_subdir", "归类后"))
        workspaces = []
        for row in raw["workspaces"]:
            key, name, source, output, files = (row[k] for k in ("id", "name", "input_dir", "output_dir", "source_files"))
            if (not valid_workspace_key(key) or not isinstance(name, str) or not name.strip()
                    or not isinstance(source, str) or not source.strip() or not isinstance(output, str) or not output.strip()
                    or not valid_pdf_names(files)):
                raise ValueError("资料库登记项无效")
            paths = [expand(value, env) for value in (source, output)]
            if any(not value.strip() for value in paths):
                raise ValueError("资料库路径为空")
            workspaces.append(Workspace(key, name, *(resolve_path(root, path) for path in paths), tuple(files)))
        validate_workspaces(workspaces)
        default = raw.get("default_workspace")
        if (workspaces and default not in {w.key for w in workspaces}) or (not workspaces and default is not None):
            raise ValueError("默认资料库无效")
        return workspaces, default, subdir
    except (TypeError, KeyError, ValueError, AttributeError) as exc:
        raise ValueError(f"{REGISTRY_NAME} 无效：{exc}") from exc


def load_environment(root: Path, environ: dict[str, str] | None = None) -> tuple[dict[str, str], dict[str, str]]:
    env: dict[str, str] = {}
    for name in ("common.env", "pdf.env"):
        env.update({k: v for k, v in dotenv_values(root / name, interpolate=False).items() if v is not None})
    overrides = dict(os.environ) if environ is None else environ
    env.update(overrides)
    suffix = {"Windows": "WINDOWS", "Darwin": "MACOS", "Linux": "LINUX"}.get(platform.system(), "LINUX")
    env.setdefault("CLOUDSTATION_ROOT", env.get(f"CLOUDSTATION_ROOT_{suffix}", ""))
    env = {k: expand(v, env) for k, v in env.items()}
    if not env.get("CLOUDSTATION_ROOT"):
        raise ValueError("请在 common.env 配置 CLOUDSTATION_ROOT 或当前平台根目录")
    return env, overrides


def load_settings(root: Path, environ: dict[str, str] | None = None, *, workspace: str | None = None,
                  allow_empty: bool = False) -> Settings:
    env, overrides = load_environment(root, environ)
    workspaces = []
    selected = None
    managed = (root / REGISTRY_NAME).exists() and not any(k in overrides for k in ("PDF_WORKSPACES", "TARGET_PDF_PATH"))
    if managed:
        workspaces, default, subdir = read_registry(root, env)
        env["PDF_OUTPUT_SUBDIR"] = subdir
        env["PDF_DEFAULT_WORKSPACE"] = default or ""
        choice = workspace or default
        selected = next((w for w in workspaces if w.key == choice), None)
        if selected is None and (choice is not None or not allow_empty):
            raise ValueError("资料库不存在或尚未创建，请通过桌面启动器管理工作空间")
    elif env.get("PDF_WORKSPACES", "").strip():
        keys = [part.strip() for part in env["PDF_WORKSPACES"].split(",")]
        if len(set(keys)) != len(keys) or any(not re.fullmatch(r"[a-z][a-z0-9_]{0,31}", key) for key in keys):
            raise ValueError("PDF_WORKSPACES 需为不重复的小写英文标识，以逗号分隔")
        subdir = output_subdir(env.get("PDF_OUTPUT_SUBDIR", "归类后"))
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
                if source_files or not names or not valid_pdf_names(names):
                    raise ValueError(f"{prefix}FILES 需为目录下不重复的 PDF 文件名")
                source_files = tuple(names)
            output = (directory / subdir).resolve()
            if output.parent != directory:
                raise ValueError("资料库输出目录必须位于对应输入目录内")
            workspaces.append(Workspace(key, env.get(prefix + "NAME", key).strip() or key, directory, output, source_files))
        validate_workspaces(workspaces)
        choice = workspace or env.get("PDF_DEFAULT_WORKSPACE", keys[0])
        selected = next((w for w in workspaces if w.key == choice), None)
        if selected is None:
            raise ValueError("资料库不存在，请检查 --workspace 和 PDF_DEFAULT_WORKSPACE")
    elif workspace not in (None, "default"):
        raise ValueError("请先在 pdf.env 配置 PDF_WORKSPACES 和对应路径")
    if selected:
        env["TARGET_PDF_PATH"] = str(selected.input_dir)
        env["OUTPUT_DIR"] = str(selected.output_dir)
    elif managed:
        # An intentionally empty registry must not resurrect the old PDF_ENV entry.
        env["TARGET_PDF_PATH"] = ""
        env["OUTPUT_DIR"] = "output"
    # Selected paths are assigned below; do not interpolate arbitrary user-chosen
    # directory names into YAML syntax (e.g. a folder containing ' # ' or ': ').
    yaml_env = {**env, "TARGET_PDF_PATH": "workspace-input", "OUTPUT_DIR": "workspace-output"} if selected else env
    data = yaml.safe_load(expand((root / "config.yaml").read_text(encoding="utf-8"), yaml_env))
    app, scan = data["app"], data["flows"]["scan"]
    empty = not selected and not scan.get("input_path")
    if empty and not allow_empty:
        raise ValueError("请在 pdf.env 设置 TARGET_PDF_PATH")
    for key in ("LLAMACPP_STDOUT_LOG_PATH", "LLAMACPP_STDERR_LOG_PATH"):
        value = env.get(key, "")
        if value.startswith(("log/", "log\\")):
            env[key] = "logs/" + value[4:]
    input_dir = selected.input_dir if selected else (root.resolve() if empty else resolve_path(root, scan["input_path"]))
    output_dir = selected.output_dir if selected else resolve_path(root, app.get("output_dir", "output"))
    scan["input_path"], app["output_dir"] = str(input_dir), str(output_dir)
    if selected:
        scan["source_files"] = list(selected.source_files)
    return Settings(root, env, app, scan, input_dir, output_dir,
                    selected.key if selected else "" if empty else "default",
                    selected.name if selected else "" if empty else "默认资料库", tuple(workspaces))
