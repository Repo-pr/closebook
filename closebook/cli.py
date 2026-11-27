"""closebook — month-end close for Indian exporters paid through Razorpay.

    closebook init                       create ./data with a config
    closebook sample                     fill ./data with a synthetic month to try it on
    closebook lut add ARN FROM TO        record a Letter of Undertaking
    closebook import invoices|bank|fira FILE
    closebook sync --from D --to D       pull payments, settlements, recon from Razorpay
    closebook close [--as-of D]          run the close, print the queue
    closebook resolve link PAY INV[,INV] | not-revenue PAY | accept CODE SUBJECT | undo ...
    closebook chase INVOICE [--cancel]   create (or cancel) a Razorpay payment link for an open invoice
    closebook links                      payment links, refreshed from Razorpay
    closebook collect                    who to chase today, at which stage
    closebook pack [--out DIR]           the CA pack (with Tally XML)
    closebook webhook [--port N]         receive Razorpay webhooks (signature-checked; nothing else served)
    closebook site [--out DIR]           a read-only static copy of the demo, for GitHub Pages
    closebook web [--demo]               the queue in a browser
    closebook scorecard                  accuracy on seeded synthetic batches
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

from .models import Decision
from .reconcile import close
from .store import ImportError_, Store, write_sample


def _d(s: str) -> date:
    return date.fromisoformat(s)


def _store(a) -> Store:
    return Store(Path(a.data))


def cmd_init(a):
    s = _store(a)
    s.init()
    print(f"Created {s.root}. Next: closebook lut add ..., closebook import invoices FILE, closebook sync ...")


def cmd_sample(a):
    write_sample(Path(a.data), seed=a.seed)
    print(f"Wrote a synthetic month to {a.data} (not real payments). Try: closebook close --as-of 2026-11-30")


def cmd_lut(a):
    _store(a).add_lut(a.arn, _d(a.start), _d(a.end))
    print(f"LUT {a.arn}: {a.start} to {a.end}")


def cmd_import(a):
    p = Path(a.file)
    dest = _store(a).save_upload({"invoices": "invoices", "bank": "bank", "fira": "fira", "rates": "rates"}[a.kind],
                                 p.name, p.read_bytes())
    print(f"Imported {p.name} -> {dest}")


def cmd_sync(a):
    from .sync import http_getter, keys_from_env, mode, sync
    kid, sec = keys_from_env(Path(a.env))
    print(f"Razorpay {mode(kid)} mode, {a.start} to {a.end}")
    added = sync(Path(a.data) / "razorpay", http_getter(kid, sec), _d(a.start), _d(a.end))
    print("new:", ", ".join(f"{k} {v}" for k, v in added.items()))


def cmd_close(a):
    s = _store(a)
    b = s.books(as_of=_d(a.as_of) if a.as_of else None)
    r = close(b)
    q = Counter(e.code.value for e in r.exceptions)
    print(f"{len(b.invoices)} invoices · {len(r.closed)} closed · {len(b.payments)} payments · "
          f"{len(r.accepted)} signed off · {len(r.excluded)} excluded")
    for code, n in sorted(q.items()):
        print(f"  {code:22} {n}")
    if a.verbose:
        for e in sorted(r.exceptions, key=lambda e: (e.code.value, e.subject)):
            print(f"{e.code.value:22} {e.subject:18} {e.detail}")


def cmd_resolve(a):
    s = _store(a)
    if a.what == "link":
        if len(a.args) != 2:
            sys.exit("closebook resolve link PAYMENT_ID INVOICE[,INVOICE...]")
        d = Decision("link", payment_id=a.args[0], invoices=tuple(x.strip() for x in a.args[1].split(",") if x.strip()),
                     note=a.note, by=a.by)
        problem = s.check_link(d.payment_id, d.invoices)
        if problem:
            sys.exit(f"closebook: {problem}")
    elif a.what == "not-revenue":
        d = Decision("not_revenue", payment_id=a.args[0], note=a.note, by=a.by)
    elif a.what == "accept":
        d = Decision("accept", code=a.args[0], subject=a.args[1], note=a.note, by=a.by)
    elif a.what == "undo":
        key = (a.args[0], "", "") if len(a.args) == 1 else ("", a.args[0], a.args[1])
        live = [x for x in s.active_decisions() if (x.payment_id, x.code, x.subject) == key
                or (len(a.args) == 1 and x.payment_id == a.args[0])]
        if not live:
            sys.exit("closebook: nothing in force to undo for that")
        t = live[-1]
        d = Decision("undo", payment_id=t.payment_id, code=t.code, subject=t.subject, target=t.id)
    else:
        sys.exit(f"unknown: {a.what}")
    if d.kind in ("link", "not_revenue", "accept", "undo"):
        from .period import touches_locked, undo_touches_locked
        b0 = s.books()
        r0 = close(b0)
        live = s.active_decisions()
        m = (undo_touches_locked(b0, live, next((x for x in live if x.id == d.target), None), r0)
             if d.kind == "undo" else touches_locked(b0, live, d.payment_id, d.invoices, d.subject, r0))
        if m:
            sys.exit(f"closebook: {m} is locked; unlock it first (closebook resolve undo ... on the lock, or the Close tab)")
    s.record(d)
    print(f"Recorded {d.kind}. Run closebook close to see the effect.")


def cmd_pack(a):
    from .pack import build
    s = _store(a)
    res = build(s.books(as_of=_d(a.as_of) if a.as_of else None), Path(a.out), tally_ledgers=s.config().get("tally"),
                tally_from=_d(a.tally_from) if a.tally_from else None, config=s.config(),
                decisions=s.active_decisions())
    print((Path(a.out) / "summary.md").read_text(encoding="utf-8"))
    print(f"Wrote {a.out}: {len(res.closed)} closed, {len(res.exceptions)} in the queue")


def _caller(a):
    from .chase import caller_from_env
    return caller_from_env(Path(a.env))


def cmd_chase(a):
    from .analytics import open_amounts
    from .chase import cancel, create
    from .draft import draft_for
    s = _store(a)
    if a.cancel:
        call, _ = (None, "") if a.simulate else _caller(a)
        l = cancel(s.root, a.invoice, call)
        print(f"Cancelled {l.link_id} for {l.invoice}")
        return
    b = s.books(as_of=_d(a.as_of) if a.as_of else None)
    r = close(b)
    inv = next((i for i in b.invoices if i.number == a.invoice), None)
    if inv is None:
        sys.exit(f"closebook: no invoice {a.invoice}")
    blocked = [x for x in b.attempts if x.invoice_ref == inv.number
               and x.error_reason == "international_transaction_not_allowed"]
    if blocked and inv.currency != "INR":
        print(f"Warning: Razorpay refused {len(blocked)} payment(s) on this invoice "
              "(international_transaction_not_allowed); this link will fail the same way until "
              "international payments are enabled on the account.")
    call, kid = (None, "") if a.simulate else _caller(a)
    l, new = create(s.root, inv, open_amounts(b, r).get(inv.number, 0), call, kid,
                    bool(s.config().get("allow_live_links")))
    print(f"{'Created' if new else 'Reused'} {l.link_id}: {l.url} ({l.currency} {l.amount}, reference {l.reference})")
    b = s.books(as_of=b.as_of)
    r = close(b)
    from .forecast import forecast
    not_due = {x.invoice for x in forecast(b, r).items if x.not_due}
    for e in r.exceptions:
        if e.subject == inv.number and e.code.value in ("UNPAID", "PARTIAL_PAYMENT"):
            d = draft_for(e, b, not_due=e.code.value == "UNPAID" and inv.number in not_due, res=r)
            print(f"\nDraft to {d.to} (not sent): {d.title}\n\n{d.body}")
            break


def cmd_links(a):
    from .chase import load, refresh, to_cancel
    s = _store(a)
    if not a.offline:
        call, _ = _caller(a)
        print(f"refreshed: {refresh(s.root, call)} changed")
    b = s.books()
    stale = {l.invoice for l in to_cancel(load(s.root), b, close(b))}
    for l in load(s.root).values():
        print(f"{l.invoice:18} {l.status:15} {l.currency} {l.amount:>12} {l.url}"
              + ("   <- invoice no longer open: cancel" if l.invoice in stale else ""))


def cmd_collect(a):
    from .collect import schedule
    s = _store(a)
    b = s.books(as_of=_d(a.as_of) if a.as_of else None)
    items = schedule(b, close(b), b.log)
    today = [x for x in items if x.action_on <= b.as_of]
    print(f"{len(today)} collection action(s) due on {b.as_of}:")
    for x in today:
        print(f"  {x.stage:10} {x.invoice:18} {x.client[:28]:28} {x.currency} {x.open:>12}  {x.action}")


def cmd_webhook(a):
    from .webhook import serve_webhook
    serve_webhook(Path(a.data), Path(a.env), a.host, a.port)


def cmd_site(a):
    from .site import build_site
    n = build_site(Path(a.out))
    print(f"Wrote {n} pages to {a.out}. Open {a.out}/index.html, or publish the folder with GitHub Pages.")


def cmd_web(a):
    from .web import serve
    serve(Path(a.data), host=a.host, port=a.port, demo=a.demo, env_root=Path(a.env))


def cmd_scorecard(a):
    from .scorecard import markdown, run
    print(markdown(run(a.n, [int(x) for x in a.seeds.split(",")])))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="closebook", description=__doc__.split("\n")[0])
    ap.add_argument("--data", default="data", help="data folder (default ./data)")
    ap.add_argument("--env", default=".", help="folder holding .env (default .)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init").set_defaults(f=cmd_init)
    p = sub.add_parser("sample"); p.add_argument("--seed", type=int, default=7); p.set_defaults(f=cmd_sample)
    p = sub.add_parser("lut"); p.add_argument("op", choices=["add"]); p.add_argument("arn")
    p.add_argument("start"); p.add_argument("end"); p.set_defaults(f=cmd_lut)
    p = sub.add_parser("import"); p.add_argument("kind", choices=["invoices", "bank", "fira", "rates"])
    p.add_argument("file"); p.set_defaults(f=cmd_import)
    today = date.today()
    p = sub.add_parser("sync"); p.add_argument("--from", dest="start", default=(today - timedelta(days=60)).isoformat())
    p.add_argument("--to", dest="end", default=today.isoformat()); p.set_defaults(f=cmd_sync)
    p = sub.add_parser("close"); p.add_argument("--as-of"); p.add_argument("-v", "--verbose", action="store_true")
    p.set_defaults(f=cmd_close)
    p = sub.add_parser("resolve"); p.add_argument("what", choices=["link", "not-revenue", "accept", "undo"])
    p.add_argument("args", nargs="+"); p.add_argument("--note", default=""); p.add_argument("--by", default="")
    p.set_defaults(f=cmd_resolve)
    p = sub.add_parser("chase"); p.add_argument("invoice"); p.add_argument("--cancel", action="store_true")
    p.add_argument("--simulate", action="store_true", help="record a pay.example link; no keys, no Razorpay call")
    p.add_argument("--as-of"); p.set_defaults(f=cmd_chase)
    p = sub.add_parser("collect"); p.add_argument("--as-of"); p.set_defaults(f=cmd_collect)
    p = sub.add_parser("links"); p.add_argument("--offline", action="store_true", help="do not call Razorpay")
    p.set_defaults(f=cmd_links)
    p = sub.add_parser("webhook"); p.add_argument("--port", type=int, default=8766)
    p.add_argument("--host", default="127.0.0.1"); p.set_defaults(f=cmd_webhook)
    p = sub.add_parser("site"); p.add_argument("--out", default="site"); p.set_defaults(f=cmd_site)
    p = sub.add_parser("pack"); p.add_argument("--out", default="out/pack"); p.add_argument("--as-of")
    p.add_argument("--tally-from", help="first date of Tally vouchers: the day after your last import")
    p.set_defaults(f=cmd_pack)
    p = sub.add_parser("web"); p.add_argument("--port", type=int, default=8765)
    p.add_argument("--host", default="127.0.0.1"); p.add_argument("--demo", action="store_true")
    p.set_defaults(f=cmd_web)
    p = sub.add_parser("scorecard"); p.add_argument("--n", type=int, default=120)
    p.add_argument("--seeds", default="1,2,3,4,5"); p.set_defaults(f=cmd_scorecard)
    a = ap.parse_args(argv)
    try:
        a.f(a)
    except (ImportError_, ValueError, FileNotFoundError) as e:
        sys.exit(f"closebook: {e}")
    except Exception as e:  # noqa: BLE001 - a clean message for sync errors and the like
        if type(e).__name__ in ("SyncError", "ChaseError", "WebhookError"):
            sys.exit(f"closebook: {e}")
        raise


if __name__ == "__main__":
    main()
