"""合并双源流水，或保留人工处理结果汇总多个银行资料库。"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from contextlib import ExitStack
from pathlib import Path
from tempfile import NamedTemporaryFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from flows.modules.config_loader import Settings, load_settings
from flows.modules.deduplication import merge_transactions
from flows.modules.instance_lock import InstanceLock
from flows.modules.pdf_source import discover
from flows.modules.storage import Repository, atomic_jsonl, now
from logging_config import configure_utf8_stdio


def read_source(settings: Settings, name: str) -> tuple[dict, list[dict], list[dict]]:
    files, _ = discover(settings.input_dir, settings.scan.get("source_files"))
    source = next((f for f in files if f["name"] == name), None)
    if source is None:
        raise ValueError(f"来源资料库没有该 PDF：{name}")
    state = settings.output_dir / "state.jsonl"
    rows = [json.loads(line) for line in state.read_text(encoding="utf-8").splitlines() if line.strip()]
    file_id = source["file_id"]
    file = next((r for r in rows if r["type"] == "file" and r["file_id"] == file_id), None)
    if not file or file["status"] != "done":
        raise ValueError(f"PDF 尚未完成识别：{name}")
    pages = [r for r in rows if r["type"] == "page" and r["file_id"] == file_id and r["status"] == "done"]
    if {r["page_number"] for r in pages} != set(range(1, file["page_count"] + 1)):
        raise ValueError(f"缺少已完成的页面：{name}")
    transactions = [r for r in rows if r["type"] == "transaction" and r["file_id"] == file_id]
    if file.get("merged_source") or any(r.get("merged_sources") for r in transactions):
        raise ValueError("请使用原始扫描资料库作为来源")
    ids = {r["transaction_id"] for r in transactions}
    history = [r for r in rows if ((r["type"] == "correction" and r["transaction_id"] in ids)
                                   or (r["type"] == "page_archive" and r["file_id"] == file_id))]
    return source, [{**file, "name": name, "merged_source": True}, *pages, *history], transactions


def copy_source(source: dict, destination: Path) -> None:
    if destination.exists():
        with destination.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != source["file_id"]:
                raise ValueError(f"目标目录已有不同内容的同名 PDF：{destination.name}")
        return
    with NamedTemporaryFile(dir=destination.parent, suffix=".tmp", delete=False) as stream:
        temp = Path(stream.name)
    try:
        shutil.copyfile(source["path"], temp)
        with temp.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != source["file_id"]:
                raise ValueError(f"复制期间原 PDF 内容变化：{source['name']}")
        temp.rename(destination)
    finally:
        temp.unlink(missing_ok=True)


def merge_into_workspace(target: Settings, primary: tuple, secondary: tuple, *, dry_run: bool = False) -> dict:
    sources = [read_source(*primary), read_source(*secondary)]
    if target.output_dir in (primary[0].output_dir, secondary[0].output_dir):
        raise ValueError("质证资料库必须独立于原扫描资料库")
    names = [source["name"] for source, _, _ in sources]
    if len({file["file_id"] for file, _, _ in sources}) != 2 or len({name.casefold() for name in names}) != 2:
        raise ValueError("请选择两份内容及文件名不同的 PDF")
    if set(names) != set(target.scan.get("source_files", [])):
        raise ValueError("目标资料库的 FILES 需明确配置为所选的两份 PDF")
    merged, stats = merge_transactions(sources[0][2], sources[1][2])
    if dry_run:
        return stats
    lock = InstanceLock(target.output_dir)
    try:
        state = target.output_dir / "state.jsonl"
        if state.exists():
            raise ValueError("目标资料库已有流水或质证，请选择新的目标资料库")
        for source, _, _ in sources:
            copy_source(source, target.input_dir / source["name"])
        history = [r for _, rows, _ in sources for r in rows]
        event = {"type": "event", "action": "statements_merged", "at": now(), "statistics": stats,
                 "sources": [{"workspace": profile.workspace_id, "name": name} for profile, name in (primary, secondary)]}
        atomic_jsonl(state, [*history, *merged, event])
        repo = Repository(target.output_dir, int(target.scan.get("transfer_days", 1)), int(target.scan.get("refund_window_days", 31)))
        if repo.export_error:
            raise RuntimeError("合并结果已保存，部分导出暂不可写，可打开质证资料库重新导出")
    finally:
        lock.close()
    return stats


def combine_workspaces(target: Settings, base: Settings, additions: list[Settings], *, dry_run: bool = False) -> dict:
    """以已人工处理的库为准，补入其他库中尚未包含的 PDF，不重新去重交易。"""
    profiles = [base, *additions]
    directories = [profile.output_dir.resolve() for profile in [target, *profiles]]
    if len(set(directories)) != len(directories):
        raise ValueError("汇总目标和各来源必须是不同资料库")
    with ExitStack() as stack:
        for directory in sorted(directories):
            lock = InstanceLock(directory)
            stack.callback(lock.close)
        state = target.output_dir / "state.jsonl"
        if state.exists():
            raise ValueError("目标资料库已有流水或质证，请选择新的目标资料库")
        combined, copies, seen_files = [], [], set()
        for index, profile in enumerate(profiles):
            rows = [json.loads(line) for line in (profile.output_dir / "state.jsonl").read_text(encoding="utf-8").splitlines()
                    if line.strip()]
            files, _ = discover(profile.input_dir, profile.scan.get("source_files"))
            sources = {file["file_id"]: file for file in files}
            records = [row for row in rows if row["type"] == "file"]
            selected = {row["file_id"] for row in records} - seen_files
            for file in records:
                if file["file_id"] not in selected:
                    continue
                source = sources.get(file["file_id"])
                if not source or source["name"] != file["name"]:
                    raise ValueError(f"来源 PDF 缺失或内容变化：{file['name']}")
                pages = {row["page_number"] for row in rows if row["type"] == "page"
                         and row["file_id"] == file["file_id"] and row["status"] == "done"}
                if file["status"] != "done" or pages != set(range(1, file["page_count"] + 1)):
                    raise ValueError(f"PDF 尚未完成识别：{file['name']}")
                copies.append(source)
            if index == 0:
                # 保留基库全部权威记录，包括双源匹配、人工意见、版本及关联决定。
                combined.extend(rows)
            else:
                ids = {row["transaction_id"] for row in rows
                       if row["type"] == "transaction" and row["file_id"] in selected}
                combined.extend(row for row in rows
                                if row.get("file_id") in selected or row.get("transaction_id") in ids)
                available = {row["transaction_id"] for row in combined if row["type"] == "transaction"}
                for row in rows:
                    key = {"decision": "versions", "refund_decision": "fingerprints"}.get(row["type"])
                    if key and row.get(key) and set(row[key]) <= available and set(row[key]) & ids:
                        combined.append(row)
            seen_files.update(selected)
        names = [source["name"] for source in copies]
        if len({name.casefold() for name in names}) != len(names):
            raise ValueError("不同来源存在同名 PDF，请先检查来源")
        if set(names) != set(target.scan.get("source_files", [])):
            raise ValueError("目标资料库的 FILES 需明确配置为汇总后的全部 PDF")
        transactions = [row for row in combined if row["type"] == "transaction"]
        if len({row["transaction_id"] for row in transactions}) != len(transactions):
            raise ValueError("来源存在重复流水标识，无法安全汇总")
        stats = {"files": len(copies), "active": sum(row["review_status"] != "excluded" for row in transactions),
                 "objections": sum(bool(row.get("objection")) for row in transactions),
                 "explanations": sum(bool(row.get("explanation")) for row in transactions)}
        if dry_run:
            return stats
        target.input_dir.mkdir(parents=True, exist_ok=True)
        for source in copies:
            copy_source(source, target.input_dir / source["name"])
        event = {"type": "event", "action": "workspaces_combined", "at": now(), "statistics": stats,
                 "base": base.workspace_id, "sources": [profile.workspace_id for profile in additions]}
        atomic_jsonl(state, [*combined, event])
        repo = Repository(target.output_dir, int(target.scan.get("transfer_days", 1)), int(target.scan.get("refund_window_days", 31)))
        if repo.export_error:
            raise RuntimeError("汇总结果已保存，部分导出暂不可写，可打开质证资料库重新导出")
        return stats


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--primary", nargs=2, metavar=("资料库", "PDF"))
    parser.add_argument("--secondary", nargs=2, metavar=("资料库", "PDF"))
    parser.add_argument("--base", help="保留全部人工处理结果的基库")
    parser.add_argument("--include", action="append", default=[], help="补入尚未包含的 PDF，可多次指定资料库")
    parser.add_argument("--workspace", required=True, help="新质证资料库标识")
    parser.add_argument("--dry-run", action="store_true", help="预览统计")
    args = parser.parse_args()
    configure_utf8_stdio()
    root = Path(__file__).resolve().parents[1]
    try:
        target = load_settings(root, workspace=args.workspace)
        if args.base and args.include and not (args.primary or args.secondary):
            stats = combine_workspaces(target, load_settings(root, workspace=args.base),
                                       [load_settings(root, workspace=key) for key in args.include], dry_run=args.dry_run)
        elif args.primary and args.secondary and not (args.base or args.include):
            primary = (load_settings(root, workspace=args.primary[0]), args.primary[1])
            secondary = (load_settings(root, workspace=args.secondary[0]), args.secondary[1])
            stats = merge_into_workspace(target, primary, secondary, dry_run=args.dry_run)
        else:
            raise ValueError("请选择 --base 与 --include 汇总多银行，或 --primary 与 --secondary 合并双源流水")
    except (ValueError, OSError, RuntimeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(json.dumps(stats, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
