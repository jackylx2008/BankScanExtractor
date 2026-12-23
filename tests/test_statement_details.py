import json

import pytest

from flows.modules.storage import Repository
from flows.modules.local_ai import PROMPT
from test_core import pair


def test_card_account_location_and_note_fields_survive_export_and_reload(tmp_path):
    repo = Repository(tmp_path)
    a, b = pair()
    a.update(card_number="0000111122223333", transaction_location="批量业务")
    repo.save_page("a" * 64, 1, [a, b], status="done", recognition_version=2)
    repo.edit_objections([
        {"transaction_id": a["transaction_id"], "field": "objection", "text": "质证", "revision": 0},
        {"transaction_id": a["transaction_id"], "field": "explanation", "text": "说明", "revision": 0},
    ])
    row = Repository(tmp_path).of_type("transaction")[0]
    assert row["account_number"] == a["account_number"]
    assert row["card_number"] == "0000111122223333"
    assert row["transaction_location"] == "批量业务"
    assert row["objection"] == "质证" and row["explanation"] == "说明"
    assert row["revision"] == 0 and row["explanation_revision"] == row["objection_revision"] == 1
    before = (tmp_path / "state.jsonl").read_bytes()
    with pytest.raises(ValueError, match="本批未保存"):
        repo.edit_objections([
            {"transaction_id": a["transaction_id"], "text": "不能部分保存", "revision": 1},
            {"transaction_id": a["transaction_id"], "field": "explanation", "text": "冲突", "revision": 0},
        ])
    assert before == (tmp_path / "state.jsonl").read_bytes()
    repo.edit_objections([{"transaction_id": a["transaction_id"], "field": "explanation", "text": "", "revision": 1}])
    with pytest.raises(ValueError, match="不可覆盖"):
        repo.save_page("a" * 64, 1, [], status="done", recognition_version=3)
    exported = [json.loads(line) for line in (tmp_path / "transactions.jsonl").read_text(encoding="utf-8").splitlines()]
    assert exported[0]["objection"] == "质证" and exported[0]["explanation"] == ""
    assert "transaction_location" in PROMPT and "每条记录同时保存其完整卡号及账号" in PROMPT


def test_legacy_schema_upgrade_only_recovers_explicit_location_not_merchant(tmp_path):
    repo = Repository(tmp_path)
    a, b = pair()
    for row in (a, b):
        for key in ("transaction_location", "explanation", "explanation_revision"):
            row.pop(key, None)
        row["merchant"] = "不能据此猜交易场所"
        row["review_status"] = "verified"
    a["raw_record"]["transaction_location"] = "原始场所"
    repo.save_page("a" * 64, 1, [a, b], status="done")
    rows = Repository(tmp_path).of_type("transaction")
    assert rows[0]["transaction_location"] == "原始场所"
    assert rows[1]["transaction_location"] == ""
    assert all(r["review_status"] == "verified" and r["revision"] == 0 and r["explanation"] == "" for r in rows)
