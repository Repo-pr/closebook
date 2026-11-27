"""Payment links: created once, for exactly the open amount, never on live keys by accident."""
from datetime import date
from decimal import Decimal

import pytest

from closebook.chase import ChaseError, cancel, create, load, payload, reference, refresh, to_cancel
from closebook.draft import check, draft_for, _ledger
from closebook.models import Code, Invoice
from closebook.reconcile import close
from closebook.store import Store, write_sample

INV = Invoice("CB-2611-0099", date(2026, 11, 10), "Acme Inc", "US", "USD", Decimal("1200.00"))


class FakeRazorpay:
    """Behaves like the Payment Links API: a reference can be used once."""

    def __init__(self):
        self.links, self.calls = {}, []

    def __call__(self, method, path, body):
        self.calls.append((method, path))
        if method == "POST" and path == "/v1/payment_links":
            ref = body["reference_id"]
            if any(l["reference_id"] == ref for l in self.links.values()):
                return 400, {"error": {"description": "Payment Link with reference_id already exists"}}
            lid = f"plink_{len(self.links) + 1:04d}"
            self.links[lid] = {**body, "id": lid, "short_url": f"https://rzp.io/rzp/{lid}", "status": "created",
                               "created_at": 1795513484}
            return 200, self.links[lid]
        if method == "GET" and path.startswith("/v1/payment_links?reference_id="):
            ref = path.split("=", 1)[1]
            return 200, {"payment_links": [l for l in self.links.values() if l["reference_id"] == ref]}
        if method == "GET" and path.startswith("/v1/payment_links/"):
            return 200, self.links[path.rsplit("/", 1)[1]]
        if method == "POST" and path.endswith("/cancel"):
            lid = path.split("/")[3]
            self.links[lid]["status"] = "cancelled"
            return 200, self.links[lid]
        return 404, {}


def test_payload_is_exact_quiet_and_tagged():
    p = payload(INV, Decimal("1200.00"))
    assert p["amount"] == 120000 and p["currency"] == "USD" and p["accept_partial"] is False
    assert p["notify"] == {"sms": False, "email": False} and p["reminder_enable"] is False
    assert p["notes"]["invoice_number"] == "CB-2611-0099"        # what makes the payment match REF_EXACT
    assert p["reference_id"] == "CB-2611-0099-120000" == reference(INV.number, Decimal("1200"))


def test_one_link_per_open_amount_even_across_devices(tmp_path):
    rz = FakeRazorpay()
    l1, new1 = create(tmp_path, INV, Decimal("1200.00"), rz, "rzp_test_x")
    l2, new2 = create(tmp_path, INV, Decimal("1200.00"), rz, "rzp_test_x")       # double click
    assert new1 and not new2 and l1 == l2 and len(rz.links) == 1
    (tmp_path / "razorpay" / "links.json").unlink()                              # another device, no record
    l3, new3 = create(tmp_path, INV, Decimal("1200.00"), rz, "rzp_test_x")
    assert not new3 and l3.link_id == l1.link_id and len(rz.links) == 1          # Razorpay's own refusal, reused
    l4, new4 = create(tmp_path, INV, Decimal("700.00"), rz, "rzp_test_x")        # balance after a part payment
    assert new4 and l4.amount == Decimal("700.00") and len(rz.links) == 2
    # the full-amount link was cancelled at Razorpay first: the client never holds two
    assert rz.links[l1.link_id]["status"] == "cancelled"
    from closebook.chase import superseded
    assert [l.link_id for l in superseded(tmp_path)] == [l1.link_id]


def test_live_keys_refused_unless_allowed(tmp_path):
    rz = FakeRazorpay()
    with pytest.raises(ChaseError, match="live keys"):
        create(tmp_path, INV, Decimal("1200"), rz, "rzp_live_abc")
    assert not rz.calls
    create(tmp_path, INV, Decimal("1200"), rz, "rzp_live_abc", allow_live=True)
    assert rz.calls


def test_nothing_open_nothing_created(tmp_path):
    with pytest.raises(ChaseError):
        create(tmp_path, INV, Decimal("0"), FakeRazorpay(), "rzp_test_x")


def test_refresh_and_cancel(tmp_path):
    rz = FakeRazorpay()
    l, _ = create(tmp_path, INV, Decimal("1200"), rz, "rzp_test_x")
    rz.links[l.link_id]["status"] = "paid"
    assert refresh(tmp_path, rz) == 1 and load(tmp_path)[INV.number].status == "paid"
    with pytest.raises(ChaseError, match="already paid"):                       # never overwrite a paid link
        cancel(tmp_path, INV.number, rz)
    assert load(tmp_path)[INV.number].status == "paid"
    l2, _ = create(tmp_path, INV, Decimal("50"), rz, "rzp_test_x")
    assert cancel(tmp_path, INV.number, rz).status == "cancelled" == rz.links[l2.link_id]["status"]
    l3, _ = create(tmp_path, INV, Decimal("60"), rz, "rzp_test_x")
    with pytest.raises(ChaseError, match="keys are needed"):                    # never cancel only on our side
        cancel(tmp_path, INV.number, None)


def test_link_lands_in_the_draft_behind_the_guard_and_stale_links_are_flagged(tmp_path):
    write_sample(tmp_path)
    s = Store(tmp_path)
    b = s.books(as_of=date(2026, 11, 30))
    r = close(b)
    e = next(e for e in r.exceptions if e.code == Code.UNPAID)
    inv = next(i for i in b.invoices if i.number == e.subject)
    link, new = create(tmp_path, inv, inv.amount, None)                          # the demo: simulated
    assert new and link.simulated and link.url.startswith("https://pay.example/")
    b = s.books(as_of=date(2026, 11, 30))
    r = close(b)
    d = draft_for(e, b, res=r)
    assert link.url in d.body and "{{" in d.body_markers
    assert link.url not in draft_for(e, b).body                                  # no close: no link offered
    ledger, _, _ = _ledger(e, b, r)
    assert not check(d.body_markers, ledger)
    assert check("Pay here: https://pay.example/CB-1", ledger)                 # a typed URL is refused
    assert to_cancel(load(tmp_path), b, r) == []
    # the invoice gets paid some other way: the open link is now a double-payment risk
    from closebook.models import Decision
    pid = next(p.payment_id for p in b.payments if p.currency == inv.currency)
    s.record(Decision("link", payment_id=pid, invoices=(inv.number,)))
    b2 = s.books(as_of=date(2026, 11, 30))
    assert [l.invoice for l in to_cancel(load(tmp_path), b2, close(b2))] == [inv.number]


def test_not_due_invoice_gets_a_courtesy_note_not_a_reminder(tmp_path):
    write_sample(tmp_path)
    b = Store(tmp_path).books(as_of=date(2026, 11, 30))
    e = next(e for e in close(b).exceptions if e.code == Code.UNPAID)
    assert "reminder" in draft_for(e, b).title.lower()
    soft = draft_for(e, b, not_due=True)
    assert "reminder" not in soft.title.lower() and "No action is needed" in soft.body


def test_a_closed_link_for_the_same_amount_gets_a_new_reference(tmp_path):
    rz = FakeRazorpay()
    l1, _ = create(tmp_path, INV, Decimal("1200"), rz, "rzp_test_x")
    cancel(tmp_path, INV.number, rz)
    l2, new = create(tmp_path, INV, Decimal("1200"), rz, "rzp_test_x")        # client asks for the link again
    assert new and l2.link_id != l1.link_id and l2.reference == l1.reference + "-2" and l2.open


def test_other_refusals_are_reported_not_retried(tmp_path):
    calls = []

    def rz(method, path, body):
        calls.append(path)
        return 400, {"error": {"description": "Currency not supported"}}
    with pytest.raises(ChaseError, match="Currency not supported"):
        create(tmp_path, INV, Decimal("1200"), rz, "rzp_test_x")
    assert calls == ["/v1/payment_links", "/v1/payment_links?reference_id=CB-2611-0099-120000"]
    assert load(tmp_path) == {}


def test_long_invoice_numbers_keep_amount_and_suffix_in_the_reference():
    long = "EXPORT-INVOICE-2026-NOVEMBER-000123-A"
    a, b = reference(long, Decimal("1200.00")), reference(long, Decimal("1200.50"))
    assert len(a) <= 40 and len(b) <= 40 and a != b and a.endswith("-120000") and b.endswith("-120050")
    a3 = reference(long, Decimal("1200.00"), 3)
    assert len(a3) <= 40 and a3.endswith("-120000-3")
    assert reference(long + "X", Decimal("1200")) != a                          # different invoices differ
    assert reference("CB-1", Decimal("5")) == "CB-1-500"


def test_a_stale_link_is_never_put_in_a_draft_and_manual_partials_draft_cleanly(tmp_path):
    from closebook.models import Decision
    write_sample(tmp_path)
    s = Store(tmp_path)
    b = s.books(as_of=date(2026, 11, 30))
    r = close(b)
    n = next(e.subject for e in r.exceptions if e.code == Code.UNPAID)
    inv = next(i for i in b.invoices if i.number == n)
    link, _ = create(tmp_path, inv, inv.amount, None)
    # a part payment in the same currency, linked by a person (no invoice reference on it)
    pay = next(p for p in b.payments if p.currency == inv.currency and p.amount < inv.amount
               and not p.invoice_ref)
    s.record(Decision("link", payment_id=pay.payment_id, invoices=(n,)))
    b2 = s.books(as_of=date(2026, 11, 30))
    r2 = close(b2)
    e = next(e for e in r2.exceptions if e.subject == n and e.code == Code.PARTIAL_PAYMENT)
    d = draft_for(e, b2, res=r2)                                                  # used to raise KeyError
    assert link.url not in d.body                                                 # the link is for the old amount
    assert "balance" in d.body.lower()
    assert draft_for(e, b2).to == "you"                                           # without the close: a safe note
