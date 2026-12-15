"""退款关联候选与展示；部分退款永不自动确认。"""
from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from datetime import datetime
from decimal import Decimal, InvalidOperation

from flows.modules.transactions import FIELDS


def fingerprint(row: dict) -> str:
    data = {k: row.get(k) for k in (*FIELDS, "revision", "review_status")}
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def text_key(value: str) -> str:
    return re.sub(r"[\W_]+", "", str(value or "")).casefold()


def refund_like(row: dict) -> bool:
    text = " ".join(str(row.get(k) or "") for k in ("summary", "merchant"))
    return any(word in text.casefold() for word in ("退款", "退货", "退单", "撤销", "冲正", "refund"))


def _platform(row: dict) -> str:
    text = " ".join(str(row.get(k) or "") for k in ("merchant", "counterparty", "summary"))
    return next((name for name in ("支付宝", "财付通", "微信") if name in text), "")


def _party(out: dict, inc: dict) -> tuple[str, bool]:
    a, b = out.get("counterparty_account", ""), inc.get("counterparty_account", "")
    na, nb = text_key(out.get("counterparty", "")), text_key(inc.get("counterparty", ""))
    if a and b and a == b:
        return "收款方与退款方账号一致", True
    if na and na == nb and not (a and b and a != b):
        return "收款方与退款方名称一致", True
    # 平台退款可通过结算户返还；账号不同不能宣称双方账号互证。
    platform = _platform(out)
    if platform and platform == _platform(inc) and refund_like(inc):
        return f"均经{platform}，退款可能由结算户返还；双方账号不同或不完整", True
    return "收支双方不吻合", False


def _before(out: dict, inc: dict) -> tuple[bool, bool]:
    """第二项表示先后顺序有直接证据；同日不同来源且无时间只作人工候选。"""
    a, b = datetime.fromisoformat(out["transaction_time"]), datetime.fromisoformat(inc["transaction_time"])
    if a.date() != b.date():
        return a < b, a < b
    if len(out["transaction_time"]) > 10 and len(inc["transaction_time"]) > 10:
        return a < b, a < b
    if out.get("file_id") and out.get("file_id") == inc.get("file_id"):
        # 扫描页行序仅用于同日记录；日期已另外验证，不用文件名猜时间。
        before = (out.get("page_number", 0), out.get("row_index", 0)) < (inc.get("page_number", 0), inc.get("row_index", 0))
        return before, before
    return True, False


def find_refunds(rows: list[dict], decisions: list[dict] | None = None, window_days: int = 31) -> dict:
    valid = []
    for row in rows:
        try:
            amount = Decimal(row.get("amount") or "")
            datetime.fromisoformat(row["transaction_time"])
            if (row.get("review_status") != "excluded" and amount.is_finite() and amount > 0
                    and row.get("direction") in ("outflow", "inflow") and row.get("currency")
                    and row.get("bank_name") and row.get("account_full_name") and row.get("account_number")):
                valid.append(row)
        except (InvalidOperation, ValueError, KeyError, TypeError):
            continue
    groups = defaultdict(list)
    for row in valid:
        signature = [row.get(k) for k in ("account_key", "transaction_time", "direction", "amount", "currency", "counterparty_account", "balance", "transaction_reference")]
        if not row.get("balance"):
            signature.append(row["transaction_id"])
        groups[json.dumps(signature, ensure_ascii=False)].append(row)
    representatives, aliases = [], {}
    for group in groups.values():
        group.sort(key=lambda r: r["transaction_id"])
        representatives.append(group[0])
        aliases[group[0]["transaction_id"]] = group
    outgoing = [r for r in representatives if r["direction"] == "outflow"]
    pairs = []
    for inc in representatives:
        if inc["direction"] != "inflow":
            continue
        for out in outgoing:
            if out["account_key"] != inc["account_key"] or out["currency"] != inc["currency"]:
                continue
            before, certain = _before(out, inc)
            gap = (datetime.fromisoformat(inc["transaction_time"]).date() - datetime.fromisoformat(out["transaction_time"]).date()).days
            if not before or gap > window_days:
                continue
            original, received = Decimal(out["amount"]), Decimal(inc["amount"])
            difference = original - received
            if difference < 0 or difference > original * Decimal("0.05"):
                continue
            kind = "full" if difference == 0 else "partial"
            if kind == "full" and not refund_like(inc):
                continue
            evidence, same_party = _party(out, inc)
            if not same_party:
                continue
            out_ids = [r["transaction_id"] for r in aliases[out["transaction_id"]]]
            inc_ids = [r["transaction_id"] for r in aliases[inc["transaction_id"]]]
            ids = out_ids + inc_ids
            pair_id = hashlib.sha256((":".join(sorted(out_ids)) + "/" + ":".join(sorted(inc_ids))).encode()).hexdigest()[:24]
            pairs.append({"type": "refund_link", "refund_id": pair_id, "pair_type": kind,
                          "outflow_id": out["transaction_id"], "inflow_id": inc["transaction_id"],
                          "outflow_ids": out_ids, "inflow_ids": inc_ids, "original_amount": out["amount"],
                          "received_amount": inc["amount"], "difference": format(difference, ".2f"),
                          "difference_percent": format(difference / original * 100, ".4f"), "currency": out["currency"],
                          "day_gap": gap, "chronology_certain": certain, "evidence": evidence,
                          "refund_explicit": refund_like(inc), "requires_human_review": kind == "partial" or not certain,
                          "fingerprints": {r["transaction_id"]: fingerprint(r) for r in valid if r["transaction_id"] in ids},
                          "status": "candidate"})
    decision_map = {d["refund_id"]: d for d in decisions or []}
    used = set()
    # 已确认的决定优先，修改或排除任一流水后自动失效。
    for pair in pairs:
        decision = decision_map.get(pair["refund_id"])
        if decision and decision.get("fingerprints") == pair["fingerprints"]:
            pair["status"] = decision["status"]
            if pair["status"] == "confirmed":
                used.update(pair["outflow_ids"] + pair["inflow_ids"])
    by_inflow = defaultdict(list)
    for pair in pairs:
        by_inflow[pair["inflow_id"]].append(pair)
    by_id = {r["transaction_id"]: r for r in valid}
    for inflow_id in sorted(by_inflow, key=lambda k: (by_id[k]["transaction_time"], by_id[k].get("page_number", 0), by_id[k].get("row_index", 0))):
        available = [p for p in by_inflow[inflow_id] if p["status"] == "candidate" and p["pair_type"] == "full"
                     and p["chronology_certain"] and not used.intersection(p["outflow_ids"] + p["inflow_ids"])]
        if not available:
            continue
        available.sort(key=lambda p: (by_id[p["outflow_id"]]["transaction_time"], by_id[p["outflow_id"]].get("page_number", 0), by_id[p["outflow_id"]].get("row_index", 0)), reverse=True)
        best = available[0]
        # 相同日期、不同来源且有多个原付款时，不能用哈希顺序消除歧义。
        if len(available) > 1:
            other = available[1]
            a, b = by_id[best["outflow_id"]], by_id[other["outflow_id"]]
            if a["transaction_time"] == b["transaction_time"] and a.get("file_id") != b.get("file_id"):
                continue
        best["status"] = "matched"
        used.update(best["outflow_ids"] + best["inflow_ids"])
    for pair in pairs:
        if pair["status"] == "candidate" and used.intersection(pair["outflow_ids"] + pair["inflow_ids"]):
            pair["status"] = "superseded"
    return {"links": [p for p in pairs if p["status"] in ("matched", "confirmed")],
            "candidates": [p for p in pairs if p["status"] not in ("matched", "confirmed", "superseded")],
            "checked_count": len(rows), "eligible_count": len(valid), "window_days": window_days,
            "partial_max_difference_percent": "5.00"}


def annotate(rows: list[dict], result: dict, include_candidates: bool = False) -> list[dict]:
    annotations = {}
    for pair in result["links"]:
        for role, ids in (("original", pair["outflow_ids"]), ("refund", pair["inflow_ids"])):
            for transaction_id in ids:
                annotations[transaction_id] = {
                    "refund_id": pair["refund_id"], "refund_pair_type": pair["pair_type"],
                    "refund_role": role, "refund_status": pair["status"], "refund_difference": pair["difference"],
                    "is_cancelled_refund": pair["pair_type"] == "full",
                }
    pending = defaultdict(list)
    if include_candidates:
        for pair in result["candidates"]:
            if pair["status"] == "candidate":
                for transaction_id in pair["outflow_ids"] + pair["inflow_ids"]:
                    pending[transaction_id].append(pair["refund_id"])
    return [{**r, **annotations.get(r["transaction_id"], {}),
             **({"refund_review_required": True, "refund_candidate_ids": pending[r["transaction_id"]]} if r["transaction_id"] in pending else {})}
            for r in rows]
