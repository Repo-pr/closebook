from datetime import date
from decimal import Decimal

import pytest

from closebook.models import Decision
from closebook.reconcile import close
from closebook.store import ImportError_, Store, import_bank, import_firas, import_invoices, write_sample
from closebook.synth import generate

HDFC = """Statement of account,,,,,
Account No :,XXXX1234,,,,
Date,Narration,Chq./Ref.No.,Value Dt,Withdrawal Amt.,Deposit Amt.
03/11/26,NEFT CR-RAZORPAY SOFTWARE PVT LTD-UTRX12345,UTRX12345,03/11/26,,"83,500.00"
04/11/26,UPI-SWIGGY,,04/11/26,450.00,
"""
ICICI = """Transaction Date,Transaction Remarks,Deposit Amount (INR ),Withdrawal Amount (INR )
05-Nov-2026,RAZORPAY SETTLEMENT,"1,20,000.50",
"""


def test_bank_hdfc_like_skips_preamble_and_debits():
    rows = import_bank(HDFC, "hdfc.csv")
    assert len(rows) == 1
    assert rows[0].amount == Decimal("83500.00") and rows[0].utr == "UTRX12345"
    assert rows[0].credit_date == date(2026, 11, 3)


def test_bank_unknown_layout_is_refused_with_hint():
    with pytest.raises(ImportError_) as e:
        import_bank("When,What,How much\n1/1/26,x,5\n", "odd.csv")
    assert "no column" in str(e.value)


def test_bank_icici_like_indian_grouping():
    text = ICICI.replace("Deposit Amount (INR )", "Deposit Amount")
    rows = import_bank(text, "icici.csv")
    assert rows[0].amount == Decimal("120000.50") and rows[0].credit_date == date(2026, 11, 5)


def test_invoice_and_fira_aliases():
    inv = import_invoices("Invoice No,Invoice Date,Customer Name,Country,Currency,Grand Total\n"
                          "A-1,2026-11-02,Acme Inc,us,usd,\"1,200.00\"\n", "zoho.csv")
    assert inv[0].country == "US" and inv[0].amount == Decimal("1200.00")
    f = import_firas("Advice No,Razorpay Payment ID,Currency,Foreign Amount,Amount in INR\n"
                     "F1,pay_1,USD,1200,109201.95\n", "f.csv")
    assert (f[0].fira_no, f[0].payment_id, f[0].inr_amount) == ("F1", "pay_1", Decimal("109201.95"))


def test_rejected_upload_is_not_kept(tmp_path):
    s = Store(tmp_path)
    s.init()
    with pytest.raises(ImportError_):
        s.save_upload("bank", "bad.csv", b"nothing,useful\n1,2\n")
    assert not list((tmp_path / "bank").glob("*.csv"))
    p = s.save_upload("bank", "../../evil name.csv", HDFC.encode())
    assert p.parent == tmp_path / "bank" and ".." not in p.name


def test_folder_round_trip_matches_in_memory(tmp_path):
    write_sample(tmp_path)
    gen = generate(120, 7).books
    a, b = close(gen), close(Store(tmp_path).books(as_of=gen.as_of))
    assert {(l.payment_id, l.invoice_number) for l in a.links} == {(l.payment_id, l.invoice_number) for l in b.links}
    assert {(e.code, e.subject) for e in a.exceptions} == {(e.code, e.subject) for e in b.exceptions}


def test_decisions_persist_and_undo(tmp_path):
    write_sample(tmp_path)
    s = Store(tmp_path)
    gen = generate(120, 7).books
    amb = next(e for e in close(gen).exceptions if e.code.value == "AMBIGUOUS_MATCH")
    cand = amb.detail.split("fits ")[1].split(", ")[0]
    s.record(Decision("link", payment_id=amb.subject, invoices=(cand,), by="test"))
    r = close(s.books(as_of=gen.as_of))
    assert amb.subject not in {e.subject for e in r.exceptions}
    s.record(Decision("undo", payment_id=amb.subject))
    r = close(s.books(as_of=gen.as_of))
    assert amb.subject in {e.subject for e in r.exceptions}


def test_lut_config(tmp_path):
    s = Store(tmp_path)
    s.add_lut("AD1", date(2026, 4, 1), date(2027, 3, 31))
    assert s.luts()[0].covers(date(2026, 11, 1))
    with pytest.raises(ValueError):
        s.add_lut("AD2", date(2027, 1, 1), date(2026, 1, 1))


def test_header_with_currency_suffix():
    rows = import_bank(ICICI, "icici.csv")
    assert rows[0].amount == Decimal("120000.50")
