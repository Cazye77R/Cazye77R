"""
StockMind – gespeicherte Watchlist (gemischt Aktien + Krypto).

Eine Textdatei mit einem Ticker je Zeile; genutzt vom Portfolio-Labor in der
Oberfläche und vom Autopiloten.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from config import DATA_DIR

DEFAULT_WATCHLIST = ["AAPL", "MSFT", "SAP.DE", "BTC-USD", "ETH-USD"]
_TICKER_RE = re.compile(r"^[A-Z0-9.\-^=]{1,15}$")


def watchlist_path() -> Path:
    return Path(os.path.dirname(os.path.dirname(__file__))) / DATA_DIR / "watchlist.txt"


def parse_tickers(text: str) -> list[str]:
    """Ticker aus Freitext (Komma, Leerzeichen, Zeilen); Duplikate und Unsinn entfernt."""
    out: list[str] = []
    for tok in re.split(r"[\s,;]+", text.upper()):
        if tok and _TICKER_RE.match(tok) and tok not in out:
            out.append(tok)
    return out


def load_watchlist(path: Path | None = None) -> list[str]:
    p = path or watchlist_path()
    try:
        tickers = parse_tickers(p.read_text(encoding="utf-8"))
    except OSError:
        return list(DEFAULT_WATCHLIST)
    return tickers or list(DEFAULT_WATCHLIST)


def save_watchlist(tickers: list[str], path: Path | None = None) -> None:
    p = path or watchlist_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text("\n".join(tickers) + "\n", encoding="utf-8")
    os.replace(tmp, p)
