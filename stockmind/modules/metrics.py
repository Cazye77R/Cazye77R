"""
StockMind – Erweiterte Performance-Kennzahlen für Equity-Kurven und Trades.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

from modules.logger import logger

logger.debug(f"Module loaded: {__name__}")


# ===========================================================================
# Erweiterte Performance-Metriken
# ===========================================================================


def compute_metrics(
    equity_curve: pd.Series,
    trades: pd.DataFrame,
    periods_per_year: int = 252,
) -> dict[str, object]:
    """
    Berechnet professionelle Performance-Kennzahlen aus Equity-Kurve und Trades.

    Args:
        equity_curve:     pd.Series mit Portfoliowerten (DatetimeIndex empfohlen).
        trades:           pd.DataFrame mit mind. Spalten: date, action, pnl.
                          Optional: entry_date für Trade-Dauer.
        periods_per_year: Handelstage pro Jahr (Standard 252).

    Returns:
        dict mit Kennzahlen:
          total_return, cagr, sharpe, sortino, calmar,
          max_drawdown, max_drawdown_duration_days,
          win_rate, profit_factor, expectancy, payoff_ratio,
          max_consecutive_losses, n_trades, avg_trade_duration_days
    """
    eq = equity_curve.dropna()
    if len(eq) < 2:
        return _empty_metrics()

    returns = eq.pct_change().dropna()
    total_return = float(eq.iloc[-1] / eq.iloc[0] - 1)

    # CAGR
    if isinstance(eq.index, pd.DatetimeIndex):
        years = (eq.index[-1] - eq.index[0]).days / 365.25
    else:
        years = len(eq) / periods_per_year
    cagr = float((eq.iloc[-1] / eq.iloc[0]) ** (1 / years) - 1) if years > 0 else 0.0

    # Sharpe (risk-free = 0)
    mean_r = float(returns.mean())
    std_r = float(returns.std(ddof=1))
    sharpe = mean_r / std_r * math.sqrt(periods_per_year) if std_r > 1e-12 else 0.0

    # Sortino (nur negative Renditen im Nenner)
    neg = returns[returns < 0]
    downside_std = float(neg.std(ddof=1)) if len(neg) > 1 else 0.0
    sortino = mean_r / downside_std * math.sqrt(periods_per_year) if downside_std > 1e-12 else 0.0

    # Max Drawdown
    peak = eq.cummax()
    dd = (eq - peak) / peak.replace(0, np.nan)
    max_dd = float(dd.min())

    # Max Drawdown Duration in Handelstagen
    dd_duration = _max_drawdown_duration(eq)

    # Calmar
    calmar = cagr / abs(max_dd) if abs(max_dd) > 1e-12 else 0.0

    # Trade-basierte Kennzahlen
    sells = (
        trades[trades["action"] == "SELL"]
        if not trades.empty and "action" in trades.columns
        else pd.DataFrame()
    )

    n_trades = len(sells)
    if n_trades > 0 and "pnl" in sells.columns:
        pnl_vals = sells["pnl"].dropna()
        wins = pnl_vals[pnl_vals > 0]
        losses = pnl_vals[pnl_vals <= 0]

        win_rate = len(wins) / n_trades
        gross_profit = float(wins.sum())
        gross_loss = float(losses.abs().sum())
        profit_factor = gross_profit / gross_loss if gross_loss > 1e-12 else float("inf")
        expectancy = float(pnl_vals.mean())
        avg_win = float(wins.mean()) if len(wins) > 0 else 0.0
        avg_loss = float(losses.abs().mean()) if len(losses) > 0 else 0.0
        payoff_ratio = avg_win / avg_loss if avg_loss > 1e-12 else float("inf")
        max_consec_losses = _max_consecutive_losses(pnl_vals)
    else:
        win_rate = profit_factor = expectancy = payoff_ratio = 0.0
        max_consec_losses = 0

    # Durchschnittliche Trade-Dauer
    avg_duration = _avg_trade_duration(trades)

    return {
        "total_return": round(total_return * 100, 2),
        "cagr": round(cagr * 100, 2),
        "sharpe": round(sharpe, 3),
        "sortino": round(sortino, 3),
        "calmar": round(calmar, 3),
        "max_drawdown": round(max_dd * 100, 2),
        "max_drawdown_duration_days": dd_duration,
        "win_rate": round(win_rate * 100, 2),
        "profit_factor": round(profit_factor, 3),
        "expectancy": round(expectancy, 2),
        "payoff_ratio": round(payoff_ratio, 3),
        "max_consecutive_losses": max_consec_losses,
        "n_trades": n_trades,
        "avg_trade_duration_days": avg_duration,
    }


def _empty_metrics() -> dict:
    return {
        "total_return": 0.0,
        "cagr": 0.0,
        "sharpe": 0.0,
        "sortino": 0.0,
        "calmar": 0.0,
        "max_drawdown": 0.0,
        "max_drawdown_duration_days": 0,
        "win_rate": 0.0,
        "profit_factor": 0.0,
        "expectancy": 0.0,
        "payoff_ratio": 0.0,
        "max_consecutive_losses": 0,
        "n_trades": 0,
        "avg_trade_duration_days": 0,
    }


def _max_drawdown_duration(eq: pd.Series) -> int:
    """Längste Drawdown-Periode in Zeitschritten (Tagen wenn DatetimeIndex)."""
    peak = eq.cummax()
    in_dd = eq < peak
    max_dur = 0
    cur_dur = 0
    for v in in_dd:
        if v:
            cur_dur += 1
            max_dur = max(max_dur, cur_dur)
        else:
            cur_dur = 0
    return max_dur


def _max_consecutive_losses(pnl: pd.Series) -> int:
    """Längste Serie aufeinanderfolgender Verlust-Trades."""
    max_streak = 0
    cur_streak = 0
    for v in pnl:
        if v <= 0:
            cur_streak += 1
            max_streak = max(max_streak, cur_streak)
        else:
            cur_streak = 0
    return max_streak


def _avg_trade_duration(trades: pd.DataFrame) -> int:
    """Durchschnittliche Trade-Dauer in Tagen (0 wenn nicht berechenbar)."""
    if trades.empty or "action" not in trades.columns or "date" not in trades.columns:
        return 0
    try:
        buys = trades[trades["action"] == "BUY"].reset_index(drop=True)
        sells = trades[trades["action"] == "SELL"].reset_index(drop=True)
        n = min(len(buys), len(sells))
        if n == 0:
            return 0
        buy_dates = pd.to_datetime(buys["date"].iloc[:n])
        sell_dates = pd.to_datetime(sells["date"].iloc[:n])
        durations = (sell_dates.values - buy_dates.values).astype("timedelta64[D]").astype(int)
        return int(np.mean(durations))
    except Exception:
        return 0
