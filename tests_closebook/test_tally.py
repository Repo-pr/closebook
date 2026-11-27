"""Tally export: every voucher balances, and the clearing ledger is a real control figure."""
from decimal import Decimal
from xml.etree import ElementTree as ET

from closebook.pack import build
from closebook.reconcile import close
from closebook.synth import generate
from closebook.tally import clearing_balance, masters_xml, vouchers, vouchers_xml


def _month(seed=7):
    b = generate(120, seed).books
    return b, close(b)


def test_every_voucher_balances_and_amounts_follow_tally_signs():
    b, r = _month()
    vs = vouchers(b, r)
    assert vs and all(v.balanced for v in vs)
    root = ET.fromstring(vouchers_xml(vs, "Sample Exports"))
    assert root.findtext("HEADER/TALLYREQUEST") == "Import Data"
    assert root.findtext(".//SVCURRENTCOMPANY") == "Sample Exports"
    for v in root.iter("VOUCHER"):
        total = Decimal("0")
        for le in v.findall("ALLLEDGERENTRIES.LIST"):
            amt = Decimal(le.findtext("AMOUNT"))
            assert (le.findtext("ISDEEMEDPOSITIVE") == "Yes") == (amt < 0)    # debit: Yes and negative
            bills = le.findall("BILLALLOCATIONS.LIST")
            if bills:
                assert sum(Decimal(x.findtext("AMOUNT")) for x in bills) == amt
            total += amt
        assert total == 0, v.findtext("VOUCHERNUMBER")


def test_each_payment_fee_and_banked_settlement_is_posted_once():
    b, r = _month()
    vs = vouchers(b, r)
    nums = [v.number for v in vs]
    assert len(nums) == len(set(nums))
    assert sum(1 for n in nums if n.startswith("CB/R/")) == len(b.payments)
    assert sum(1 for n in nums if n.startswith("CB/F/")) == sum(1 for p in b.payments if p.fee)
    # the clearing ledger ends at exactly what was captured, less fees, and not yet seen in the bank
    held = sum((p.amount_inr - p.fee - (p.amount_inr * p.refunded / p.amount if p.refunded else 0)
                for p in b.payments if p.settlement_id not in r.banked), Decimal("0"))
    assert abs(clearing_balance(vs) - held) <= Decimal("0.05")
    assert any(not x.utr for x in r.banked.values())                             # some found without a UTR


def test_matched_receipts_go_to_the_client_bill_wise_and_the_rest_to_suspense():
    b, r = _month()
    vs = {v.number: v for v in vouchers(b, r)}
    linked = {l.payment_id for l in r.links}
    for p in b.payments:
        v = vs[f"CB/R/{p.payment_id}"]
        party = [e for e in v.entries if e.party]
        on_account = any(e.subject == p.payment_id and e.code.value == "ON_ACCOUNT" for e in r.exceptions)
        if p.payment_id in linked:
            assert party and all(e.bills for e in party)
        elif on_account:                                                          # a client's advance
            assert party and party[0].bills[0][2] == "Advance"
        else:
            assert not party and any(e.ledger == "Razorpay Suspense" for e in v.entries)
        assert p.currency == "INR" or "converted by Razorpay" in v.narration      # no rate of our own


def test_ledger_names_are_configurable_and_escaped():
    b, r = _month()
    vs = vouchers(b, r, {"bank": "HDFC Current A/c <1234> & Co", "clearing": "Razorpay Nodal"})
    x = vouchers_xml(vs)
    assert b"HDFC Current A/c &lt;1234&gt; &amp; Co" in x and b"Razorpay Nodal" in x
    m = ET.fromstring(masters_xml(vs, {"bank": "HDFC"}))
    parents = {l.get("NAME"): l.findtext("PARENT") for l in m.iter("LEDGER")}
    assert parents["Razorpay Clearing"] == "Current Assets" and parents["HDFC"] == "Bank Accounts"
    assert any(p == "Sundry Debtors" for p in parents.values())


def test_pack_includes_tally_files(tmp_path):
    b, _ = _month()
    build(b, tmp_path)
    for f in ("tally_vouchers.xml", "tally_masters.xml", "tally_daybook.csv"):
        assert (tmp_path / f).stat().st_size > 0
    assert "Razorpay Clearing stands at INR" in (tmp_path / "summary.md").read_text(encoding="utf-8")


def test_period_export_and_refunds_keep_clearing_exact(tmp_path):
    from datetime import date
    from closebook.models import BankCredit, Books, Invoice, Payment
    D = Decimal
    inv = Invoice("INV1", date(2026, 11, 1), "Acme", "IN", "INR", D("800"))
    part = Payment("pay1", date(2026, 11, 5), "Acme", "INR", D("1000"), D("1000"), D("23.60"), D("3.60"),
                   "setl1", "UTR1", "INV1", D("200"))                             # 200 refunded
    full = Payment("pay2", date(2026, 10, 5), "X", "INR", D("500"), D("500"), D("11.80"), D("0"),
                   "setl2", "UTR2", None, D("500"))                               # refunded in full, no GST
    b = Books([inv], [part, full], [], [BankCredit(date(2026, 11, 7), "UTR1", D("776.40")),
                                         BankCredit(date(2026, 10, 7), "UTR2", D("-11.80"))], [], date(2026, 11, 30))
    r = close(b)
    vs = vouchers(b, r)
    assert all(v.balanced for v in vs) and clearing_balance(vs) == 0
    assert any(v.number == "CB/RF/pay1" for v in vs) and "refunded in full" in \
        next(v for v in vs if v.number == "CB/R/pay2").narration
    fee2 = next(v for v in vs if v.number == "CB/F/pay2")
    assert [e.ledger for e in fee2.entries] == ["Razorpay Charges", "Razorpay Clearing"]   # no 0.00 GST line
    nov = vouchers(b, r, start=date(2026, 11, 1))
    assert nov and all(v.day >= date(2026, 11, 1) for v in nov) and len(nov) < len(vs)
    build(b, tmp_path, tally_from=date(2026, 11, 1))
    x = (tmp_path / "tally_vouchers.xml").read_text(encoding="utf-8")
    assert "pay1" in x and "pay2" not in x
    assert "2026-11-01 to 2026-11-30" in (tmp_path / "summary.md").read_text(encoding="utf-8")


def test_a_fully_refunded_payment_is_still_read(tmp_path):
    import json
    from closebook.ingest import payments_from_api
    p = tmp_path / "payments.json"
    p.write_text(json.dumps({"items": [{"id": "pay_R", "status": "refunded", "currency": "INR", "amount": 50000,
                                        "amount_refunded": 50000, "fee": 1180, "tax": 180, "created_at": 1795513400}]}))
    pays, _ = payments_from_api(p)
    assert [(x.payment_id, x.net) for x in pays] == [("pay_R", Decimal("0"))]
