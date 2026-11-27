"""Regressions from the deep review: each test is a case that used to go wrong."""
import json
import os
import subprocess
import sys
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from closebook.models import BankCredit, Code, Decision, Method, Settlement
from closebook.reconcile import close
from closebook.store import ImportError_, Store, import_invoices, parse_amount, parse_date, write_sample
from closebook.synth import generate
from test_close import books, codes, inv, pay

D = Decimal
ROOT = Path(__file__).resolve().parent.parent


# --- matching ----------------------------------------------------------------------

def test_combination_search_covers_every_open_invoice_not_just_the_newest_twenty():
    amounts = ["100", "200"] + ["1000"] * 17 + ["150", "150"]          # 21 open invoices
    invs = [inv(f"I{k:02d}", date(2026, 3, 1 + k), amt=a) for k, a in enumerate(amounts)]
    r = close(books(invs, [pay("p1", date(2026, 4, 1), "300")]))
    assert not r.links                                                    # I00+I01 and I19+I20 both fit
    assert (Code.AMBIGUOUS_MATCH, "p1") in codes(r)


def test_no_wrong_link_at_scale():
    from closebook.scorecard import score
    g = generate(3000, 1)
    sc = score(g, close(g.books))
    assert sc["links"]["fp"] == 0 and not sc["closed_but_not_clean"]


def test_the_latest_link_by_a_person_wins():
    b = books([inv("A", date(2026, 5, 1)), inv("B", date(2026, 5, 2))], [pay("p1", date(2026, 5, 20), "1000")])
    b.decisions = [Decision("link", payment_id="p1", invoices=("A",)),
                   Decision("link", payment_id="p1", invoices=("B",))]
    r = close(b)
    assert [(l.invoice_number, l.method) for l in r.links] == [("B", Method.MANUAL)]


def test_lookalike_legal_entities_are_never_auto_matched_by_name():
    b = books([inv("A", date(2026, 5, 1), client="Acme Ltd", amt="500"),
               inv("B", date(2026, 5, 1), client="Acme Inc", amt="700")],
              [pay("p1", date(2026, 5, 20), "500", payer="ACME INC")])
    r = close(b)
    assert not r.links and (Code.AMBIGUOUS_MATCH, "p1") in codes(r)


def test_reference_case_and_spaces_are_forgiven():
    r = close(books([inv("CB-1", date(2026, 5, 1))], [pay("p1", date(2026, 5, 20), "1000", ref=" cb-1 ",
                                                          payer="SOMEONE")]))
    assert [(l.invoice_number, l.method) for l in r.links] == [("CB-1", Method.REF_EXACT)]


def test_one_bank_line_without_utr_pays_a_whole_settlement():
    p1 = pay("p1", date(2026, 5, 10), "1000", ref="A", sid="s1", utr="")
    p2 = pay("p2", date(2026, 5, 10), "500", ref="B", sid="s1", utr="")
    b = books([inv("A", date(2026, 5, 1)), inv("B", date(2026, 5, 2), amt="500")], [p1, p2],
              bank=[BankCredit(date(2026, 5, 12), "", D("126000"), "NEFT CR RAZORPAY SOFTWARE")])
    b.settlements = {"s1": Settlement("s1", D("126000"), "", date(2026, 5, 10))}
    r = close(b)
    assert set(r.closed) == {"A", "B"} and "s1" in r.banked


def test_a_utr_must_be_a_whole_token_in_the_narration():
    p = pay("p1", date(2026, 5, 10), "1000", ref="A", utr="1234")
    b = books([inv("A", date(2026, 5, 1))], [p], bank=[BankCredit(date(2026, 5, 12), "", D("84000"),
                                                                  "NEFT 99912345 OTHER PARTY")])
    assert (Code.NOT_IN_BANK, "A") in codes(close(b))


def test_payment_dates_are_ist_whatever_the_machine_zone():
    code = ("import sys; sys.path.insert(0, %r); from closebook.ingest import _day; print(_day(1793471400))"
            % str(ROOT))
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         env={**os.environ, "TZ": "UTC"}).stdout.strip()
    assert out == "2026-11-01"                                            # 00:00 IST on 1 November


def test_credit_notes_and_zero_invoices_are_not_chased():
    r = close(books([inv("CN1", date(2026, 5, 1), amt="-100")], []))
    assert (Code.UNPAID, "CN1") not in codes(r)


# --- importers -----------------------------------------------------------------------

@pytest.mark.parametrize("text,value", [
    ("1,23,456.00", "123456.00"), ("(1,234.00)", "-1234.00"), ("1234.00 Cr", "1234.00"),
    ("1234.00 Dr", "-1234.00"), ("Rs. 1,234", "1234.00"), ("₹1,234", "1234.00"), ("1.234,56", "1234.56")])
def test_amount_formats(text, value):
    assert parse_amount(text) == D(value)


@pytest.mark.parametrize("text", ["NaN", "Infinity", "12,345.675", "abc", "1e5"])
def test_bad_amounts_are_refused(text):
    with pytest.raises(ImportError_):
        parse_amount(text)


def test_dates_day_first_with_times_and_excel_serials():
    assert parse_date("46331") == date(2026, 11, 5)
    assert parse_date("05/11/2026 10:30") == date(2026, 11, 5)
    assert parse_date("2026-11-05T10:00:00") == date(2026, 11, 5)
    with pytest.raises(ImportError_):
        parse_date("12/31/2026")                                          # month first is not guessed


def test_invoice_csv_rules():
    ok = "Invoice Number,Date,Customer,Currency,Total\nA,01-05-2026,Mehta,INR,100\nB,01-05-2026,Acme,USD,50\n"
    a, b = import_invoices(ok)
    assert (a.country, b.country) == ("IN", "XX")                         # no country column: INR is domestic
    with pytest.raises(ImportError_, match="twice"):
        import_invoices(ok + "A,02-05-2026,Mehta,INR,200\n")
    with pytest.raises(ImportError_, match="three-letter"):
        import_invoices("Invoice Number,Date,Customer,Currency,Total\nA,01-05-2026,X,<BASE HREF=//x/>,100\n")
    with pytest.raises(ImportError_):
        import_invoices("Invoice Number,Date,Customer,Currency,Amount Due\nA,01-05-2026,X,USD,250\n")


def test_link_validation_and_targeted_undo(tmp_path):
    write_sample(tmp_path)
    s = Store(tmp_path)
    b = s.books()
    usd = next(p for p in b.payments if p.currency == "USD")
    eur = next(i for i in b.invoices if i.currency == "EUR")
    assert "own currency" in s.check_link(usd.payment_id, (eur.number,))
    assert "No invoice" in s.check_link(usd.payment_id, ("NOPE-1",))
    a = s.record(Decision("link", payment_id=usd.payment_id, invoices=("X",)))
    s.record(Decision("undo", payment_id=usd.payment_id, target=a.id))
    c = s.record(Decision("link", payment_id=usd.payment_id, invoices=("Y",)))
    s.record(Decision("undo", payment_id=usd.payment_id, target=a.id))       # undoing an old one again
    assert [d.id for d in s.active_decisions()] == [c.id]                    # the newer link survives


def test_a_half_written_decision_line_is_skipped(tmp_path):
    s = Store(tmp_path)
    s.init()
    (tmp_path / "decisions.jsonl").write_text('{"kind": "link", "payment_id": "p1", "invo')
    d = s.record(Decision("not_revenue", payment_id="p2"))
    assert [x.id for x in s.decisions()] == [d.id]


def test_uploads_are_kept_safely(tmp_path):
    s = Store(tmp_path)
    s.init()
    good = b"Invoice Number,Date,Customer,Currency,Total\nA,01-05-2026,X,USD,100\n"
    s.save_upload("invoices", "a.csv", good)
    s.save_upload("invoices", "b.csv", good)
    assert len(list((tmp_path / "previous").glob("invoices-*.csv"))) == 1   # the replaced file is kept
    dest = s.save_upload("bank", "..", b"Txn Date,Narration,Deposit Amt\n01/12/2026,NEFT CR RAZORPAY,100.00\n")
    assert dest.parent == tmp_path / "bank" and dest.suffix == ".csv"
    s.save_upload("bank", "copy.csv", b"Txn Date,Narration,Deposit Amt\n01/12/2026,NEFT CR RAZORPAY,100.00\n")
    assert len(s.bank()) == 1                                              # same statement twice counts once


# --- the web app ---------------------------------------------------------------------

def test_a_damaged_file_shows_a_page_not_a_dropped_connection(tmp_path):
    from closebook import web
    write_sample(tmp_path)
    app = web.App(tmp_path)
    (tmp_path / "config.json").write_text('{"luts": [')
    html = web.render(app, {"tab": "queue"})
    assert "could not be read" in html or "failed to import" in html


def test_queue_survives_names_with_digits_and_braces(tmp_path):
    from closebook import web
    write_sample(tmp_path)
    p = tmp_path / "invoices.csv"
    p.write_text(p.read_text().replace("Lumen Studio BV", "3M {{F1}} India").replace("Acme Inc", "Das Exports"))
    html = web.render(web.App(tmp_path), {"tab": "queue"})
    assert "3M (F1) India" in html or "3M ((F1)) India" in html
    assert "Das Exports" in html
