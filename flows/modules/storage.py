"""原子 JSONL 快照与可重建导出；所有写入共用一把锁。"""
from __future__ import annotations

import copy
import json
import os
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from flows.modules.transactions import FIELDS, NORMALIZATION_VERSION, bank_identity, derive, normalize
from flows.modules.transfers import find_transfers
from logging_config import get_logger

logger = get_logger(__name__)


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def atomic_jsonl(path: Path, rows: list[dict]) -> None:
    temp = path.with_suffix(path.suffix + ".tmp")
    try:
        with temp.open("w", encoding="utf-8", newline="\n") as stream:
            for row in rows:
                stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        if path.exists() and path.read_bytes() == temp.read_bytes():
            return
        # Windows 上云盘/杀毒扫描可能短暂占用目标文件；保留原子替换，有限重试。
        for attempt in range(7):
            try:
                os.replace(temp, path)
                break
            except PermissionError:
                if attempt == 6:
                    raise
                time.sleep(.05 * 2 ** attempt)
    finally:
        temp.unlink(missing_ok=True)


class Repository:
    def __init__(self, directory: Path, transfer_days: int = 1):
        directory.mkdir(parents=True, exist_ok=True)
        self.directory = directory
        self.lock = threading.RLock()
        self.transfer_days = transfer_days
        self.rows = []
        self.export_error = False
        path = directory / "state.jsonl"
        if path.exists():
            # 不静默跳过损坏行，否则下一次保存将永久丢失数据。
            self.rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        with self.lock:
            self._migrate_bank_identity()
            self._export()

    def _migrate_bank_identity(self) -> None:
        files = {r["file_id"]: r for r in self.rows if r["type"] == "file"}
        changed = []
        count = 0
        for row in self.rows:
            if (row["type"] == "transaction" and row.get("normalization_version") != NORMALIZATION_VERSION
                    and row["revision"] == 0 and row["review_status"] == "pending" and not row.get("raw_record", {}).get("manual_entry")
                    and row["file_id"] in files):
                name, warnings = bank_identity(row["raw_record"].get("bank_name", ""), files[row["file_id"]]["bank_name"])
                row = derive({**row, "bank_name": name, "normalization_version": NORMALIZATION_VERSION,
                              "recognition_warnings": list(row.get("recognition_warnings", [])) + warnings})
                count += 1
            changed.append(row)
        if count:
            self._commit(changed + [{"type": "event", "at": now(), "action": "bank_identity_normalized", "count": count}])

    def of_type(self, kind: str) -> list[dict]:
        with self.lock:
            return copy.deepcopy([row for row in self.rows if row["type"] == kind])

    def _commit(self, rows: list[dict]) -> None:
        atomic_jsonl(self.directory / "state.jsonl", rows)
        self.rows = rows
        self._export()

    def _links(self) -> list[dict]:
        rows = [r for r in self.rows if r["type"] == "transaction" and r["review_status"] != "excluded"]
        decisions = {r["link_id"]: r for r in self.rows if r["type"] == "decision"}
        links = find_transfers(rows, self.transfer_days)
        confirmed = set()
        for link in links:
            decision = decisions.get(link["link_id"])
            versions = {r["transaction_id"]: r["revision"] for r in rows
                        if r["transaction_id"] in (link["outflow_id"], link["inflow_id"])}
            if decision and decision["versions"] == versions:
                link["status"] = decision["status"]
            if link["status"] == "confirmed":
                confirmed.update((link["outflow_id"], link["inflow_id"]))
        for link in links:
            if link["status"] in ("matched", "candidate") and confirmed & {link["outflow_id"], link["inflow_id"]}:
                link["status"] = "superseded"
        return links

    def links(self) -> list[dict]:
        with self.lock:
            return copy.deepcopy(self._links())

    def _export(self, strict: bool = False) -> None:
        self.export_error = False
        exports = {}
        for kind, filename in (("transaction", "transactions"), ("file", "processing"),
                               ("page", "pages"), ("correction", "corrections"), ("event", "events"),
                               ("page_archive", "recognition_history")):
            exports[filename] = [r for r in self.rows if r["type"] == kind
                                 and (kind != "transaction" or r["review_status"] != "excluded")]
        exports["transfer_links"] = self._links()
        for filename, rows in exports.items():
            try:
                atomic_jsonl(self.directory / f"{filename}.jsonl", rows)
            except OSError:
                self.export_error = True
                logger.warning("权威数据库已保存，%s 导出暂不可写；下载或下次启动时重建", filename)
                if strict:
                    raise

    def upsert(self, record: dict, key: str) -> None:
        with self.lock:
            rows = [r for r in self.rows if not (r["type"] == record["type"] and r[key] == record[key])]
            self._commit(rows + [copy.deepcopy(record)])

    def event(self, **data) -> None:
        with self.lock:
            self._commit(self.rows + [{"type": "event", "at": now(), **data}])

    def save_page(self, file_id: str, number: int, transactions: list[dict], **metadata) -> None:
        with self.lock:
            old_page = next((r for r in self.rows if r["type"] == "page" and r["file_id"] == file_id
                             and r["page_number"] == number and r["status"] == "done"), None)
            old_rows = [r for r in self.rows if r["type"] == "transaction" and r["file_id"] == file_id and r["page_number"] == number]
            archive = []
            if old_page:
                protected = any(r["revision"] > 0 or r["review_status"] != "pending" or r.get("raw_record", {}).get("manual_entry") for r in old_rows)
                if old_page.get("recognition_version", 0) == metadata.get("recognition_version", 0) or protected:
                    raise ValueError("已完成页不可覆盖，请保留人工核对结果")
                archive = [{"type": "page_archive", "file_id": file_id, "page_number": number, "at": now(),
                            "reason": "recognition_version_upgrade", "page": old_page, "transactions": old_rows}]
            rows = [r for r in self.rows if not (r["type"] in ("page", "transaction")
                    and r["file_id"] == file_id and r["page_number"] == number)]
            page = {"type": "page", "page_id": f"{file_id}:{number}", "file_id": file_id,
                    "page_number": number, "at": now(), **metadata}
            self._commit(rows + transactions + [page] + archive)

    def edit(self, transaction_id: str, changes: dict, revision: int, verified: bool) -> dict:
        if set(changes) - set(FIELDS):
            raise ValueError("包含不允许修改的字段")
        with self.lock:
            old = next((r for r in self.rows if r["type"] == "transaction" and r["transaction_id"] == transaction_id), None)
            if old is None:
                raise KeyError("流水不存在")
            if old["revision"] != revision:
                raise ValueError("记录已在其他窗口修改，请刷新后重试")
            updated = derive({**old, **changes}, strict=True)
            if verified and updated["validation_warnings"]:
                raise ValueError("关键字段仍不完整或无效，请先修正或仅保存修改")
            updated.update(review_status="verified" if verified else "pending", revision=revision + 1, updated_at=now())
            audit = {"type": "correction", "transaction_id": transaction_id, "at": now(),
                     "before": {k: old.get(k) for k in (*FIELDS, "review_status")},
                     "after": {k: updated.get(k) for k in (*FIELDS, "review_status")}, "revision": revision + 1}
            self._commit([updated if r is old else r for r in self.rows] + [audit])
            return copy.deepcopy(updated)

    def add_manual(self, file: dict, page_number: int) -> dict:
        with self.lock:
            if not any(r["type"] == "page" and r["file_id"] == file["file_id"] and r["page_number"] == page_number
                       and r["status"] == "done" for r in self.rows):
                raise ValueError("请先完成本页识别，再手工补录，以免重试覆盖人工数据")
            index = max((r["row_index"] for r in self.rows if r["type"] == "transaction"
                         and r["file_id"] == file["file_id"] and r["page_number"] == page_number), default=0) + 1
            row = normalize({"confidence": 1, "manual_entry": True}, file, page_number, index, .85)
            row["transaction_id"] = uuid.uuid4().hex[:24]
            audit = {"type": "correction", "transaction_id": row["transaction_id"], "at": now(), "before": {},
                     "after": {k: row.get(k) for k in (*FIELDS, "review_status")}, "revision": 0, "action": "manual_add"}
            self._commit(self.rows + [row, audit])
            return copy.deepcopy(row)

    def exclude(self, transaction_id: str, revision: int, excluded: bool) -> dict:
        with self.lock:
            old = next((r for r in self.rows if r["type"] == "transaction" and r["transaction_id"] == transaction_id), None)
            if not old:
                raise KeyError("流水不存在")
            if old["revision"] != revision:
                raise ValueError("记录已在其他窗口修改，请刷新后重试")
            updated = {**old, "review_status": "excluded" if excluded else "pending", "revision": revision + 1, "updated_at": now()}
            audit = {"type": "correction", "transaction_id": transaction_id, "at": now(),
                     "before": {k: old.get(k) for k in (*FIELDS, "review_status")},
                     "after": {k: updated.get(k) for k in (*FIELDS, "review_status")}, "revision": revision + 1}
            self._commit([updated if r is old else r for r in self.rows] + [audit])
            return copy.deepcopy(updated)

    def decide_link(self, link_id: str, status: str) -> None:
        if status not in ("confirmed", "rejected", "candidate"):
            raise ValueError("无效的关联状态")
        with self.lock:
            links = self._links()
            link = next((r for r in links if r["link_id"] == link_id), None)
            if not link:
                raise KeyError("关联已失效，请刷新")
            ids = {link["outflow_id"], link["inflow_id"]}
            conflict = any(r["status"] == "confirmed" and r["link_id"] != link_id
                           and ids & {r["outflow_id"], r["inflow_id"]} for r in links)
            if status == "confirmed" and conflict:
                raise ValueError("其中一笔流水已有已确认的关联")
            versions = {r["transaction_id"]: r["revision"] for r in self.rows
                        if r["type"] == "transaction" and r["transaction_id"] in ids}
            self.upsert({"type": "decision", "link_id": link_id, "status": status, "versions": versions, "at": now()}, "link_id")
