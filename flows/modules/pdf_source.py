"""严格筛选文件、计算内容指纹、渲染扫描页。"""
from __future__ import annotations

import hashlib
import re
from datetime import date
from pathlib import Path

import pymupdf

NAME_RE = re.compile(r"^(202\d-\d{2}-\d{2})_被告发来银行流水_(.+银行)\.pdf$")


def discover(directory: Path) -> tuple[list[dict], list[str]]:
    if not directory.is_dir():
        raise ValueError("目标 PDF 目录不存在，请检查 pdf.env 的 TARGET_PDF_PATH")
    files, ignored = [], []
    for path in sorted(directory.iterdir()):
        if not path.is_file() or path.suffix.lower() != ".pdf":
            continue
        match = NAME_RE.fullmatch(path.name)
        try:
            valid = match is not None and date.fromisoformat(match[1]) is not None
        except ValueError:
            valid = False
        if not valid:
            ignored.append(path.name)
            continue
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        files.append({"file_id": digest, "name": path.name, "bank_name": match[2],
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
