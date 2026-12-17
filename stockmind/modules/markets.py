"""
StockMind – Markt-Regeln je Wert: Anlageklasse, Handelstage pro Jahr,
Handelskosten und Währungsumrechnung nach EUR.

Aktien handeln an ~252 Tagen im Jahr, Krypto an 365. Aktien kosten eine feste
Ordergebühr plus Spread, Krypto eine prozentuale Börsengebühr. Kurse kommen in
der Handelswährung des Werts (USD, EUR, …); das Paper-Konto rechnet in EUR.
"""

from __future__ import annotations

import time

import pandas as pd
from config import (
    CRYPTO_FEE_PCT,
    CRYPTO_SPREAD_PCT,
    ORDER_COST_EUR,
    SPREAD_PERCENT,
)

from modules.logger import logger

_CRYPTO_QUOTES = {"USD": "USD", "EUR": "EUR", "USDT": "USD", "USDC": "USD"}
_EUR_SUFFIXES = {
    "DE",
    "F",
    "MU",
    "BE",
    "HM",
    "DU",
    "HA",
    "SG",  # Deutschland
    "PA",
    "AS",
    "MI",
    "MC",
    "VI",
    "BR",
    "LS",
    "HE",
    "IR",  # Euro-Börsen
}
_SUFFIX_CURRENCY = {"L": "GBp", "SW": "CHF", "TO": "CAD", "T": "JPY", "HK": "HKD"}
_EUR_INDICES = {"^GDAXI", "^MDAXI", "^SDAXI", "^TECDAX", "^STOXX50E", "^FCHI", "^AEX"}

# Yahoo-Paare (1 EUR = x Fremdwährung) und Notfallwerte, falls offline
_FX_PAIRS = {
    "USD": "EURUSD=X",
    "GBP": "EURGBP=X",
    "CHF": "EURCHF=X",
    "CAD": "EURCAD=X",
    "JPY": "EURJPY=X",
    "HKD": "EURHKD=X",
}
_FX_FALLBACK = {"USD": 1.08, "GBP": 0.85, "CHF": 0.95, "CAD": 1.47, "JPY": 160.0, "HKD": 8.4}
_FX_TTL_S = 3600
_fx_cache: dict[str, tuple[float, float]] = {}


def asset_class(symbol: str) -> str:
    """ "crypto" für Krypto-Paare wie BTC-USD / ETH-EUR, sonst "stock"."""
    s = symbol.strip().upper()
    if s.startswith("^") or "=" in s or "-" not in s:
        return "stock"
    return "crypto" if s.rsplit("-", 1)[1] in _CRYPTO_QUOTES else "stock"


def periods_per_year(symbol: str, interval: str = "1d", index: pd.Index | None = None) -> int:
    """
    Kerzen pro Jahr für die Annualisierung (Sharpe, Volatilität).

    Tageskerzen: 365 (Krypto) bzw. 252 (Aktien). Stundenkerzen: Krypto 24 × 365;
    Aktien Handelstage × Stundenkerzen je Tag – aus den Daten geschätzt (XETRA hat
    mehr Handelsstunden als die US-Börsen), sonst 7 je Tag.
    """
    days = 365 if asset_class(symbol) == "crypto" else 252
    if interval == "1d":
        return days
    if interval != "1h":
        raise ValueError(f"Nicht unterstützte Zeitebene: {interval}")
    if asset_class(symbol) == "crypto":
        return 24 * 365
    per_day = 7
    if index is not None and len(index) > 0:
        counts = pd.Series(1, index=pd.DatetimeIndex(index).normalize()).groupby(level=0).sum()
        per_day = int(counts.median()) or 7
    return days * per_day


def bars_per_year_from_calendar(index: pd.Index) -> int:
    """Kerzen pro Jahr direkt aus einem Zeitindex (für gemischte Kalender im Portfolio)."""
    idx = pd.DatetimeIndex(index)
    years = (idx.max() - idx.min()).total_seconds() / (365.25 * 86_400)
    return max(1, round(len(idx) / years)) if years > 0 else 252


def currency(symbol: str) -> str:
    """Handelswährung des Werts ("EUR", "USD", "GBp" = Pence, …)."""
    s = symbol.strip().upper()
    if asset_class(s) == "crypto":
        return _CRYPTO_QUOTES[s.rsplit("-", 1)[1]]
    if s.startswith("^"):
        return "EUR" if s in _EUR_INDICES else "USD"
    if "." in s:
        sfx = s.rsplit(".", 1)[1]
        if sfx in _EUR_SUFFIXES:
            return "EUR"
        return _SUFFIX_CURRENCY.get(sfx, "USD")
    return "USD"


def _eur_rate(ccy: str) -> float:
    """1 EUR = x Einheiten ``ccy`` (stündlich gecacht, offline Notfallwert)."""
    now = time.time()
    hit = _fx_cache.get(ccy)
    if hit and now - hit[1] < _FX_TTL_S:
        return hit[0]
    rate = None
    try:
        from modules.data_fetcher import fetch_ohlcv

        df = fetch_ohlcv(_FX_PAIRS[ccy], period="5d", interval="1d")
        if not df.empty:
            rate = float(df["Close"].iloc[-1])
    except Exception as exc:  # Netzwerk/Format – Notfallwert statt Absturz
        logger.warning(f"Wechselkurs {ccy} nicht abrufbar: {exc}")
    if not rate or rate <= 0:
        rate = _FX_FALLBACK[ccy]
        logger.warning(f"Wechselkurs EUR/{ccy}: Notfallwert {rate} verwendet")
    _fx_cache[ccy] = (rate, now)
    return rate


def fx_to_eur(ccy: str) -> float:
    """Faktor, mit dem ein Betrag in ``ccy`` in EUR umgerechnet wird."""
    if ccy == "EUR":
        return 1.0
    if ccy == "GBp":  # Londoner Kurse in Pence
        return 1.0 / (_eur_rate("GBP") * 100)
    if ccy not in _FX_PAIRS:
        logger.warning(f"Unbekannte Währung {ccy} – keine Umrechnung")
        return 1.0
    return 1.0 / _eur_rate(ccy)


def to_eur(symbol: str, price: float) -> float:
    """Kurs eines Werts in EUR."""
    return price * fx_to_eur(currency(symbol))


def trade_costs(
    symbol: str, order_cost_eur: float = ORDER_COST_EUR, spread_pct: float = SPREAD_PERCENT
) -> tuple[float, float, float]:
    """(feste Gebühr EUR, Spread %, Gebühr % vom Ordervolumen) für einen Trade."""
    if asset_class(symbol) == "crypto":
        return 0.0, CRYPTO_SPREAD_PCT, CRYPTO_FEE_PCT
    return order_cost_eur, spread_pct, 0.0


def lab_cost_bps(symbol: str, position_eur: float = 2_000.0) -> float:
    """
    Kosten je Positionswechsel in Basispunkten für das Labor (prozentuale Simulation).

    Die feste Aktien-Ordergebühr wird auf eine typische Positionsgröße umgelegt
    (Standard 2.000 € ≈ 10.000 € Budget auf 5 Werte verteilt).
    """
    fixed, spread, fee = trade_costs(symbol)
    return round((spread + fee) * 100 + (fixed / position_eur * 10_000 if fixed else 0.0), 2)
