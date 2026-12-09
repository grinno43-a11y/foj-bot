"""data/symbol_catalog.py

Universal instrument catalog backed by the LIVE MT5 terminal.

The Dukascopy python-package index is gone. The universe is now
mt5.symbols_get() — whatever your logged-in broker actually offers.
"instrument" means the BROKER SYMBOL NAME (e.g. USATECH.IDX).

Public surface preserved for handlers / ai.instruments / watchlist_manager:
    CATEGORIES, total_instruments(), browse(), search(), resolve(),
    register(), unregister(), category_of(), full_map(),
    DUPLICATE_ALIASES, Resolution
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

_OVERLAY_FILE = Path("data/symbol_overrides.json")

# Canonical short name -> broker symbol hints. resolve() still verifies
# against the live terminal before committing anything.
CANONICAL_MAP: dict[str, str] = {
    "NAS100": "USATECH.IDX", "US100": "USATECH.IDX", "USTECH": "USATECH.IDX",
    "SP500": "USA500.IDX", "US500": "USA500.IDX", "SPX": "USA500.IDX",
    "US30": "USA30.IDX", "DJ30": "USA30.IDX", "DOW": "USA30.IDX",
    "GER40": "DEU.IDX", "GER30": "DEU.IDX", "DAX": "DEU.IDX",
    "UK100": "GBR.IDX", "FTSE": "GBR.IDX",
    "JP225": "JPN.IDX", "NIKKEI": "JPN.IDX",
    "FRA40": "FRA.IDX", "EU50": "EUS.IDX", "AUS200": "AUS.IDX",
    "XAUUSD": "XAUUSD", "GOLD": "XAUUSD",
    "XAGUSD": "XAGUSD", "SILVER": "XAGUSD",
    "BTCUSD": "BTCUSD", "ETHUSD": "ETHUSD",
    "USOIL": "LIGHT.CMD", "UKOIL": "BRENT.CMD",
    "NATGAS": "NATGAS.CMD",
}

DUPLICATE_ALIASES = {"GER30": "GER40", "US100": "NAS100", "US500": "SP500"}

# Tiny offline alias set so slash commands work without the AI.
OFFLINE_ALIASES: dict[str, str] = {
    "GOLD": "XAUUSD", "SILVER": "XAGUSD",
    "OIL": "USOIL", "WTI": "USOIL", "CRUDE": "USOIL", "BRENT": "UKOIL",
    "USTEC": "NAS100", "NASDAQ": "NAS100", "NAS": "NAS100", "NDX": "NAS100",
    "DJ30": "US30", "DOW": "US30", "SPX": "SP500",
    "DAX": "GER40", "FTSE": "UK100", "NIKKEI": "JP225",
    "BTC": "BTCUSD", "BITCOIN": "BTCUSD",
    "ETH": "ETHUSD", "ETHEREUM": "ETHUSD",
    "CABLE": "GBPUSD", "FIBER": "EURUSD", "FIBRE": "EURUSD",
    "LOONIE": "USDCAD", "AUSSIE": "AUDUSD", "KIWI": "NZDUSD",
    "SWISSY": "USDCHF",
}

FIAT = {"USD", "EUR", "GBP", "JPY", "CHF", "CAD", "AUD", "NZD", "SEK", "NOK",
        "DKK", "PLN", "CZK", "HUF", "TRY", "ZAR", "MXN", "SGD", "HKD",
        "CNH", "CNY", "XAU", "XAG", "XPT", "XPD"}
CRYPTO = {"BTC", "ETH", "LTC", "BCH", "XLM", "ADA", "UNI", "TRX", "SOL",
          "DOGE", "LNK", "YFI", "AVE", "BAT"}

CATEGORIES = ("fx", "indices", "metals", "energy", "softs", "crypto", "equities")


def _norm(text: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(text or "").upper())


# ============================================================
# OVERLAY — persisted user additions (canonical -> broker symbol)
# ============================================================
_overlay: Optional[dict[str, str]] = None


def load_overlay() -> dict[str, str]:
    global _overlay
    if _overlay is not None:
        return _overlay
    if _OVERLAY_FILE.exists():
        try:
            raw = json.loads(_OVERLAY_FILE.read_text(encoding="utf-8"))
            _overlay = {str(k).upper(): str(v) for k, v in raw.items()}
        except Exception:
            _overlay = {}
    else:
        _overlay = {}
    return _overlay


def save_overlay() -> None:
    data = load_overlay()
    _OVERLAY_FILE.parent.mkdir(parents=True, exist_ok=True)
    _OVERLAY_FILE.write_text(json.dumps(data, indent=2, sort_keys=True),
                             encoding="utf-8")


def full_map() -> dict[str, str]:
    merged = dict(CANONICAL_MAP)
    merged.update(load_overlay())
    return merged


def register(canonical: str, broker_symbol: str) -> None:
    load_overlay()[canonical.upper()] = broker_symbol
    save_overlay()


def unregister(canonical: str) -> None:
    load_overlay().pop(canonical.upper(), None)
    save_overlay()


# ============================================================
# MT5 UNIVERSE — cached for the process lifetime
# ============================================================
_syms_cache: Optional[list] = None


def _symbols() -> list:
    """Tradeable symbols from the connected MT5 terminal."""
    global _syms_cache
    if _syms_cache is not None:
        return _syms_cache
    try:
        try:
            import MetaTrader5 as mt5          # native Windows
        except ImportError:
            from data.providers import mt5_bridge as mt5   # Linux via RPyC

        if not mt5.initialize() and mt5.terminal_info() is None:
            _syms_cache = []
            return _syms_cache
        all_s = mt5.symbols_get() or []
        _syms_cache = [s for s in all_s
                       if s.trade_mode != mt5.SYMBOL_TRADE_MODE_DISABLED]
    except Exception:
        _syms_cache = []
    return _syms_cache


def reset_universe() -> None:
    global _syms_cache
    _syms_cache = None


def total_instruments() -> int:
    return len(_symbols())


def _broker_exists(name: str) -> bool:
    try:
        try:
            import MetaTrader5 as mt5          # native Windows
        except ImportError:
            from data.providers import mt5_bridge as mt5   # Linux via RPyC

        info = mt5.symbol_info(name)
        return info is not None and info.trade_mode != mt5.SYMBOL_TRADE_MODE_DISABLED
    except Exception:
        return False


def mint_canonical(broker_symbol: str) -> str:
    """Stable bot symbol for a broker name with no canonical entry."""
    inv = {v: k for k, v in full_map().items()}
    if broker_symbol in inv:
        return inv[broker_symbol]
    core = re.sub(r"\.(IDX|CMD|CASH|SPOT)$", "", str(broker_symbol).upper())
    return re.sub(r"[^A-Z0-9]", "", core)


def category_of(broker_symbol: str) -> str:
    name = str(broker_symbol or "").upper()
    path = ""
    desc = ""
    try:
        try:
            import MetaTrader5 as mt5          # native Windows
        except ImportError:
            from data.providers import mt5_bridge as mt5   # Linux via RPyC

        info = mt5.symbol_info(broker_symbol)
        if info is not None:
            path = (info.path or "").upper()
            desc = (getattr(info, "description", "") or "").upper()
    except Exception:
        pass
    blob = f"{name} {path} {desc}"

    if ".IDX" in name or "INDEX" in path or "INDICES" in path:
        return "indices"
    if any(k in blob for k in ("XAU", "XAG", "XPT", "XPD", "GOLD", "SILVER", "METAL")):
        return "metals"
    if any(k in blob for k in ("OIL", "BRENT", "WTI", "GAS", "ENERG", "CRUDE")):
        return "energy"
    if any(k in blob for k in ("COCOA", "COFFEE", "SUGAR", "COTTON", "SOY", "SOFT", "CORN", "WHEAT")):
        return "softs"
    base = _norm(name)[:3]
    if base in CRYPTO or "CRYPTO" in path:
        return "crypto"
    n = _norm(name)
    # Broker suffixes (e.g. EURUSDm / EURUSD.pro) are common. Classify from
    # the six-character currency pair prefix, not the full broker symbol.
    if len(n) >= 6 and n[:3] in FIAT and n[3:6] in FIAT:
        return "fx"
    if "FOREX" in path or "FX" in path:
        return "fx"
    return "equities"


# ============================================================
# SEARCH — intent in, real broker symbols out
# ============================================================
def search(query: str, limit: int = 10) -> list[dict]:
    q = _norm(query)
    tokens = [t for t in re.split(r"[^A-Z0-9]+", str(query or "").upper()) if t]
    inv = {v: k for k, v in full_map().items()}
    scored: list[tuple[int, object]] = []

    for s in _symbols():
        name = s.name.upper()
        core = _norm(name)
        desc = _norm(getattr(s, "description", "") or "")
        score = 0
        if q and q == core:
            score += 100
        elif q and len(q) >= 3 and q in core:
            score += 40
        canon = inv.get(s.name)
        if canon:
            if q == canon:
                score += 80
            elif q and q in canon:
                score += 25
        for t in tokens:
            if len(t) >= 2 and t in core:
                score += 8
            if canon and t in canon:
                score += 6
            if len(t) >= 3 and t in desc:
                score += 4
        if score:
            scored.append((score, s))

    scored.sort(key=lambda x: (-x[0], x[1].name))
    out, seen = [], set()
    for score, s in scored:
        if s.name in seen:
            continue
        seen.add(s.name)
        out.append({"symbol": inv.get(s.name) or mint_canonical(s.name),
                    "instrument": s.name,
                    "category": category_of(s.name),
                    "score": score})
        if len(out) >= limit:
            break
    return out


# ============================================================
# RESOLUTION — deterministic, verified against MT5
# ============================================================
@dataclass
class Resolution:
    query: str
    canonical: Optional[str] = None
    instrument_attr: Optional[str] = None
    method: str = "unresolved"
    confidence: str = "none"
    candidates: list[dict] = field(default_factory=list)
    note: str = ""

    @property
    def ok(self) -> bool:
        return bool(self.canonical and self.instrument_attr)

    def as_dict(self) -> dict:
        return {"query": self.query, "resolved": self.ok,
                "symbol": self.canonical, "instrument": self.instrument_attr,
                "matched_via": self.method, "confidence": self.confidence,
                "suggestions": self.candidates[:8], "note": self.note}


def resolve(query: str) -> Resolution:
    raw = str(query or "").strip()
    n = _norm(raw)
    if not n:
        return Resolution(query=raw, note="Empty query.")

    fmap = full_map()
    canon = OFFLINE_ALIASES.get(n, n)

    # Explicit canonical -> broker mapping, verified live.
    broker = fmap.get(canon)
    if broker and _broker_exists(broker):
        return Resolution(raw, canon, broker, "canonical", "high")

    # The query may already BE a broker symbol name.
    if _broker_exists(raw.upper()):
        return Resolution(raw, mint_canonical(raw.upper()), raw.upper(),
                          "broker_exact", "high")

    # 6-letter FX pair not yet mapped: try it directly.
    if len(n) == 6 and n.isalpha() and n[:3] in FIAT | CRYPTO and n[3:] in FIAT | CRYPTO:
        if _broker_exists(n):
            return Resolution(raw, n, n, "fx", "high")

    # Fuzzy fallback: best live match.
    cands = search(raw, limit=8)
    if cands and cands[0]["score"] >= 40:
        top = cands[0]
        return Resolution(raw, top["symbol"], top["instrument"],
                          "fuzzy", "medium", candidates=cands[1:])

    return Resolution(query=raw, method="unresolved", confidence="none",
                      candidates=cands,
                      note="No exact match. Use search_instruments with "
                           "descriptive intent, or pick a suggestion.")


# ============================================================
# BROWSE
# ============================================================
def browse(category: str = "indices", limit: int = 60) -> list[dict]:
    cat = (category or "").lower().strip()
    inv = {v: k for k, v in full_map().items()}
    out: list[dict] = []
    for s in sorted(_symbols(), key=lambda x: x.name):
        if category_of(s.name) != cat:
            continue
        out.append({"symbol": inv.get(s.name) or mint_canonical(s.name),
                    "instrument": s.name})
        if len(out) >= limit:
            break
    return out



# UI grouping is intentionally derived from the connected broker universe.
# The first navigation level is asset class; this second level keeps each
# keyboard compact instead of dumping hundreds of symbols into one message.
def _fx_group(symbol: str) -> str:
    n = _norm(symbol)
    pair = n[:6]
    majors = {"EURUSD", "GBPUSD", "USDJPY", "USDCHF", "AUDUSD", "USDCAD", "NZDUSD"}
    if pair in majors: return "Major pairs"
    if len(pair) == 6 and pair[:3] in FIAT and pair[3:] in FIAT:
        if "USD" in (pair[:3], pair[3:]): return "Minor pairs"
        return "Crosses & exotics"
    return "Other FX"


def grouped_browse(category: str) -> dict[str, list[dict]]:
    """Return compact, stable groups for the interactive Telegram catalog."""
    rows = browse(category, limit=max(total_instruments(), 1))
    groups: dict[str, list[dict]] = {}
    for row in rows:
        sym, broker = row["symbol"], row["instrument"]
        if category == "fx": group = _fx_group(sym)
        elif category == "indices":
            blob = f"{sym} {broker}".upper()
            group = "US indices" if any(x in blob for x in ("US", "USA", "NAS", "SP", "DOW")) else ("European indices" if any(x in blob for x in ("DE", "GER", "UK", "FRA", "EU")) else "Asia-Pacific indices")
        elif category == "metals": group = "Precious metals"
        elif category == "energy": group = "Oil & gas"
        elif category == "crypto": group = "Cryptocurrencies"
        elif category == "softs": group = "Agricultural commodities"
        else:
            first = (sym[:1] or "#").upper()
            if first.isalpha():
                bucket = (ord(first) - ord("A")) // 5
                low = chr(ord("A") + bucket * 5)
                high = chr(min(ord("Z"), ord(low) + 4))
                group = f"{low}–{high}"
            else:
                group = "Other equities"
        groups.setdefault(group, []).append(row)
    return dict(sorted(groups.items()))
