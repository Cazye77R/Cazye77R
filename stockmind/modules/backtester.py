"""
StockMind – Kompatibilitäts-Fassade.

Der frühere Sammel-Code ist aufgeteilt in:
  paper_trader.py     PaperTrader, Datenklassen, Auto-/Strategie-Trading
  signal_backtest.py  backtest_signals, Slippage, BacktestResult
  metrics.py          compute_metrics und Hilfsfunktionen
  lambo.py            Lambo-Konverter
Bestehende Importe aus ``modules.backtester`` funktionieren weiter.
"""

from __future__ import annotations

from modules.lambo import lambo_display, lambo_progress, lambo_value
from modules.metrics import compute_metrics
from modules.paper_trader import PaperTrader, PortfolioState, Position, TradeRecord
from modules.signal_backtest import (
    BacktestResult,
    _eff_price,
    backtest_signals,
    compute_slippage,
)

__all__ = [
    "BacktestResult",
    "PaperTrader",
    "PortfolioState",
    "Position",
    "TradeRecord",
    "_eff_price",
    "backtest_signals",
    "compute_metrics",
    "compute_slippage",
    "lambo_display",
    "lambo_progress",
    "lambo_value",
]
