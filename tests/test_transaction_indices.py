"""Locating the transaction-id key indices in X's x-web build (tweety.transaction.TransactionGenerator.get_indices).

No network: httpx.get is replaced with a small fake site that has the shape X served on 2026-12-11.

    pytest tests/test_transaction_indices.py
"""

import os
import sys

import bs4
import httpx
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import tweety.transaction as t  # noqa: E402

BASE = "https://abs.twimg.com/x-web/x-web/"
ENTRY = BASE + "entry-client-AAAA.js"
MODULE_JS = "x(e[12],16),y(e[4],16),z(e[36],16),w(e[2],16)"  # the indices, as the real module writes them
SITE = {
    ENTRY: 'import"./assets/small.js";import{a}from"./assets/big.js";',
    BASE + "assets/small.js": "export const a=1;",
    # The bundle that sets the header loads the module with a dynamic import in backticks.
    BASE + "assets/big.js": "h.set(`x-client-transaction-id`,r);var f=()=>import(`./module.js`).then(e=>e.default());"
    "var g=()=>import(`./other.js`).then(e=>({default:e.X}));",
    BASE + "assets/module.js": MODULE_JS,
    BASE + "assets/other.js": "export const X=1;",
}


@pytest.fixture
def site(monkeypatch):
    """The fake site. Returns the list of fetched file names."""
    calls = []

    def fake_get(url, **kw):
        calls.append(url.rsplit("/", 1)[1])
        body = SITE.get(url)
        return httpx.Response(200, text=body) if body is not None else httpx.Response(404, text="missing")

    monkeypatch.setattr(httpx, "get", fake_get)
    monkeypatch.setattr(t, "_INDICES_BY_BUILD", {})
    return calls


def indices(html):
    g = object.__new__(t.TransactionGenerator)
    soup = bs4.BeautifulSoup(html, "lxml")
    g.home_page_html = soup
    return g.get_indices(soup)


def page(name_lists=()):
    def name_list(names):
        quoted = ",".join(f'"{n}"' for n in names)
        return f'<script>[{quoted}].forEach(function(name){{var href="{BASE}assets/"+name+".js";}});</script>'

    lists = "".join(name_list(names) for names in name_lists)
    return f'<html><head>{lists}<script type="module" src="{ENTRY}"></script></head></html>'


def test_logged_out_page_follows_the_entry_scripts_imports(site):
    assert indices(page()) == (12, [4, 36, 2])
    assert site == ["entry-client-AAAA.js", "small.js", "big.js", "module.js"]  # other.js is never needed


def test_logged_in_page_with_long_name_lists_that_include_the_module(site):
    # The logged-in page also lists dozens of asset names, the module's own among them. Two earlier versions
    # failed here: the lists used up the fetch budget, then the module was skipped as "already seen".
    lists = [[f"N{i:07d}" for i in range(60)], ["module", "small"] + [f"M{i:07d}" for i in range(60)]]
    assert indices(page(lists)) == (12, [4, 36, 2])
    # The entry script comes first and the module right after the bundle that imports it: a handful of
    # fetches, none of the 120 listed names.
    assert site[0] == "entry-client-AAAA.js" and site[-2:] == ["big.js", "module.js"] and len(site) <= 4


def test_a_second_session_on_the_same_build_downloads_nothing(site):
    assert indices(page()) == (12, [4, 36, 2])
    fetched = len(site)
    assert indices(page([["N0000001"]])) == (12, [4, 36, 2]) and len(site) == fetched


def test_a_page_without_the_module_fails_with_the_known_message(site, monkeypatch):
    monkeypatch.setitem(SITE, BASE + "assets/module.js", "nothing here")
    with pytest.raises(Exception, match="animation key indices"):
        indices(page())
