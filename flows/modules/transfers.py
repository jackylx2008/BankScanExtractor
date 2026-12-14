"""以账户证据生成转账关联；金额相同本身不构成关联。"""
from __future__ import annotations

import hashlib
from collections import Counter, defaultdict
from datetime import date


def full_accounts(row: dict) -> set[str]:
    return {row.get(k, "") for k in ("account_number", "card_number")
            if str(row.get(k, "")).isdigit() and len(str(row.get(k, ""))) >= 6}


def find_transfers(rows: list[dict], days: int = 1) -> list[dict]:
    incoming = defaultdict(list)
    for row in rows:
        if row.get("direction") == "inflow" and row.get("amount") and row.get("currency"):
            incoming[(row["amount"], row["currency"])].append(row)
    pairs = []
    for out in rows:
        if out.get("direction") != "outflow":
            continue
        for inc in incoming.get((out.get("amount"), out.get("currency")), []):
            if not full_accounts(out) or not full_accounts(inc) or full_accounts(out) & full_accounts(inc):
                continue
            try:
                gap = abs((date.fromisoformat(out["transaction_time"][:10]) - date.fromisoformat(inc["transaction_time"][:10])).days)
            except (ValueError, KeyError):
                continue
            if gap > days:
                continue
            forward = out.get("counterparty_account") in full_accounts(inc)
            reverse = inc.get("counterparty_account") in full_accounts(out)
            # 对方账号存在但明确冲突时不关联；姓名相同不能消除此冲突。
            conflict = ((out.get("counterparty_account") and not forward)
                        or (inc.get("counterparty_account") and not reverse))
            if conflict or not (forward or reverse):
                continue
            a, b = out["transaction_id"], inc["transaction_id"]
            pairs.append({"type": "link", "link_id": hashlib.sha256(f"{a}:{b}".encode()).hexdigest()[:24],
                          "outflow_id": a, "inflow_id": b, "amount": out["amount"], "currency": out["currency"],
                          "day_gap": gap, "reciprocal_accounts": bool(forward and reverse),
                          "evidence": "双方账号互证" if forward and reverse else "单侧对方账号吻合"})
    counts = Counter(x[k] for x in pairs for k in ("outflow_id", "inflow_id"))
    for item in pairs:
        unique = counts[item["outflow_id"]] == counts[item["inflow_id"]] == 1
        item["status"] = "matched" if unique and item["reciprocal_accounts"] else "candidate"
        if not unique:
            item["evidence"] += "；存在多个候选"
    return pairs
