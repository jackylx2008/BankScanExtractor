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

from flows.modules.transactions import BANK_IDENTITY_WARNINGS, FIELDS, NORMALIZATION_VERSION, bank_identity, derive, normalize
from flows.modules.transfers import find_transfers
from flows.modules.refunds import annotate, find_refunds
from logging_config import get_logger

logger = get_logger(__name__)


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def atomic_jsonl(path: Path, rows: list[dict]) -> None:
    _atomic_write(path, (json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n" for row in rows))


def atomic_json(path: Path, data: dict) -> None:
    text = json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
    if not path.exists() or path.read_bytes() != text.encode("utf-8"):
        _atomic_write(path, [text])


def _atomic_write(path: Path, lines) -> None:
    temp = path.with_suffix(path.suffix + ".tmp")
    try:
        with temp.open("w", encoding="utf-8", newline="\n") as stream:
            stream.writelines(lines)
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
    def __init__(self, directory: Path, transfer_days: int = 1, refund_days: int = 31):
        directory.mkdir(parents=True, exist_ok=True)
        self.directory = directory
        self.lock = threading.RLock()
        self.transfer_days = transfer_days
        self.refund_days = refund_days
        self.rows = []
        self.export_error = False
        path = directory / "state.jsonl"
        if path.exists():
            # 不静默跳过损坏行，否则下一次保存将永久丢失数据。
            self.rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        with self.lock:
            self._migrate_detail_fields()
            self._migrate_bank_identity()
            self._export()

    def _migrate_detail_fields(self) -> None:
        changed = False
        rows = []
        defaults = {"transaction_location": "", "explanation": "", "explanation_revision": 0}
        for row in self.rows:
            if row["type"] == "transaction" and any(key not in row for key in defaults):
                values = dict(defaults)
                raw = row.get("raw_record", {})
                values["transaction_location"] = str(raw.get("transaction_location") or raw.get("交易场所") or "").strip()
                row = {**values, **row}
                changed = True
            rows.append(row)
        if changed:
            self._commit(rows)

    def _migrate_bank_identity(self) -> None:
        files = {r["file_id"]: r for r in self.rows if r["type"] == "file"}
        manually_classified = {r["transaction_id"] for r in self.rows
                               if r["type"] == "correction" and r.get("before", {}).get("bank_name")
                               != r.get("after", {}).get("bank_name")}
        changed = []
        audits = []
        count = 0
        for row in self.rows:
            if (row["type"] == "transaction" and row.get("normalization_version") != NORMALIZATION_VERSION
                    and row["file_id"] in files):
                raw = row.get("raw_record", {})
                parsed = raw.get("bank_name", "")
                file_bank = files[row["file_id"]]["bank_name"]
                name, warnings = bank_identity(parsed, file_bank, row.get("card_number", ""))
                old_name, _ = bank_identity(parsed, file_bank)
                can_normalize = row["revision"] == 0 and row["review_status"] == "pending"
                prefix_override = "bank_name_from_card" in warnings and row["bank_name"] == old_name
                if (can_normalize or prefix_override) and row["transaction_id"] not in manually_classified and not raw.get("manual_entry"):
                    if row["bank_name"] != name:
                        audits.append({"type": "correction", "action": "bank_identity_normalized", "transaction_id": row["transaction_id"],
                                       "at": now(), "before": {"bank_name": row["bank_name"]}, "after": {"bank_name": name},
                                       "revision": row["revision"]})
                    existing_warnings = [w for w in row.get("recognition_warnings", []) if w not in BANK_IDENTITY_WARNINGS]
                    row = derive({**row, "bank_name": name, "normalization_version": NORMALIZATION_VERSION,
                                  "recognition_warnings": existing_warnings + warnings})
                    count += 1
            changed.append(row)
        if count:
            self._commit(changed + audits + [{"type": "event", "at": now(), "action": "bank_identity_normalized", "count": count}])

    def of_type(self, kind: str) -> list[dict]:
        with self.lock:
            return copy.deepcopy([row for row in self.rows if row["type"] == kind])

    def reviewed_file_ids(self) -> set[str]:
        """整份核对的历史文件，或已识别且所有流水均已核对、排除的文件。"""
        with self.lock:
            confirmed = {r["file_id"] for r in self.rows if r["type"] == "file_review" and r["human_reviewed"]}
            done = {r["file_id"] for r in self.rows if r["type"] == "file" and r["status"] == "done"}
            reviewed, pending = set(), set()
            for row in self.rows:
                if row["type"] == "transaction":
                    target = reviewed if row["review_status"] in ("verified", "excluded") else pending
                    target.add(row["file_id"])
            return confirmed | ((done & reviewed) - pending)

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

    def refunds(self) -> dict:
        with self.lock:
            return find_refunds(self.of_type("transaction"), self.of_type("refund_decision"), self.refund_days)

    def export_rows(self, ids: list[str]) -> list[dict]:
        """按所选顺序读取有效流水，沿用全库退款关系，不写回归类文件。"""
        with self.lock:
            eligible = {r["transaction_id"]: r for r in self.of_type("transaction") if r["review_status"] != "excluded"}
            if any(key not in eligible for key in ids):
                raise ValueError("流水已变化，请刷新页面后重新选择")
            return annotate([eligible[key] for key in ids], self.refunds())

    def reviewed_transactions(self) -> list[dict]:
        with self.lock:
            return annotate(self.of_type("transaction"), self.refunds(), include_candidates=True)

    def decide_refund(self, refund_id: str, status: str, fingerprints: dict) -> None:
        if status not in ("confirmed", "rejected", "candidate"):
            raise ValueError("无效的退款核对状态")
        with self.lock:
            result = self.refunds()
            choices = result["links"] + result["candidates"]
            pair = next((p for p in choices if p["refund_id"] == refund_id), None)
            if not pair or pair["fingerprints"] != fingerprints:
                raise ValueError("流水已修改或候选已失效，请刷新并重新核对")
            ids = set(pair["outflow_ids"] + pair["inflow_ids"])
            if status == "confirmed" and any(p["refund_id"] != refund_id and ids.intersection(p["outflow_ids"] + p["inflow_ids"]) for p in result["links"]):
                raise ValueError("其中一笔已有关联退款，请先排除原关联")
            record = {"type": "refund_decision", "refund_id": refund_id, "status": status,
                      "fingerprints": fingerprints, "at": now(), "pair_type": pair["pair_type"]}
            # 保留每次人工决定的事件，最新决定单独覆盖；候选本身不写入权威库。
            rows = [r for r in self.rows if not (r["type"] == "refund_decision" and r["refund_id"] == refund_id)]
            event = {"type": "event", "action": "refund_reviewed", "at": now(), "refund_id": refund_id,
                     "status": status, "pair_type": pair["pair_type"], "fingerprints": fingerprints}
            self._commit(rows + [record, event])

    def _export(self, strict: bool = False) -> None:
        self.export_error = False
        exports = {}
        for kind, filename in (("transaction", "transactions"), ("file", "processing"),
                               ("page", "pages"), ("correction", "corrections"), ("event", "events"),
                               ("page_archive", "recognition_history")):
            exports[filename] = [r for r in self.rows if r["type"] == kind
                                 and (kind != "transaction" or r["review_status"] != "excluded")]
        exports["transfer_links"] = self._links()
        refunds = self.refunds()
        exports["transactions"] = annotate(exports["transactions"], refunds)
        exports["refund_links"] = refunds["links"]
        exports["refund_candidates"] = refunds["candidates"]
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
                protected = any(r["revision"] > 0 or r["review_status"] != "pending" or r.get("objection_revision", 0) > 0 or r.get("explanation_revision", 0) > 0 or r.get("raw_record", {}).get("manual_entry") for r in old_rows)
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

    def edit_objection(self, transaction_id: str, text: str, revision: int) -> dict:
        return self.edit_objections([{"transaction_id": transaction_id, "text": text, "revision": revision}])[0]

    def edit_objections(self, records: list[dict]) -> list[dict]:
        """全部校验后一次覆盖质证／说明，财务版本及已确认关联保持有效。"""
        if not isinstance(records, list) or not records or len(records) > 1000:
            raise ValueError("请提供 1 到 1000 条质证内容")
        with self.lock:
            indexed = {r["transaction_id"]: r for r in self.rows if r["type"] == "transaction"}
            updates, audits, saved = {}, [], []
            seen = set()
            for item in records:
                if not isinstance(item, dict) or not isinstance(item.get("transaction_id"), str):
                    raise ValueError("质证记录格式错误")
                key, text, revision = item["transaction_id"], item.get("text"), item.get("revision")
                field = item.get("field", "objection")
                if field not in ("objection", "explanation"):
                    raise ValueError("文字字段无效")
                label = "说明" if field == "explanation" else "质证"
                version_key = field + "_revision"
                update_key = (key, field)
                if not isinstance(text, str) or len(text) > 10000:
                    raise ValueError(f"{label}内容需为不超过 10000 字的文字")
                if update_key in seen:
                    raise ValueError("质证记录重复")
                old = updates.get(key) or indexed.get(key)
                if old is None:
                    raise KeyError("流水不存在")
                if type(revision) is not int or old.get(version_key, 0) != revision:
                    raise ValueError(f"{label}已在其他窗口修改，请刷新后重新核对；本批未保存")
                stamp = now()
                updated = {**old, field: text, version_key: revision + 1, field + "_updated_at": stamp}
                updates[key] = updated
                seen.add(update_key)
                fields = (*FIELDS, "review_status", "objection", "explanation")
                audits.append({"type": "correction", "action": field + "_edit", "transaction_id": key,
                               "at": stamp, "before": {k: old.get(k) for k in fields},
                               "after": {k: updated.get(k) for k in fields}, "revision": revision + 1})
                saved.append({"transaction_id": key, "field": field, "text": text, "revision": revision + 1, "updated_at": stamp})
            self._commit([updates.get(r["transaction_id"], r) if r["type"] == "transaction" else r for r in self.rows] + audits)
            return saved

    def verify_selected(self, records: list[dict]) -> int:
        if not isinstance(records, list) or not records or len(records) > 1000:
            raise ValueError("请勾选 1 到 1000 条记录")
        with self.lock:
            indexed = {r["transaction_id"]: r for r in self.rows if r["type"] == "transaction"}
            updates, audits = {}, []
            for item in records:
                if not isinstance(item, dict) or item.get("transaction_id") not in indexed:
                    raise ValueError("选中记录不存在，请刷新")
                key = item["transaction_id"]
                old = indexed[key]
                if key in updates:
                    raise ValueError("选中记录重复")
                if old["revision"] != item.get("revision"):
                    raise ValueError("选中记录已在其他窗口修改，请刷新后重新勾选")
                if old["review_status"] == "excluded":
                    raise ValueError("已排除的记录不可批量通过核对")
                value = derive(old, strict=True)
                if value["validation_warnings"]:
                    raise ValueError(f"选中第 {old['page_number']} 页第 {old['row_index']} 条关键字段不完整，请先单独修正；本批未保存")
                value.update(review_status="verified", revision=old["revision"] + 1, updated_at=now())
                updates[key] = value
                audits.append({"type": "correction", "action": "batch_verify", "transaction_id": key, "at": now(),
                               "before": {k: old.get(k) for k in (*FIELDS, "review_status")},
                               "after": {k: value.get(k) for k in (*FIELDS, "review_status")}, "revision": value["revision"]})
            # 全部校验完成后一次性提交，失败时不会只通过部分条目。
            from flows.modules.refunds import fingerprint

            def preserved(row):
                if row["type"] == "transaction":
                    return updates.get(row["transaction_id"], row)
                if row["type"] == "decision":
                    versions = dict(row["versions"])
                    for key in updates:
                        if versions.get(key) == indexed[key]["revision"]:
                            versions[key] = updates[key]["revision"]
                    return {**row, "versions": versions}
                if row["type"] == "refund_decision":
                    values = dict(row["fingerprints"])
                    for key in updates:
                        if values.get(key) == fingerprint(indexed[key]):
                            values[key] = fingerprint(updates[key])
                    return {**row, "fingerprints": values}
                return row

            self._commit([preserved(r) for r in self.rows] + audits)
            return len(updates)

    def verify_page(self, file_id: str, page_number: int, records: list[dict]) -> int:
        with self.lock:
            if not any(r["type"] == "page" and r["file_id"] == file_id and r["page_number"] == page_number and r["status"] == "done" for r in self.rows):
                raise ValueError("本页识别尚未完成，请先完成识别")
            rows = [r for r in self.rows if r["type"] == "transaction" and r["file_id"] == file_id
                    and r["page_number"] == page_number and r["review_status"] != "excluded"]
            if not rows:
                raise ValueError("本页没有可核对的流水")
            if not isinstance(records, list) or not all(isinstance(item, dict) for item in records):
                raise ValueError("页核对请求格式错误")
            expected = {r["transaction_id"]: r["revision"] for r in rows}
            supplied = {r.get("transaction_id"): r.get("revision") for r in records}
            if len(records) != len(expected) or supplied != expected:
                raise ValueError("本页条目已增删或修改，请刷新后重新核对整页")
            pending = [{"transaction_id": r["transaction_id"], "revision": r["revision"]} for r in rows if r["review_status"] != "verified"]
            return self.verify_selected(pending) if pending else 0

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
