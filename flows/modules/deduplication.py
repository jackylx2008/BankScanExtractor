"""使用已核对流水的字段及原页行序，匹配两份 PDF 中的同一笔交易。"""
from collections import defaultdict
from itertools import pairwise

from flows.modules.transactions import FIELDS, valid_time


def transaction_key(row: dict) -> tuple | None:
    if (row["review_status"] != "verified" or not row["bank_name"]
            or not row["account_number"].isdigit() or not valid_time(row["transaction_time"])
            or row["direction"] not in ("inflow", "outflow") or not row["amount"] or not row["currency"]):
        return None
    return tuple(row[k] for k in ("bank_name", "account_number", "card_number", "transaction_time",
                                  "direction", "amount", "currency"))


def balance_anchors(rows: list[dict], keys: list) -> dict:
    indexed = defaultdict(list)
    for index, (row, key) in enumerate(zip(rows, keys)):
        if key is not None and row["balance"]:
            indexed[key + (row["balance"],)].append(index)
    return {key: positions[0] for key, positions in indexed.items() if len(positions) == 1}


def merge_transactions(primary: list[dict], secondary: list[dict]) -> tuple[list[dict], dict]:
    def source_order(row):
        return row["page_number"], row["row_index"]

    primary, secondary = sorted(primary, key=source_order), sorted(secondary, key=source_order)
    primary_keys = [transaction_key(row) for row in primary]
    secondary_keys = [transaction_key(row) for row in secondary]
    left, right = balance_anchors(primary, primary_keys), balance_anchors(secondary, secondary_keys)
    anchors = sorted((left[key], right[key]) for key in left.keys() & right.keys())
    anchor_matches = dict(anchors)
    matches = anchor_matches.copy()
    matched_secondary = set(matches.values())
    for (left_start, right_start), (left_end, right_end) in pairwise(anchors):
        if left_end - left_start != right_end - right_start or left_end - left_start <= 1:
            continue
        primary_gap = primary_keys[left_start + 1:left_end]
        secondary_gap = secondary_keys[right_start + 1:right_end]
        positions = range(right_start + 1, right_end)
        if None not in primary_gap and primary_gap == secondary_gap and matched_secondary.isdisjoint(positions):
            # 两端由唯一的相同余额定位，区间内的交易字段和行数逐行一致。
            matches.update(zip(range(left_start + 1, left_end), positions))
            matched_secondary.update(positions)

    merged = list(primary)
    differences = balance_differences = 0
    fields = (*FIELDS, "objection", "explanation")
    for primary_index, secondary_index in matches.items():
        original, duplicate = primary[primary_index], secondary[secondary_index]
        conflicts = {field: {"primary": original[field], "secondary": duplicate[field]}
                     for field in fields if original.get(field) and duplicate.get(field) and original[field] != duplicate[field]}
        differences += bool(conflicts)
        balance_differences += "balance" in conflicts
        merged[primary_index] = {**original, "merged_sources": [duplicate],
                                 "merge_method": "balance" if primary_index in anchor_matches else "source_order",
                                 "merge_differences": conflicts}
    merged.extend(row for index, row in enumerate(secondary) if index not in matched_secondary)
    return merged, {"primary": len(primary), "secondary": len(secondary), "matched": len(matches),
                    "balance_matches": len(anchors), "source_order_matches": len(matches) - len(anchors),
                    "with_differences": differences, "balance_differences": balance_differences,
                    "active": sum(row["review_status"] != "excluded" for row in merged)}
