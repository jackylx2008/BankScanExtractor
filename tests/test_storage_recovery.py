import json

import pytest

from flows.modules.storage import Repository, atomic_jsonl
from test_core import record


def test_transient_replace_lock_retries(tmp_path, monkeypatch):
    import flows.modules.storage as module
    original = module.os.replace
    calls = []

    def locked_once(source, target):
        calls.append(1)
        if len(calls) == 1:
            raise PermissionError("temporary lock")
        return original(source, target)

    monkeypatch.setattr(module.os, "replace", locked_once)
    monkeypatch.setattr(module.time, "sleep", lambda _: None)
    path = tmp_path / "sample.jsonl"
    atomic_jsonl(path, [{"value": 1}])
    assert len(calls) == 2 and json.loads(path.read_text()) == {"value": 1}


def test_export_locked_does_not_lose_committed_page(tmp_path, monkeypatch):
    import flows.modules.storage as module
    repo = Repository(tmp_path)
    original = module.os.replace

    def lock_export(source, target):
        if target.name == "transactions.jsonl":
            raise PermissionError("temporary lock")
        return original(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(module.os, "replace", lock_export)
        patch.setattr(module.time, "sleep", lambda _: None)
        repo.save_page("a" * 64, 1, [record()], status="done")
        assert repo.export_error
        assert len(repo.of_type("transaction")) == 1
        with pytest.raises(PermissionError):
            repo._export(strict=True)
    recovered = Repository(tmp_path)
    assert not recovered.export_error
    assert len(recovered.of_type("transaction")) == 1
    assert len((tmp_path / "transactions.jsonl").read_text(encoding="utf-8").splitlines()) == 1
