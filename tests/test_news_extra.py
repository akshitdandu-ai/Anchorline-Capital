"""Fixture tests for the extra sources. FIXTURES ARE SYNTHETIC: live formats are unverified (hosts unreachable from the build sandbox)."""
from __future__ import annotations

import json
from decimal import Decimal as D

from app.news import extra
from app.news.tickers import TickerResolver

ATOM = """<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom">
<entry><title>4 - Example Robotics Inc (0001234567) (Issuer)</title><link href="https://www.sec.gov/Archives/edgar/data/1234567/000123456726000001/0001234567-26-000001-index.htm"/>
<id>urn:tag:sec.gov,2008:accession-number=0001234567-26-000001</id><updated>2026-12-16T15:00:00-05:00</updated></entry>
<entry><title>4 - Smith Jane (0009999999) (Reporting)</title><link href="https://www.sec.gov/Archives/edgar/data/9999999/000123456726000001/0001234567-26-000001-index.htm"/>
<id>urn:tag:sec.gov,2008:accession-number=0001234567-26-000001</id><updated>2026-12-16T15:00:00-05:00</updated></entry></feed>"""

F4 = """<ownershipDocument><issuer><issuerName>Example Robotics Inc</issuerName><issuerTradingSymbol>EXRB</issuerTradingSymbol></issuer>
<reportingOwner><reportingOwnerId><rptOwnerName>Smith Jane</rptOwnerName></reportingOwnerId>
<reportingOwnerRelationship><isDirector>0</isDirector><officerTitle>Chief Executive Officer</officerTitle></reportingOwnerRelationship></reportingOwner>
<nonDerivativeTable><nonDerivativeTransaction><transactionCoding><transactionCode>{code}</transactionCode></transactionCoding>
<transactionAmounts><transactionShares><value>{sh}</value></transactionShares><transactionPricePerShare><value>{px}</value></transactionPricePerShare>
<transactionAcquiredDisposedCode><value>{ad}</value></transactionAcquiredDisposedCode></transactionAmounts></nonDerivativeTransaction></nonDerivativeTable></ownershipDocument>"""


def test_form4_atom_keeps_one_issuer_entry_per_filing():
    items = extra.parse_form4_atom(ATOM)
    assert len(items) == 1 and items[0].cik == 1234567 and items[0].form_type == "4" and items[0].accession == "0001234567-26-000001"


def test_form4_only_large_open_market_purchases_count():
    ok = extra.parse_form4_xml(F4.format(code="P", sh="10000", px="42.50", ad="A"))
    assert ok and ok["symbol"] == "EXRB" and ok["usd"] == D("425000.00") and ok["role"] == "Chief Executive Officer"
    assert extra.parse_form4_xml(F4.format(code="P", sh="100", px="42.50", ad="A")) is None          # too small
    assert extra.parse_form4_xml(F4.format(code="S", sh="10000", px="42.50", ad="D")) is None        # a sale
    assert extra.parse_form4_xml(F4.format(code="A", sh="10000", px="42.50", ad="A")) is None        # a grant, not a purchase


def test_fetch_form4_end_to_end_with_fake_getter():
    index = '<a href="/Archives/edgar/data/1234567/000123456726000001/xslF345X05/form4.xml">x</a><a href="/Archives/edgar/data/1234567/000123456726000001/form4.xml">y</a>'

    def get(sid, url, headers=None):
        assert sid == "sec_form4"
        if "browse-edgar" in url:
            return 200, ATOM
        if url.endswith("-index.htm"):
            return 200, index
        assert "xsl" not in url
        return 200, F4.format(code="P", sh="10000", px="42.50", ad="A")
    items = extra.fetch_form4(get, "Test Agent")
    assert len(items) == 1 and items[0].symbols == ["EXRB"] and "bought $425,000" in items[0].headline and "transaction code P" in items[0].body


RSS = """<rss><channel>
<item><title>Example Robotics Inc. (NASDAQ: EXRB) announces record quarter</title><link>https://www.prnewswire.com/news-releases/a.html</link><description>Revenue rose 31%.</description><pubDate>Wed, 16 Dec 2026 12:00:00 GMT</pubDate></item>
<item><title>Two firms (NYSE: AAA) and (NASDAQ: BBB) merge</title><link>https://www.prnewswire.com/news-releases/b.html</link><description>x</description><pubDate>Wed, 16 Dec 2026 12:00:00 GMT</pubDate></item>
<item><title>No ticker mentioned here</title><link>https://www.prnewswire.com/news-releases/c.html</link><description>x</description><pubDate>Wed, 16 Dec 2026 12:00:00 GMT</pubDate></item>
</channel></rss>"""


def test_prnewswire_needs_exactly_one_exchange_ticker():
    items = extra.parse_prnewswire(RSS)
    assert [i.symbols for i in items] == [["EXRB"]]


def test_finnhub_single_related_symbol_only_and_epoch_time():
    items = extra.parse_finnhub([{"id": 1, "headline": "H", "url": "https://x.com/a", "datetime": 1797426000, "related": "EXRB", "source": "Yahoo", "summary": "s"},
                                 {"id": 2, "headline": "H2", "url": "https://x.com/b", "datetime": 1797426000, "related": "AAA,BBB"},
                                 {"id": 3, "headline": "H3", "url": "https://x.com/c", "datetime": 1797426000, "related": ""}])
    assert len(items) == 1 and items[0].symbols == ["EXRB"] and items[0].published_at.tzinfo is not None


def test_fda_company_name_match_is_unique_or_nothing():
    payload = {"0": {"cik_str": 1, "ticker": "PFE", "title": "PFIZER INC"}, "1": {"cik_str": 2, "ticker": "AMGN", "title": "AMGEN INC"}}
    r = TickerResolver.from_sec_company_tickers(payload, {"PFE", "AMGN"})
    assert extra.symbol_from_company_text(r, "FDA approves new therapy from Pfizer for adults") == "PFE"
    assert extra.symbol_from_company_text(r, "FDA approves therapies from Pfizer and Amgen") is None      # two companies: ambiguous
    assert extra.symbol_from_company_text(r, "FDA warns consumers about contaminated products") is None
