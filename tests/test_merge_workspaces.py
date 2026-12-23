import json
import shutil
from dataclasses import replace

import pytest

from flows.merge import combine_workspaces
from flows.modules.config_loader import Settings
from flows.modules.instance_lock import InstanceAlreadyRunning, InstanceLock
from flows.modules.pdf_source import discover
from flows.modules.storage import atomic_jsonl
from test_core import pdf, record


def make_workspace(root, key, names):
    directory = root / key
    directory.mkdir()
    settings = Settings(root, {}, {}, {"source_files": names}, directory, directory / "归类后", key)
    settings.output_dir.mkdir()
    rows = []
    for name in names:
        pdf(directory / name)
    for source in discover(directory, names)[0]:
        row = record()
        row.update(file_id=source["file_id"], transaction_id=source["file_id"] + "-1")
        rows.extend([{"type": "file", "file_id": source["file_id"], "name": source["name"],
                      "bank_name": "示例银行", "status": "done", "page_count": 1},
                     {"type": "page", "file_id": source["file_id"], "page_number": 1, "status": "done"}, row])
    atomic_jsonl(settings.output_dir / "state.jsonl", rows)
    return settings, rows


def test_combine_keeps_reviewed_base_and_imports_other_banks_once(tmp_path):
    base, base_rows = make_workspace(tmp_path, "reviewed", ["工商.pdf"])
    original, original_rows = make_workspace(tmp_path, "original", ["北京.pdf", "交通.pdf"])
    shutil.copyfile(base.input_dir / "工商.pdf", original.input_dir / "工商.pdf")
    original = replace(original, scan={"source_files": ["北京.pdf", "交通.pdf", "工商.pdf"]})
    original_rows.extend(json.loads(json.dumps(base_rows)))
    atomic_jsonl(original.output_dir / "state.jsonl", original_rows)
    tx = base_rows[-1]
    tx.update(objection="已人工质证", objection_revision=3, explanation="已人工说明", explanation_revision=2,
              merged_sources=[{"transaction_id": "second-source", "balance": "10.00"}], revision=7)
    base_rows.append({"type": "event", "action": "review_saved"})
    atomic_jsonl(base.output_dir / "state.jsonl", base_rows)
    before = (base.output_dir / "state.jsonl").read_bytes()
    target = replace(base, input_dir=tmp_path / "all", output_dir=tmp_path / "all" / "归类后",
                     scan={"source_files": ["工商.pdf", "北京.pdf", "交通.pdf"]}, workspace_id="all")
    stats = combine_workspaces(target, base, [original], dry_run=True)
    assert stats == {"files": 3, "active": 3, "objections": 1, "explanations": 1}
    assert not (target.output_dir / "state.jsonl").exists()
    assert combine_workspaces(target, base, [original]) == stats
    saved = [json.loads(line) for line in (target.output_dir / "state.jsonl").read_text(encoding="utf-8").splitlines()]
    assert saved[:len(base_rows)] == base_rows
    assert (base.output_dir / "state.jsonl").read_bytes() == before
    assert len([row for row in saved if row["type"] == "transaction"]) == 3
    for name in target.scan["source_files"]:
        assert (target.input_dir / name).exists()
    with pytest.raises(ValueError, match="已有"):
        combine_workspaces(target, base, [original])


def test_combine_rejects_incomplete_sources_and_busy_base(tmp_path):
    base, rows = make_workspace(tmp_path, "base", ["a.pdf"])
    target = replace(base, input_dir=tmp_path / "target", output_dir=tmp_path / "target" / "归类后")
    lock = InstanceLock(base.output_dir)
    try:
        with pytest.raises(InstanceAlreadyRunning):
            combine_workspaces(target, base, [])
    finally:
        lock.close()
    rows[1]["status"] = "failed"
    atomic_jsonl(base.output_dir / "state.jsonl", rows)
    with pytest.raises(ValueError, match="尚未完成"):
        combine_workspaces(target, base, [])
    assert not (target.output_dir / "state.jsonl").exists()
