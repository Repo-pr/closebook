"""A read-only static copy of the demo, for GitHub Pages: judges click a link instead of installing.

    closebook site --out site

Renders the demo month with the real page code, following every in-app link
from the Overview (queue filters, client pages, the example questions on Ask)
so each one is a file, then rewrites links to those files. Buttons are shown
but switched off, and a banner says how to run the live app. The CA pack (with
the Tally files) is built and copied, so it can be downloaded from the page.
Two simulated payment links are created first, so the chase feature is
visible; they point at pay.example and are labelled simulated.

Nothing here is real data: the demo is synthetic, generated from a seed.
"""

from __future__ import annotations

import hashlib
import re
import shutil
from html import unescape
from pathlib import Path
from urllib.parse import parse_qsl, urlparse

from . import web

MAX_PAGES = 300
HREF = re.compile(r'href="(/[^"]*)"')


def _name(q: dict) -> str:
    tab = q.get("tab", "overview")
    rest = {k: v for k, v in q.items() if k != "tab"}
    base = "index" if tab == "overview" else tab
    if not rest:
        return f"{base}.html"
    raw = "&".join(f"{k}={v}" for k, v in sorted(rest.items()))
    slug = re.sub(r"[^a-z0-9]+", "-", raw.lower()).strip("-")[:40]
    return f"{base}-{slug}-{hashlib.sha1(raw.encode()).hexdigest()[:6]}.html"


def _query(href: str) -> dict | None:
    u = urlparse(unescape(href))
    if u.path != "/":
        return None
    q = dict(parse_qsl(u.query))
    q.pop("msg", None)
    q.pop("err", None)
    return q


def _prepare(app: web.App) -> None:
    from .analytics import open_amounts
    from .chase import create
    from .forecast import forecast
    from .models import Code
    from .pack import build
    b, r = app.books_close()
    fc = {e.invoice: e for e in forecast(b, r).items}
    unpaid = [e.subject for e in r.exceptions if e.code == Code.UNPAID]
    picks = [next((n for n in unpaid if fc.get(n) and fc[n].not_due), None),
             next((n for n in unpaid if fc.get(n) and not fc[n].not_due and fc[n].expected), None)]
    opened = open_amounts(b, r)
    inv = {i.number: i for i in b.invoices}
    for n in [p for p in picks if p]:
        create(app.store.root, inv[n], opened[n], None)
    build(app.store.books(as_of=app.as_of), app.store.root / "pack",
          tally_ledgers=app.store.config().get("tally"), config=app.store.config(),
          decisions=app.store.active_decisions())


MARK = ".closebook-site"


def build_site(out: Path) -> int:
    """Write the site into `out`. An existing folder is replaced only if this command made it."""
    out = Path(out)
    if out.exists():
        if not out.is_dir() or (any(out.iterdir()) and not (out / MARK).exists()):
            raise ValueError(f"{out} exists and was not made by `closebook site`; choose a new or empty folder")
        if out.resolve() in (Path.cwd().resolve(), *Path.cwd().resolve().parents):
            raise ValueError(f"{out} is the current folder or above it; choose a folder inside it")
        shutil.rmtree(out)
    out.mkdir(parents=True)
    (out / MARK).write_text("Written by `closebook site`; the next run may replace this folder.\n", encoding="utf-8")
    web.STATIC = True
    app = web.App(None, demo=True)
    try:
        _prepare(app)
        todo, done = [{"tab": "overview"}], {}
        for t, _ in [("queue", 0), ("clients", 0), ("ask", 0), ("closed", 0), ("data", 0), ("pack", 0), ("log", 0)]:
            todo.append({"tab": t})
        while todo and len(done) < MAX_PAGES:
            q = todo.pop(0)
            name = _name(q)
            if name in done:
                continue
            html = web.render(app, q)
            done[name] = html
            for href in HREF.findall(html):
                nq = _query(href)
                if nq is not None and _name(nq) not in done:
                    todo.append(nq)

        def link(m: re.Match) -> str:
            href = m.group(1)
            if href.startswith("/pack/"):
                return f'href="pack/{href[len("/pack/"):]}"'
            q = _query(href)
            if q is None:
                return m.group(0)
            name = _name(q)
            return f'href="{name if name in done else _name({"tab": q.get("tab", "overview")})}"'

        for name, html in done.items():
            html = html.replace(web.TOKEN, "")          # forms are inert here; no token needs to leave the run
            (out / name).write_text(HREF.sub(link, html), encoding="utf-8")
        (out / "app.js").write_text(web.JS, encoding="utf-8")
        (out / ".nojekyll").write_text("", encoding="utf-8")
        pack = app.store.root / "pack"
        (out / "pack").mkdir()
        for f in sorted(pack.glob("*")):
            shutil.copy(f, out / "pack" / f.name)
        return len(done)
    finally:
        web.STATIC = False
        if app.tmp:
            shutil.rmtree(app.tmp, ignore_errors=True)
