"""Company -> ticker mapping. Ambiguity is rejected, never guessed."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class TickerResolver:
    cik_to_tickers: dict[int, list[str]] = field(default_factory=dict)
    tradable: set[str] = field(default_factory=set)       # active, tradable symbols per broker asset list
    sectors: dict[str, str] = field(default_factory=dict)  # ticker -> sector (from a maintained map; unknown -> None)
    names: dict[str, str] = field(default_factory=dict)    # ticker -> registered company name (SEC company_tickers title)

    @classmethod
    def from_sec_company_tickers(cls, payload: dict, tradable: set[str], sectors: dict[str, str] | None = None) -> "TickerResolver":
        """payload = https://www.sec.gov/files/company_tickers.json  ({"0": {"cik_str": 320193, "ticker": "AAPL", ...}})"""
        m: dict[int, list[str]] = {}
        names: dict[str, str] = {}
        for row in payload.values():
            m.setdefault(int(row["cik_str"]), []).append(str(row["ticker"]).upper())
            if row.get("title"):
                names[str(row["ticker"]).upper()] = str(row["title"])
        return cls(m, set(tradable), sectors or {}, names)

    def from_cik(self, cik: int) -> tuple[str | None, str | None]:
        cands = sorted({t for t in self.cik_to_tickers.get(int(cik), [])})
        tradable = [t for t in cands if t in self.tradable] if self.tradable else cands
        if len(cands) == 0:
            return None, "no ticker for CIK"
        if len(tradable) == 0:
            return None, "ticker not tradable"
        if len(cands) > 1:
            return None, f"ambiguous ticker mapping ({','.join(cands)})"   # multiple share classes etc.
        return tradable[0], None

    def from_symbols(self, symbols: list[str]) -> tuple[str | None, str | None]:
        syms = sorted({s.upper() for s in symbols if s})
        if not syms:
            return None, "no ticker"
        if len(syms) > 1:
            return None, f"ambiguous: multiple tickers ({','.join(syms)})"
        if self.tradable and syms[0] not in self.tradable:
            return None, "ticker not tradable"
        return syms[0], None

    def sector(self, ticker: str) -> str | None:
        return self.sectors.get(ticker)
