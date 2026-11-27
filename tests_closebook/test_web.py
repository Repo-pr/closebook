"""The web app, through real HTTP, on a demo (temporary, synthetic) data folder."""
import threading
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.server import ThreadingHTTPServer

import pytest

from closebook import web
from closebook.reconcile import close


@pytest.fixture()
def site():
    app = web.App(None, demo=True)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), web.make_handler(app))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield app, f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def post(url, path, data, token=None):
    data = {"token": web.TOKEN if token is None else token, **data}
    req = urllib.request.Request(url + path, data=urllib.parse.urlencode(data).encode(), method="POST")
    try:
        r = urllib.request.build_opener(NoRedirect).open(req)
        return r.status, r.headers.get("Location", "")
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Location", "")


def upload(url, kind, name, content: bytes):
    b = uuid.uuid4().hex
    body = (f"--{b}\r\nContent-Disposition: form-data; name=\"token\"\r\n\r\n{web.TOKEN}\r\n"
            f"--{b}\r\nContent-Disposition: form-data; name=\"kind\"\r\n\r\n{kind}\r\n"
            f"--{b}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{name}\"\r\n"
            f"Content-Type: text/csv\r\n\r\n").encode() + content + f"\r\n--{b}--\r\n".encode()
    req = urllib.request.Request(url + "/upload", data=body, method="POST",
                                 headers={"Content-Type": f"multipart/form-data; boundary={b}"})
    try:
        r = urllib.request.build_opener(NoRedirect).open(req)
        return r.status, r.headers.get("Location", "")
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Location", "")


def get(url):
    return urllib.request.urlopen(url).read().decode()


def test_every_tab_renders(site):
    app, url = site
    for tab in ("overview", "queue", "clients", "ask", "closed", "data", "pack", "log"):
        body = get(f"{url}/?tab={tab}")
        assert "Closebook" in body and "{{" not in body
        assert body.count("<script") == 1 and '<script src="/app.js" defer></script>' in body
    assert "Harbour &amp; Co" in get(f"{url}/?tab=closed") + get(f"{url}/?tab=queue")


def test_resolving_an_ambiguous_payment_through_the_page(site):
    app, url = site
    b, r, _ = app.run()
    amb = next(e for e in r.exceptions if e.code.value == "AMBIGUOUS_MATCH")
    assert post(url, "/resolve", {"kind": "link", "payment_id": amb.subject,
                                  "invoices": amb.candidates[0]})[0] == 303
    _, r2, _ = app.run()
    assert amb.subject not in {e.subject for e in r2.exceptions}
    assert amb.subject in get(f"{url}/?tab=log")


def test_token_and_bad_input(site):
    app, url = site
    assert post(url, "/resolve", {"kind": "link", "payment_id": "x", "invoices": "y"}, token="no")[0] == 403
    assert post(url, "/resolve", {"kind": "send_email"})[0] == 400
    assert post(url, "/resolve", {"kind": "link", "payment_id": "x", "invoices": ""})[0] == 400


def test_upload_good_and_bad(site):
    app, url = site
    good = b"Txn Date,Narration,Deposit Amt\n01/12/2026,NEFT CR RAZORPAY,100.00\n"
    code, loc = upload(url, "bank", "dec.csv", good)
    assert code == 303 and "msg=" in loc
    code, loc = upload(url, "bank", "junk.csv", b"a,b\n1,2\n")
    assert code == 303 and "err=" in loc
    assert not (app.store.root / "bank" / "junk.csv").exists()


def test_lut_and_pack_download(site):
    app, url = site
    assert post(url, "/lut", {"arn": "AD-NEW", "start": "2027-04-01", "end": "2028-03-31"})[0] == 303
    assert "AD-NEW" in get(f"{url}/?tab=data")
    assert post(url, "/pack", {})[0] == 303
    csv_text = get(f"{url}/pack/gstr1_exports.csv")
    assert csv_text.startswith("Export Type,Invoice Number")
    with pytest.raises(urllib.error.HTTPError):
        urllib.request.urlopen(f"{url}/pack/..%2F..%2Fconfig.json")


def test_sync_is_off_in_demo(site):
    app, url = site
    code, loc = post(url, "/sync", {"start": "2026-11-01", "end": "2026-11-30"})
    assert code == 303 and "err=" in loc


def test_ask_page_and_filters(site):
    app, url = site
    body = get(f"{url}/?tab=ask&q=" + urllib.parse.quote("How much did we pay Razorpay in fees?"))
    assert "Razorpay charged INR" in body and "keyword matching" in body
    allq = get(f"{url}/?tab=queue")
    calls = get(f"{url}/?tab=queue&g=calls")
    assert "AMBIGUOUS_MATCH" in calls
    assert calls.count('class="item') < allq.count('class="item')
    assert "Suggested:" in calls
    one = get(f"{url}/?tab=queue&q=nothing-matches-this")
    assert "Try another filter" in one


def test_script_is_same_origin_only(site):
    app, url = site
    r = urllib.request.urlopen(url + "/")
    csp = r.headers["Content-Security-Policy"]
    assert "script-src 'self'" in csp and "unsafe-inline" not in csp.split("script-src")[1]
    assert "clipboard" in get(url + "/app.js")


def test_overview_shows_the_cash_forecast(site):
    app, url = site
    body = get(f"{url}/?tab=overview")
    assert "Cash expected in" in body and "Expected in the next 30 days" in body and "aria-label=\"Cash expected\"" in body
    assert "not due yet" in get(f"{url}/?tab=queue&g=chase")


def test_chase_creates_one_simulated_link_in_the_demo(site):
    app, url = site
    b, r, _ = app.run()
    n = next(e.subject for e in r.exceptions if e.code.value == "UNPAID")
    code, loc = post(url, "/chase", {"invoice": n})
    assert code == 303 and "simulated" in urllib.parse.unquote(loc)
    post(url, "/chase", {"invoice": n})                                           # double click
    from closebook.chase import load
    assert list(load(app.store.root)) == [n]
    page = get(f"{url}/?tab=queue&q={n}")
    assert "https://pay.example/" + n in page and "simulated in the demo" in page
    assert "pay.example" in get(f"{url}/?tab=data")
    assert post(url, "/chase", {"invoice": "NOPE"})[0] == 400
    assert post(url, "/chase", {"invoice": n}, token="bad")[0] == 403
    assert post(url, "/chase/cancel", {"invoice": n})[0] == 303
    assert load(app.store.root)[n].status == "cancelled"


def test_pack_has_tally_xml(site):
    app, url = site
    post(url, "/pack", {})
    r = urllib.request.urlopen(f"{url}/pack/tally_vouchers.xml")
    assert r.headers["Content-Type"] == "application/xml" and b"<TALLYREQUEST>Import Data" in r.read()


def test_static_site_is_self_contained_and_read_only(tmp_path):
    import re
    from closebook.site import build_site
    n = build_site(tmp_path / "site")
    site = tmp_path / "site"
    pages = sorted(site.glob("*.html"))
    assert n == len(pages) >= 20 and (site / "index.html").exists() and (site / "app.js").exists()
    assert (site / "pack" / "tally_vouchers.xml").exists()
    for p in pages:
        html = p.read_text(encoding="utf-8")
        assert 'href="/' not in html and 'src="/' not in html                    # works from any sub-path
        for href in re.findall(r'href="([^"#:]+)"', html):
            assert (site / href).exists(), (p.name, href)                         # no dead in-app links
        assert web.TOKEN not in html                                              # no live token leaks out
        assert "read-only snapshot" in html
        for b in re.findall(r"<button[^>]*>", html):
            assert "disabled" in b or "data-copy" in b                           # nothing pretends to work
    assert "pay.example" in (site / "data.html").read_text(encoding="utf-8")
    assert web.STATIC is False


def test_requests_for_another_host_are_refused(site):
    app, url = site
    req = urllib.request.Request(url + "/?tab=queue", headers={"Host": "attacker.example"})
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req)
    assert e.value.code == 421
    port = url.rsplit(":", 1)[1]
    req = urllib.request.Request(url + "/chase", method="POST", headers={"Host": f"attacker.example:{port}"},
                                 data=urllib.parse.urlencode({"token": web.TOKEN, "invoice": "x"}).encode())
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req)
    assert e.value.code == 421
    assert "Closebook" in get(f"http://localhost:{port}/?tab=overview")


def test_site_refuses_to_replace_a_folder_it_did_not_make(tmp_path):
    from closebook.site import build_site
    keep = tmp_path / "data"
    keep.mkdir()
    (keep / "invoices.csv").write_text("precious")
    with pytest.raises(ValueError, match="not made by"):
        build_site(keep)
    assert (keep / "invoices.csv").read_text() == "precious"
    out = tmp_path / "site"
    build_site(out)
    build_site(out)                                                               # its own output: replaced
    assert (out / "index.html").exists()


def test_malformed_requests_get_answers_not_dropped_connections(site):
    import http.client
    app, url = site
    host, port = url.rsplit("/", 1)[1].split(":")
    for length, body in (("-1", b"x" * 10), ("abc", b"")):
        c = http.client.HTTPConnection(host, int(port), timeout=10)
        c.putrequest("POST", "/upload")
        c.putheader("Content-Length", length)
        c.putheader("Content-Type", "application/x-www-form-urlencoded")
        c.endheaders()
        c.send(body)
        r = c.getresponse()
        assert r.status == 303 and "err=" in r.getheader("Location")
    big = b"x" * (web.MAX_UPLOAD + 10)
    code, loc = upload(url, "bank", "big.csv", big)
    assert code == 303 and "too%20large" in loc
    code, loc = upload(url, "invoices", "x.csv",
                       b"Invoice Number,Date,Customer,Currency,Total\nA,01-05-2026,X,<BASE HREF=//x/>,100\n")
    assert code == 303 and "err=" in loc and "<BASE" not in get(f"{url}/?tab=overview")
    code, loc = post(url, "/resolve", {"kind": "link", "payment_id": "nope", "invoices": "NOPE-1"})
    assert code == 303 and "err=" in loc
    r = urllib.request.urlopen(url + "/")
    assert "base-uri 'none'" in r.headers["Content-Security-Policy"]


def test_new_tabs_and_their_actions(site):
    app, url = site
    for tab, text in (("collect", "actions due today"), ("close", "Close checklist"),
                      ("controls", "Razorpay audit"), ("overview", "GST refund this quarter")):
        assert text in get(f"{url}/?tab={tab}")
    b, r = app.books_close()
    from closebook.collect import schedule
    x = next(i for i in schedule(b, r) if i.stage != "escalate")
    assert post(url, "/resolve", {"kind": "sent", "code": x.stage, "subject": x.invoice})[0] == 303
    assert post(url, "/resolve", {"kind": "sent", "code": "shout", "subject": x.invoice})[0] == 400
    code, loc = post(url, "/resolve", {"kind": "promise", "subject": x.invoice, "note": "not a date"})
    assert "err=" in loc
    assert post(url, "/resolve", {"kind": "promise", "subject": x.invoice, "note": "2026-12-15"})[0] == 303
    page = get(f"{url}/?tab=collect")
    assert "promised by 15 Dec 2026" in page
    # lock a month: links touching it are refused until it is unlocked
    amb = next(e for e in r.exceptions if e.code.value == "AMBIGUOUS_MATCH")
    p = next(p for p in b.payments if p.payment_id == amb.subject)
    m = p.created.strftime("%Y-%m")
    assert post(url, "/resolve", {"kind": "lock", "subject": m})[0] == 303
    code, loc = post(url, "/resolve", {"kind": "link", "payment_id": amb.subject, "invoices": amb.candidates[0]})
    assert "locked" in urllib.parse.unquote(loc)
    lock = next(d for d in app.store.active_decisions() if d.kind == "lock")
    post(url, "/resolve", {"kind": "undo", "subject": m, "target": lock.id})
    code, loc = post(url, "/resolve", {"kind": "link", "payment_id": amb.subject, "invoices": amb.candidates[0]})
    assert "err=" not in loc
    code, loc = post(url, "/resolve", {"kind": "signoff", "subject": m, "note": ""})
    assert "err=" in loc
    code, loc = post(url, "/resolve", {"kind": "signoff", "subject": "2026-11", "note": "CA Rao"})
    loc = urllib.parse.unquote_plus(loc)
    assert code == 303 and "signed off, with" in loc and "still open" in loc     # recorded, and said out loud
    assert any(d.kind == "signoff" and d.subject == "2026-11" for d in app.store.active_decisions())
    assert "Statement 3" in get(f"{url}/?tab=controls&from=2026-04-01&to=2026-06-30")
