import json
import threading
from urllib.request import Request, urlopen
from urllib.error import HTTPError

import pymupdf
import pytest

from flows.context import AppContext
from flows.gui.server import create_server
from flows.modules.config_loader import Settings, expand, load_settings
from flows.modules.instance_lock import InstanceLock
from flows.modules.local_ai import LocalAI, RECOGNITION_VERSION, parse_response
from flows.modules.pdf_source import discover, render_page
from flows.modules.storage import Repository
from flows.modules.transactions import normalize
from flows.modules.transfers import find_transfers
from flows.workflows.scan import ScanWorkflow


def pdf(path, pages=1):
    with pymupdf.open() as doc:
        for _ in range(pages):
            doc.new_page()
        doc.save(path)


def raw(**kwargs):
    return dict(bank_name="示例银行", account_full_name="示例户名", account_number="001234567890",
                amount="100.00", currency="CNY", transaction_time="2026-01-01", direction="outflow", **kwargs)


def record(**kwargs):
    source = raw()
    source.update(kwargs)
    return normalize(source, {"file_id": "a" * 64, "name": "sample.pdf", "bank_name": "示例银行"}, 1, 1, .85)


def context(tmp_path, pages=2):
    source = tmp_path / "input"
    source.mkdir()
    pdf(source / "2026-01-01_被告发来银行流水_示例银行.pdf", pages)
    settings = Settings(tmp_path, {"LLAMACPP_BASE_URL": "http://127.0.0.1:1/v1"}, {},
                        {"dpi": 72, "max_image_side": 500, "max_tokens": 100, "retries": 0,
                         "confidence_threshold": .85}, source, tmp_path / "output")
    return AppContext(settings, Repository(settings.output_dir))


def test_discover_strict_top_level_hash(tmp_path):
    good = tmp_path / "2026-01-01_被告发来银行流水_示例银行.pdf"
    pdf(good)
    (tmp_path / "2026-01-02_被告发来银行流水_其他银行.pdf").write_bytes(good.read_bytes())
    for name in ("2026-13-01_被告发来银行流水_示例银行.pdf", "2026-01-01_被告发来银行流水_示例银行_副本.pdf", "汇总.pdf"):
        pdf(tmp_path / name)
    (tmp_path / "sub").mkdir()
    pdf(tmp_path / "sub" / good.name)
    files, ignored = discover(tmp_path)
    assert len(files) == 2 and len(ignored) == 3
    assert files[0]["file_id"] == files[1]["file_id"]


def test_page_rotation_is_preview_only(tmp_path):
    path = tmp_path / "sample.pdf"
    pdf(path)
    original = path.read_bytes()
    normal = pymupdf.Pixmap(render_page(path, 1, 72, 500))
    rotated = pymupdf.Pixmap(render_page(path, 1, 72, 500, 90))
    assert (normal.width, normal.height) == (rotated.height, rotated.width)
    assert path.read_bytes() == original
    with pytest.raises(ValueError):
        render_page(path, 1, rotation=45)


def test_settings_precedence_and_cloud_root(tmp_path):
    (tmp_path / "common.env").write_text("CLOUDSTATION_ROOT=/sample\nLOG_LEVEL=INFO\nLLAMACPP_STDOUT_LOG_PATH=log/ai.log\n", encoding="utf-8")
    (tmp_path / "pdf.env").write_text("TARGET_PDF_PATH=${CLOUDSTATION_ROOT}/input", encoding="utf-8")
    (tmp_path / "config.yaml").write_text("app:\n  log_level: ${LOG_LEVEL:-INFO}\nflows:\n  scan:\n    input_path: ${TARGET_PDF_PATH}\n", encoding="utf-8")
    s = load_settings(tmp_path, {"LOG_LEVEL": "DEBUG", "TARGET_PDF_PATH": "relative"})
    assert s.app["log_level"] == "DEBUG" and s.input_dir == tmp_path / "relative"
    assert s.env["LLAMACPP_STDOUT_LOG_PATH"] == "logs/ai.log"
    assert expand("${A:-demo}", {}) == "demo"


def test_normalization_no_guess_and_precision():
    row = record(amount="1,234.10", account_number=" 001 234567890 ", direction="unknown")
    assert row["account_number"] == "001234567890"
    assert row["amount"] == "1234.10" and row["signed_amount"] == ""
    assert row["raw_record"]["amount"] == "1,234.10"
    assert json.loads(row["account_key"]) == ["示例银行", "示例户名", "001234567890"]


def test_bank_identity_uses_filename_not_branch_ocr():
    row = record(bank_name="示例支行")
    assert row["bank_name"] == "示例银行"
    assert row["raw_record"]["bank_name"] == "示例支行"


def test_mixed_bank_pdf_uses_explicit_page_bank():
    row = record(bank_name="中国工商银行北京示例支行")
    assert row["bank_name"] == "工商银行"
    assert "bank_file_mismatch" in row["warnings"]


def test_icbc_card_prefix_takes_priority_only_for_the_own_card():
    row = record(bank_name="北京银行", card_number="622 203 1234567890123")
    assert row["bank_name"] == json.loads(row["account_key"])[0] == "工商银行"
    assert "bank_name_from_card" in row["warnings"]
    assert "bank_file_mismatch" not in row["warnings"]
    assert row["raw_record"]["bank_name"] == "北京银行"
    assert record(bank_name="北京银行", counterparty_account="6222031234567890123")["bank_name"] == "北京银行"


def test_icbc_prefix_upgrades_verified_row_and_preserves_manual_bank_choice(tmp_path):
    repo = Repository(tmp_path)
    original = raw(card_number="6222031234567890123")
    original["bank_name"] = "北京银行"
    file = {"file_id": "a" * 64, "name": "sample.pdf", "bank_name": "工商银行"}
    rows = [normalize(original, file, 1, index, .85) for index in (1, 2)]
    for row in rows:
        row.update(bank_name="北京银行", normalization_version=2, recognition_warnings=["bank_file_mismatch"])
    repo.upsert({"type": "file", **file}, "file_id")
    repo.save_page(file["file_id"], 1, rows, status="done")
    repo.verify_selected([{"transaction_id": rows[0]["transaction_id"], "revision": 0}])
    repo.edit(rows[1]["transaction_id"], {"bank_name": "交通银行"}, 0, verified=True)

    reloaded = Repository(tmp_path)
    corrected, manual = reloaded.of_type("transaction")
    assert corrected["bank_name"] == "工商银行" and corrected["review_status"] == "verified"
    assert corrected["revision"] == 1 and corrected["raw_record"] == original
    assert corrected["recognition_warnings"] == ["bank_name_from_card"]
    assert manual["bank_name"] == "交通银行"
    assert reloaded.of_type("correction")[-1]["action"] == "bank_identity_normalized"


def test_bank_normalization_upgrade_preserves_raw(tmp_path):
    repo = Repository(tmp_path)
    row = record(bank_name="北京银行")
    row.pop("normalization_version")
    row["bank_name"] = "交通银行"
    repo.upsert({"type": "file", "file_id": row["file_id"], "bank_name": "交通银行"}, "file_id")
    repo.save_page(row["file_id"], 1, [row], status="done")
    upgraded = Repository(tmp_path).of_type("transaction")[0]
    assert upgraded["bank_name"] == "北京银行"
    assert upgraded["raw_record"] == row["raw_record"]


@pytest.mark.parametrize("value", ["nan", "Infinity", "1.234", "abc", "1e6", "1,2", "12,34.50"])
def test_invalid_money_retained_in_raw(value):
    row = record(amount=value)
    assert row["amount"] == "" and row["raw_record"]["amount"] == value
    assert "invalid_amount" in row["warnings"]


def test_invalid_date_and_blank_currency():
    row = record(transaction_time="2026-02-30", currency="")
    assert "invalid_transaction_time" in row["warnings"]
    assert row["currency"] == ""


def pair():
    a = record(counterparty_account="009876543210")
    b = record(account_number="009876543210", counterparty_account="001234567890", direction="inflow")
    b["transaction_id"] = "b"
    return a, b


def test_transfer_exact_and_conflict():
    a, b = pair()
    links = find_transfers([a, b])
    assert len(links) == 1 and links[0]["status"] == "matched"
    b["counterparty_account"] = "112345678900"
    assert not find_transfers([a, b])


def test_transfer_single_side_and_ambiguity():
    a, b = pair()
    b["counterparty_account"] = ""
    assert find_transfers([a, b])[0]["status"] == "candidate"
    b["counterparty_account"] = a["account_number"]
    c = dict(b, transaction_id="c")
    assert all(link["status"] == "candidate" for link in find_transfers([a, b, c]))


def test_transfer_card_alias_currency_dates_and_same_account():
    a, b = pair()
    b["card_number"], b["account_number"] = b["account_number"], "333333333333"
    assert len(find_transfers([a, b])) == 1
    assert not find_transfers([a, dict(b, currency="USD")])
    assert not find_transfers([a, dict(b, transaction_time="2026-01-05")])
    assert not find_transfers([a, dict(b, account_number=a["account_number"])])
    assert not find_transfers([dict(a, counterparty_account=""), dict(b, counterparty_account="")])


def test_atomic_page_edits_persist_conflict_and_links(tmp_path):
    repo = Repository(tmp_path)
    a, b = pair()
    repo.save_page("a" * 64, 1, [a, b], status="done")
    link = repo.links()[0]
    repo.decide_link(link["link_id"], "confirmed")
    assert repo.links()[0]["status"] == "confirmed"
    updated = repo.edit(a["transaction_id"], {"amount": "101.00"}, 0, True)
    assert updated["signed_amount"] == "-101.00"
    assert not repo.links()
    with pytest.raises(ValueError, match="其他窗口"):
        repo.edit(a["transaction_id"], {}, 0, False)
    with pytest.raises(ValueError, match="不可覆盖"):
        repo.save_page("a" * 64, 1, [], status="done")
    restarted = Repository(tmp_path)
    assert len(restarted.of_type("transaction")) == 2
    assert len(restarted.of_type("correction")) == 1
    assert (tmp_path / "transactions.jsonl").read_text(encoding="utf-8").count("\n") == 2


def test_failed_atomic_replace_preserves_previous_state(tmp_path, monkeypatch):
    import flows.modules.storage as storage
    repo = Repository(tmp_path)
    before = (tmp_path / "state.jsonl").read_bytes() if (tmp_path / "state.jsonl").exists() else b""

    def fail(*args):
        raise PermissionError("test")

    monkeypatch.setattr(storage.os, "replace", fail)
    with pytest.raises(PermissionError):
        repo.event(action="example")
    assert not repo.rows
    assert not (tmp_path / "state.jsonl.tmp").exists()
    assert ((tmp_path / "state.jsonl").read_bytes() if (tmp_path / "state.jsonl").exists() else b"") == before


def test_corrupt_state_not_silently_dropped(tmp_path):
    (tmp_path / "state.jsonl").write_text('{"invalid', encoding="utf-8")
    with pytest.raises(json.JSONDecodeError):
        Repository(tmp_path)


@pytest.mark.parametrize("data", [
    {"complete": False, "transactions": []},
    {"complete": True, "transactions": [], "declared_row_count": 0, "page_type": "transactions"},
    {"complete": True, "transactions": [{}], "declared_row_count": 1, "page_type": "blank"},
])
def test_reject_incomplete_ai(data):
    with pytest.raises(ValueError):
        parse_response(json.dumps(data))


def test_miscount_preserves_rows_for_review():
    response = {"complete": True, "transactions": [raw()], "declared_row_count": 2, "page_type": "transactions"}
    data = parse_response(json.dumps(response))
    assert len(data["transactions"]) == 1
    assert "row_count_mismatch" in data["warnings"]


def test_manual_add_exclude_restore(tmp_path):
    repo = Repository(tmp_path)
    file = {"file_id": "a" * 64, "name": "sample.pdf", "bank_name": "示例银行"}
    with pytest.raises(ValueError):
        repo.add_manual(file, 1)
    repo.save_page(file["file_id"], 1, [record()], status="done")
    row = repo.add_manual(file, 1)
    assert row["row_index"] == 2 and row["raw_record"]["manual_entry"]
    repo.exclude(row["transaction_id"], 0, True)
    assert len((tmp_path / "transactions.jsonl").read_text(encoding="utf-8").splitlines()) == 1
    restored = repo.exclude(row["transaction_id"], 1, False)
    assert restored["review_status"] == "pending" and restored["revision"] == 2


class FakeAI:
    def __init__(self):
        self.calls = 0

    def ensure_ready(self, cancel):
        pass

    def recognize(self, png):
        self.calls += 1
        if self.calls == 1:
            raise ValueError("模拟单页失败")
        return {"transactions": [raw()], "page_type": "transactions", "declared_row_count": 1}, "{}"


def test_failed_cached_response_can_recover_with_warnings(tmp_path):
    ctx = context(tmp_path, 1)
    file = discover(ctx.settings.input_dir)[0][0]
    text = json.dumps({"complete": True, "transactions": [raw()], "declared_row_count": 2, "page_type": "transactions"})
    ctx.repository.save_page(file["file_id"], 1, [], status="failed", raw_response=text, recognition_version=RECOGNITION_VERSION)
    workflow = ScanWorkflow(ctx)
    fake = FakeAI()
    workflow.ai = fake
    workflow.run()
    assert fake.calls == 0
    assert workflow.status()["phase"] == "done"
    assert "row_count_mismatch" in ctx.repository.of_type("transaction")[0]["warnings"]


def test_vision_requests_disable_cache_and_have_distinct_prefixes(tmp_path, monkeypatch):
    ai = LocalAI(context(tmp_path, 1).settings)
    payloads = []

    def response(endpoint, payload, timeout):
        payloads.append(payload)
        content = json.dumps({"complete": True, "transactions": [raw()], "declared_row_count": 1, "page_type": "transactions"})
        return {"choices": [{"finish_reason": "stop", "message": {"content": content}}]}

    monkeypatch.setattr(ai, "_request", response)
    ai.recognize(b"image-one")
    ai.recognize(b"image-two")
    assert all(p["cache_prompt"] is False for p in payloads)
    assert payloads[0]["messages"][1]["content"][0] != payloads[1]["messages"][1]["content"][0]


def test_recognition_upgrade_archives_old_results_and_protects_edits(tmp_path):
    repo = Repository(tmp_path)
    row = record()
    repo.save_page(row["file_id"], 1, [row], status="done", recognition_version=1)
    new_row = record(amount="200.00")
    repo.save_page(row["file_id"], 1, [new_row], status="done", recognition_version=2)
    assert repo.of_type("page_archive")[0]["transactions"][0]["amount"] == "100.00"
    repo.edit(new_row["transaction_id"], {"amount": "300.00"}, 0, False)
    with pytest.raises(ValueError, match="不可覆盖"):
        repo.save_page(row["file_id"], 1, [], status="done", recognition_version=3)


def test_workflow_single_page_failure_resume_and_skip(tmp_path):
    ctx = context(tmp_path)
    workflow = ScanWorkflow(ctx)
    fake = FakeAI()
    workflow.ai = fake
    workflow.run()
    assert workflow.status()["phase"] == "partial"
    assert len(ctx.repository.of_type("transaction")) == 1
    # 新一次运行的状态由 start 初始化；这里同步运行以避免测试产生后台线程。
    workflow.update(errors=0)
    workflow.run()
    assert fake.calls == 3
    assert len(ctx.repository.of_type("transaction")) == 2
    workflow.run()
    assert fake.calls == 3
    assert any(e.get("action") == "duplicate_skipped" for e in ctx.repository.of_type("event"))


def test_cancel_does_not_commit_inflight_page(tmp_path):
    ctx = context(tmp_path, 1)
    workflow = ScanWorkflow(ctx)

    class CancelAI(FakeAI):
        def recognize(self, png):
            workflow.stop()
            return {"transactions": [raw()], "page_type": "transactions", "declared_row_count": 1}, "{}"
    workflow.ai = CancelAI()
    workflow.run()
    assert workflow.status()["phase"] == "cancelled"
    assert not ctx.repository.of_type("transaction")
    assert ctx.repository.of_type("file")[0]["status"] == "partial"


def test_instance_lock(tmp_path):
    first = InstanceLock(tmp_path)
    try:
        with pytest.raises(RuntimeError):
            InstanceLock(tmp_path)
    finally:
        first.close()
    second = InstanceLock(tmp_path)
    second.close()


def test_http_security_source_and_edit(tmp_path):
    workflow = ScanWorkflow(context(tmp_path, 1))
    server = create_server(workflow, 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        import re
        html = urlopen(base).read().decode()
        token = re.search(r'name="api-token" content="([^"]+)"', html)[1]
        with pytest.raises(HTTPError) as e:
            urlopen(base + "/api/data")
        assert e.value.code == 403

        def request(path, origin=None):
            headers = {"X-Workbench-Token": token}
            if origin:
                headers["Origin"] = origin
            return urlopen(Request(base + path, headers=headers))
        with pytest.raises(HTTPError) as e:
            request("/api/data", "https://example.com")
        assert e.value.code == 403
        result = json.load(request("/api/data"))
        file_id = result["files"][0]["file_id"]
        assert request(f"/api/page?file_id={file_id}&page=1").read().startswith(b"\x89PNG")
        with pytest.raises(HTTPError):
            request("/api/page?file_id=../../secret&page=1")
        assert not request("/api/download?name=transactions").read()
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_occupied_port_uses_distinct_listener(tmp_path):
    workflow = ScanWorkflow(context(tmp_path, 1))
    first = create_server(workflow, 0)
    second = create_server(workflow, first.server_address[1])
    try:
        assert first.server_address[1] != second.server_address[1]
    finally:
        first.server_close()
        second.server_close()
