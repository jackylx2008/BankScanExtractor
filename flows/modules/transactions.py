"""流水归一化；不补猜扫描件中缺失的信息。"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation

FIELDS = ("bank_name", "account_full_name", "account_number", "card_number", "transaction_time", "posting_date",
          "direction", "amount", "currency", "counterparty", "counterparty_account", "counterparty_bank",
          "summary", "balance", "channel", "transaction_reference", "merchant", "transaction_location")
NORMALIZATION_VERSION = 3
BANK_NAMES = ("工商银行", "农业银行", "建设银行", "交通银行", "邮政储蓄银行", "招商银行", "中信银行",
              "光大银行", "民生银行", "兴业银行", "浦发银行", "广发银行", "平安银行", "华夏银行", "北京银行", "上海银行", "中国银行")
BANK_IDENTITY_WARNINGS = {"bank_name_from_filename", "bank_file_mismatch", "bank_name_from_card"}


def bank_identity(raw_name: str, filename_bank: str, card_number: str = "") -> tuple[str, list[str]]:
    text = re.sub(r"\s+", "", str(raw_name or ""))
    filename_bank = next((name for name in BANK_NAMES if name in filename_bank), filename_bank)
    canonical = next((name for name in BANK_NAMES if name in text), "")
    if not canonical and "银行" in text:
        canonical = text.split("银行", 1)[0] + "银行"
    if account_number(card_number).startswith("622203"):
        return "工商银行", ["bank_name_from_card"] if (canonical or filename_bank) != "工商银行" else []
    if not canonical:
        return filename_bank, ["bank_name_from_filename"]
    return canonical, ["bank_file_mismatch"] if canonical != filename_bank else []


def account_number(value) -> str:
    return re.sub(r"\s+", "", str(value or ""))


def money(value) -> str:
    text = str(value if value is not None else "").strip().replace("，", ",")
    if not text:
        return ""
    if not re.fullmatch(r"[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,2})?", text):
        raise ValueError("金额应为最多两位小数的数字")
    text = text.replace(",", "")
    try:
        number = Decimal(text)
        if not number.is_finite():
            raise ValueError("金额不是有限数值")
        return format(number.quantize(Decimal("0.01")), "f")
    except InvalidOperation as exc:
        raise ValueError("金额格式错误") from exc


def valid_time(text: str) -> bool:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2})?)?", text):
        return False
    try:
        datetime.fromisoformat(text)
        return True
    except ValueError:
        return False


def derive(row: dict, strict: bool = False) -> dict:
    warnings = []
    row = dict(row)
    for key in FIELDS:
        row[key] = str(row.get(key) or "").strip()
    for key in ("account_number", "card_number", "counterparty_account"):
        row[key] = account_number(row[key])
    row["currency"] = {"人民币": "CNY", "RMB": "CNY", "美元": "USD", "港币": "HKD"}.get(row["currency"], row["currency"].upper())
    for key in ("amount", "balance"):
        try:
            row[key] = money(row[key])
        except ValueError:
            if strict:
                raise ValueError(f"{key} 金额格式错误")
            row[key] = ""
            warnings.append(f"invalid_{key}")
    if row["direction"] not in ("inflow", "outflow", "unknown"):
        if strict:
            raise ValueError("收支方向必须为 inflow、outflow 或 unknown")
        row["direction"] = "unknown"
    if row["amount"]:
        if Decimal(row["amount"]) < 0:
            warnings.append("negative_amount_in_source")
        row["amount"] = money(abs(Decimal(row["amount"])))
    row["signed_amount"] = (money(Decimal(row["amount"]) * (-1 if row["direction"] == "outflow" else 1))
                            if row["amount"] and row["direction"] != "unknown" else "")
    for key in ("transaction_time", "posting_date"):
        if row[key] and not valid_time(row[key]):
            if strict:
                raise ValueError(f"{key} 日期格式应为 YYYY-MM-DD 或 YYYY-MM-DD HH:MM:SS")
            warnings.append(f"invalid_{key}")
    for key in ("bank_name", "account_full_name", "account_number", "amount", "currency", "transaction_time"):
        if not row[key]:
            warnings.append(f"missing_{key}")
    if row["direction"] == "unknown":
        warnings.append("unknown_direction")
    if not re.fullmatch(r"[A-Z]{3}", row["currency"]):
        warnings.append("invalid_currency")
    if row["account_number"] and not row["account_number"].isdigit():
        warnings.append("masked_or_uncertain_account")
    identity = [row[k] for k in ("bank_name", "account_full_name", "account_number")]
    row["account_key"] = json.dumps(identity, ensure_ascii=False, separators=(",", ":"))
    row["validation_warnings"] = warnings
    row["warnings"] = sorted(set(warnings + list(row.get("recognition_warnings", []))))
    return row


def normalize(raw: dict, file: dict, page: int, index: int, threshold: float) -> dict:
    value = {k: raw.get(k, "") for k in FIELDS}
    value["bank_name"], bank_warnings = bank_identity(value["bank_name"], file["bank_name"], value["card_number"])
    value["recognition_warnings"] = [str(w) for w in raw.get("warnings", [])] if isinstance(raw.get("warnings", []), list) else []
    value["recognition_warnings"] += bank_warnings
    try:
        confidence = max(0., min(1., float(raw.get("confidence", 0))))
    except (TypeError, ValueError):
        confidence = 0.
    if confidence < threshold:
        value["recognition_warnings"].append("low_confidence")
    value.update({"type": "transaction", "transaction_id": hashlib.sha256(f"{file['file_id']}:{page}:{index}".encode()).hexdigest()[:24],
                  "file_id": file["file_id"], "source_file": file["name"], "page_number": page, "row_index": index,
                  "confidence": confidence, "raw_record": raw, "review_status": "pending", "revision": 0,
                  "explanation": "", "explanation_revision": 0,
                  "normalization_version": NORMALIZATION_VERSION})
    return derive(value)
