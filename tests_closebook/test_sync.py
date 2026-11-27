"""Sync against a fake Razorpay: paging, merge on re-run, errors, backoff."""
import json
from datetime import date
from urllib.parse import parse_qs, urlparse

import pytest

from closebook.sync import SyncError, sync


def fake(n_payments=250, fail=None):
    calls = []
    pays = [{"id": f"pay_{k:04d}", "status": "captured", "amount": 100, "currency": "INR",
             "created_at": 1790000000 + k} for k in range(n_payments)]

    def get(path):
        calls.append(path)
        if fail:
            return fail
        q = {k: v[0] for k, v in parse_qs(urlparse(path).query).items()}
        skip, count = int(q.get("skip", 0)), int(q.get("count", 100))
        if path.startswith("/v1/payments"):
            return 200, {"items": pays[skip:skip + count]}
        if path.startswith("/v1/settlements/recon"):
            return 200, {"items": [{"entity_id": "pay_0001", "type": "payment", "settlement_id": "setl_1"}] if skip == 0 else []}
        return 200, {"items": [{"id": "setl_1", "amount": 9000, "utr": "U1", "created_at": 1790100000}] if skip == 0 else []}
    get.calls = calls
    return get


def test_pages_through_everything(tmp_path):
    g = fake(250)
    sync(tmp_path, g, date(2026, 10, 1), date(2026, 11, 30), log=lambda *_: None)
    items = json.loads((tmp_path / "payments.json").read_text())["items"]
    assert len(items) == 250
    assert sum(1 for c in g.calls if c.startswith("/v1/payments")) == 3   # 100 + 100 + 50
    assert any("month=12" in c for c in g.calls)                          # settlements lag into next month


def test_rerun_merges_not_duplicates(tmp_path):
    sync(tmp_path, fake(120), date(2026, 10, 1), date(2026, 10, 31), log=lambda *_: None)
    added = sync(tmp_path, fake(130), date(2026, 10, 1), date(2026, 10, 31), log=lambda *_: None)
    assert added["payments"] == 10
    assert len(json.loads((tmp_path / "payments.json").read_text())["items"]) == 130


def test_bad_keys_explained(tmp_path):
    with pytest.raises(SyncError, match="rejected the keys"):
        sync(tmp_path, fake(fail=(401, {})), date(2026, 10, 1), date(2026, 10, 2), log=lambda *_: None)


def test_backoff_on_429(monkeypatch):
    import urllib.error
    import urllib.request
    from closebook import sync as s
    calls = {"n": 0}

    class Resp:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return b'{"items": []}'

    def fake_open(req, timeout=0):
        calls["n"] += 1
        if calls["n"] < 3:
            raise urllib.error.HTTPError(req.full_url, 429, "Too many", {}, None)
        return Resp()
    monkeypatch.setattr(urllib.request, "urlopen", fake_open)
    slept = []
    status, body = s.http_getter("rzp_test_x", "y", sleep=slept.append)("/v1/payments")
    assert status == 200 and slept == [2.0, 4.0]
