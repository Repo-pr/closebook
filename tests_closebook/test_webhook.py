"""Webhooks: signed, once, never backwards, and on a server that serves nothing else."""
import json
import threading
import urllib.error
import urllib.request
from datetime import date
from decimal import Decimal
from http.server import ThreadingHTTPServer

import pytest

from closebook.chase import create, load
from closebook.models import Invoice
from closebook.store import Store
from closebook.webhook import handle, make_handler, recent, signature, verify

SECRET = "whsec_test_123"


def event(kind, **payload):
    return json.dumps({"entity": "event", "event": kind, "created_at": 1795513500,
                       "payload": {k: {"entity": v} for k, v in payload.items()}}).encode()


def pay(status="captured", **kw):
    return {"id": "pay_W1", "entity": "payment", "status": status, "currency": "USD", "amount": 120000,
            "base_amount": 10920000, "fee": 327600, "tax": 49970, "amount_refunded": 0, "created_at": 1795513400,
            "notes": {"invoice_number": "CB-2611-0099", "client": "Acme Inc"}, **kw}


def send(folder, body, eid, secret=SECRET, sig=None):
    return handle(folder, body, signature(body, secret) if sig is None else sig, eid, SECRET)


def test_signature_is_hmac_sha256_of_the_raw_body():
    body = b'{"a": 1}'
    assert verify(body, signature(body, SECRET), SECRET)
    assert not verify(body + b" ", signature(body, SECRET), SECRET)       # one byte changed
    assert not verify(body, signature(body, "other"), SECRET)
    assert not verify(body, "", SECRET) and not verify(body, signature(body, ""), "")


def test_unsigned_events_are_refused_and_not_stored(tmp_path):
    rz = tmp_path / "razorpay"
    assert send(rz, event("payment.captured", payment=pay()), "ev1", sig="00" * 32)[0] == 400
    assert send(rz, event("payment.captured", payment=pay()), "ev1", secret="wrong")[0] == 400
    assert not (rz / "payments.json").exists() and recent(rz) == []


def test_captured_payment_lands_in_the_books_and_matches_its_invoice(tmp_path):
    s = Store(tmp_path)
    s.init()
    (tmp_path / "invoices.csv").write_text("number,issue_date,client,country,currency,amount\n"
                                           "CB-2611-0099,2026-11-10,Acme Inc,US,USD,1200.00\n", encoding="utf-8")
    assert send(tmp_path / "razorpay", event("payment.captured", payment=pay()), "ev1") == (200, "payment captured")
    b = s.books(as_of=date(2026, 11, 30))
    assert [p.payment_id for p in b.payments] == ["pay_W1"] and b.payments[0].invoice_ref == "CB-2611-0099"
    from closebook.reconcile import close
    assert [(l.payment_id, l.invoice_number, l.method.value) for l in close(b).links] == \
        [("pay_W1", "CB-2611-0099", "REF_EXACT")]


def test_repeats_are_ignored_and_late_events_never_move_a_payment_backwards(tmp_path):
    rz = tmp_path / "razorpay"
    send(rz, event("payment.captured", payment=pay()), "ev1")
    assert send(rz, event("payment.captured", payment=pay()), "ev1") == (200, "duplicate, ignored")
    send(rz, event("payment.authorized", payment=pay("authorized")), "ev0")     # arrives late
    send(rz, event("payment.failed", payment=pay("failed")), "ev-1")
    items = json.loads((rz / "payments.json").read_text())["items"]
    assert len(items) == 1 and items[0]["status"] == "captured"
    send(rz, event("refund.processed", payment=pay(amount_refunded=20000)), "ev2")
    send(rz, event("payment.captured", payment=pay(description="x")), "ev3")   # stale copy, no refund in it
    assert json.loads((rz / "payments.json").read_text())["items"][0]["amount_refunded"] == 20000
    assert len(recent(rz)) == 5


def test_a_replayed_body_under_a_new_event_id_is_ignored(tmp_path):
    rz = tmp_path / "razorpay"
    body = event("refund.processed", payment=pay(amount_refunded=20000))
    assert send(rz, body, "evt_1")[0] == 200
    assert send(rz, body, "evt_2") == (200, "duplicate, ignored")                 # id is not signed; the body is
    assert len(recent(rz)) == 1


def test_garbage_headers_are_refused_not_crashed(tmp_path):
    rz = tmp_path / "razorpay"
    assert send(rz, event("payment.captured", payment=pay()), "e", sig="ünïcode")[0] == 400
    assert not verify(b"x", "\u00e9", SECRET)


def test_settlement_and_payment_link_status(tmp_path):
    rz = tmp_path / "razorpay"
    send(rz, event("settlement.processed", settlement={"id": "setl_9", "amount": 900000, "utr": "UTR9",
                                                       "created_at": 1795600000, "status": "processed"}), "e1")
    s = Store(tmp_path)
    assert s.books().settlements["setl_9"].utr == "UTR9"
    inv = Invoice("CB-2611-0099", date(2026, 11, 10), "Acme Inc", "US", "USD", Decimal("1200"))
    link, _ = create(tmp_path, inv, inv.amount, None)
    send(rz, event("payment_link.paid", payment_link={"id": link.link_id, "status": "paid"}, payment=pay()), "e2")
    assert load(tmp_path)[inv.number].status == "paid"


def test_the_server_serves_only_the_webhook(tmp_path):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(tmp_path / "razorpay", SECRET))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        assert urllib.request.urlopen(url + "/healthz").read() == b"ok"
        for path in ("/", "/?tab=queue", "/pack/summary.md"):
            with pytest.raises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(url + path)
            assert e.value.code == 404
        body = event("payment.captured", payment=pay())
        req = urllib.request.Request(url + "/razorpay/webhook", data=body, method="POST", headers={
            "X-Razorpay-Signature": signature(body, SECRET), "x-razorpay-event-id": "evX",
            "Content-Type": "application/json"})
        assert urllib.request.urlopen(req).read() == b"payment captured"
        bad = urllib.request.Request(url + "/razorpay/webhook", data=body, method="POST",
                                     headers={"X-Razorpay-Signature": "nope"})
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(bad)
        assert e.value.code == 400
    finally:
        httpd.shutdown()
