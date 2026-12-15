"""严格筛选文件、计算内容指纹、渲染扫描页。"""
from __future__ import annotations

import hashlib
import re
from datetime import date
from pathlib import Path

import pymupdf

NAME_RE = re.compile(r"^(202\d-\d{2}-\d{2})_被告发来银行流水_(.+银行)\.pdf$")


def discover(directory: Path, source_files: list[str] | tuple[str, ...] | None = None) -> tuple[list[dict], list[str]]:
    if not directory.is_dir():
        raise ValueError("目标 PDF 目录不存在，请检查 pdf.env 的 TARGET_PDF_PATH")
    files, ignored = [], []
    if source_files:
        if (not isinstance(source_files, (list, tuple))
                or any(not isinstance(name, str) or not name or any(c in name for c in '/\\')
                       or Path(name).suffix.lower() != ".pdf" for name in source_files)
                or len(set(source_files)) != len(source_files)):
            raise ValueError("指定 PDF 必须为当前输入目录中的独立文件名")
        paths = [directory / name for name in source_files]
        if any(not path.is_file() for path in paths):
            raise ValueError("指定的 PDF 不存在，请检查 pdf.env 中的资料库路径")
    else:
        paths = sorted(directory.iterdir())
    for path in paths:
        if not path.is_file() or path.suffix.lower() != ".pdf":
            continue
        match = NAME_RE.fullmatch(path.name)
        try:
            valid = match is not None and date.fromisoformat(match[1]) is not None
        except ValueError:
            valid = False
        if not valid and not source_files:
            ignored.append(path.name)
            continue
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        bank = match[2] if valid else ""
        if not bank:
            bank_match = re.search(r"_([^_]+银行)(?:流水)?\.pdf$", path.name, re.IGNORECASE)
            bank = bank_match[1] if bank_match else ""
        files.append({"file_id": digest, "name": path.name, "bank_name": bank,
                      "size": path.stat().st_size, "path": path})
    return files, ignored


def page_count(path: Path) -> int:
    with pymupdf.open(path) as doc:
        if doc.needs_pass:
            raise ValueError("PDF 已加密，当前仅支持无密码扫描件")
        return len(doc)


def preview_rotation(path: Path, page_number: int) -> int:
    """核对窗口优先横向阅读；PDF 已有的旋转元数据由渲染器处理。"""
    with pymupdf.open(path) as doc:
        rect = doc[page_number - 1].rect
        return 90 if rect.height > rect.width else 0


def render_page(path: Path, page_number: int, dpi: int = 180, max_side: int = 3200, rotation: int = 0) -> bytes:
    if rotation not in (0, 90, 180, 270):
        raise ValueError("旋转角度应为 0、90、180 或 270")
    with pymupdf.open(path) as doc:
        page = doc[page_number - 1]
        scale = min(dpi / 72, max_side / max(page.rect.width, page.rect.height))
        return page.get_pixmap(matrix=pymupdf.Matrix(scale, scale).prerotate(rotation), alpha=False).tobytes("png")
