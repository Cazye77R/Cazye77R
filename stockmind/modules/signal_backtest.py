"""
StockMind – Backtest von KAUFEN/HALTEN/VERKAUFEN-Signalen mit Euro-Konto,
Ordergebühr und volumenabhängigem Slippage.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd
from config import (
    DEFAULT_BUDGET_EUR,
    SLIPPAGE_BASE_PCT,
    SLIPPAGE_DAILY_VOLUME_DEFAULT,
    SLIPPAGE_VOLUME_FACTOR,
    SPREAD_PERCENT,
)

from modules.logger import logger
from modules.markets import currency, fx_to_eur, periods_per_year, trade_costs

logger.debug(f"Module loaded: {__name__}")


# ===========================================================================
# Slippage / Ausführungspreis
# ===========================================================================


def compute_slippage(
    price: float,
    order_size: float,
    avg_daily_volume: float = SLIPPAGE_DAILY_VOLUME_DEFAULT,
    base_pct: float = SLIPPAGE_BASE_PCT,
    volume_factor: float = SLIPPAGE_VOLUME_FACTOR,
) -> float:  # EUR, absolut
    """
    Volumenabhängiges Slippage-Modell.

    slippage_pct = base_pct + volume_factor * (order_size / avg_daily_volume)

    Args:
        price:            Marktpreis.
        order_size:       Auftragsgröße in Stück.
        avg_daily_volume: Durchschnittliches Tagesvolumen (Stück).
        base_pct:         Fixer Basis-Spread in Prozent.
        volume_factor:    Gewichtungsfaktor für Volumen-Impact.

    Returns:
        Slippage in EUR (absolut, positiv für BUY-Seite).
    """
    if avg_daily_volume <= 0:
        avg_daily_volume = SLIPPAGE_DAILY_VOLUME_DEFAULT
    volume_impact = volume_factor * (order_size / avg_daily_volume)
    slippage_pct = base_pct + volume_impact
    return price * slippage_pct / 100.0


def _eff_price(price: float, action: str, spread_pct: float = SPREAD_PERCENT) -> float:
    sp = price * spread_pct / 100
    return price + sp if action == "BUY" else price - sp


# ===========================================================================
# Backtesting-Funktion (app.py Backtesting-Seite)
# ===========================================================================


@dataclass
class BacktestResult:
    ticker: str
    total_return_pct: float
    buy_and_hold_pct: float
    num_trades: int
    win_rate: float
    max_drawdown_pct: float
    sharpe_ratio: float
    trades: list
    equity_curve: list


def backtest_signals(
    ticker: str,
    df: pd.DataFrame,
    signals: pd.Series,
    initial_cash: float = DEFAULT_BUDGET_EUR,
    order_cost: float | None = None,
    spread_pct: float | None = None,
) -> BacktestResult:
    """
    Simuliert Handelssignale auf historischen Daten.

    Verwendet volumenabhängiges Slippage-Modell wenn "Volume" im DataFrame
    vorhanden ist; fällt sonst auf fixen spread_pct zurück.

    Args:
        ticker:       Aktien-Symbol
        df:           OHLCV-DataFrame
        signals:      pd.Series mit "KAUFEN" | "HALTEN" | "VERKAUFEN" je Datum
        initial_cash: Startkapital (EUR)
        order_cost:   Ordergebühr (EUR); None = nach Markt (Aktie 1 €, Krypto 0 €)
        spread_pct:   Spread (%) – Fallback wenn kein Volumen vorhanden; None = nach
                      Markt (Krypto: Börsengebühr in % statt fester Ordergebühr)

    Kurse werden zum aktuellen Wechselkurs in EUR umgerechnet, damit Konto
    (EUR) und Kurse (z. B. USD) dieselbe Einheit haben.

    Returns:
        BacktestResult mit Equity-Kurve und Kennzahlen
    """
    fixed, mkt_spread, fee_pct = trade_costs(ticker)
    if order_cost is None:
        order_cost = fixed
    if spread_pct is None:
        spread_pct = mkt_spread + fee_pct
    fx = fx_to_eur(currency(ticker))

    cash = initial_cash
    shares = 0.0
    avg_price = 0.0
    equity_curve: list[float] = []
    trades: list[dict] = []

    has_volume = "Volume" in df.columns
    if has_volume:
        # Trailing-Volumen (60 Tage, 1 Bar verzögert) statt Gesamtmittel –
        # das Gesamtmittel würde Volumen NACH dem Handelstag einpreisen
        vol_ma = df["Volume"].replace(0, np.nan).rolling(60, min_periods=5).mean().shift(1)
    else:
        vol_ma = None

    aligned = df[["Close"]].copy() * fx
    # Look-Ahead-Fix: Signal aus Bar i wird erst am Close von Bar i+1
    # ausgeführt – sonst handelt die Strategie auf den Kurs, den sie zur
    # Signalberechnung schon kannte
    aligned["signal"] = signals.reindex(df.index).shift(1).fillna("HALTEN")

    for date, row in aligned.iterrows():
        price = float(row["Close"])
        sig = row["signal"]
        if has_volume:
            bar_vol = (
                float(vol_ma.loc[date])
                if pd.notna(vol_ma.loc[date])
                else SLIPPAGE_DAILY_VOLUME_DEFAULT
            )
        else:
            bar_vol = SLIPPAGE_DAILY_VOLUME_DEFAULT

        if sig == "KAUFEN" and cash > order_cost * 2 and shares == 0:
            # Gebühr vor der Investition abziehen – sonst rutscht Cash ins Minus
            invest = max(cash * 0.95 - order_cost, 0.0)
            if invest > 0:
                if has_volume:
                    est_shares = invest / price
                    eff_buy = price + compute_slippage(price, est_shares, bar_vol)
                else:
                    eff_buy = _eff_price(price, "BUY", spread_pct)
                shares = invest / eff_buy
                cash -= invest + order_cost
                # Ordergebühr in Kostenbasis (sonst PnL je Roundtrip überhöht)
                avg_price = (invest + order_cost) / shares
                trades.append(
                    {"date": str(date), "action": "BUY", "price": price, "shares": shares}
                )

        elif sig == "VERKAUFEN" and shares > 0:
            if has_volume:
                eff_sell = price - compute_slippage(price, shares, bar_vol)
            else:
                eff_sell = _eff_price(price, "SELL", spread_pct)
            revenue = shares * eff_sell - order_cost
            pnl = revenue - shares * avg_price
            cash += revenue
            trades.append(
                {"date": str(date), "action": "SELL", "price": price, "shares": shares, "pnl": pnl}
            )
            shares = 0.0

        equity_curve.append(cash + shares * price)

    # Letzte offene Position schließen – gleiches Kostenmodell wie im Loop,
    # Ergebnis fließt in Trades UND Equity-Kurve (sonst weichen Headline-
    # Rendite und Chart voneinander ab)
    if shares > 0:
        last_price = float(aligned["Close"].iloc[-1])
        if has_volume:
            last_vol = (
                float(vol_ma.iloc[-1])
                if pd.notna(vol_ma.iloc[-1])
                else SLIPPAGE_DAILY_VOLUME_DEFAULT
            )
            eff_sell = last_price - compute_slippage(last_price, shares, last_vol)
        else:
            eff_sell = _eff_price(last_price, "SELL", spread_pct)
        revenue = shares * eff_sell - order_cost
        pnl = revenue - shares * avg_price
        trades.append(
            {
                "date": str(aligned.index[-1]),
                "action": "SELL",
                "price": last_price,
                "shares": shares,
                "pnl": pnl,
            }
        )
        cash += revenue
        shares = 0.0
        if equity_curve:
            equity_curve[-1] = cash

    total_return_pct = (cash - initial_cash) / initial_cash * 100
    buy_and_hold_pct = (
        float(aligned["Close"].iloc[-1]) / float(aligned["Close"].iloc[0]) - 1
    ) * 100

    sells = [t for t in trades if t["action"] == "SELL"]
    wins = [t for t in sells if t.get("pnl", 0) > 0]
    win_rate = len(wins) / len(sells) if sells else 0.0

    eq = np.array(equity_curve)
    peak = np.maximum.accumulate(eq)
    dd = (eq - peak) / np.where(peak == 0, 1, peak)
    max_dd = float(dd.min() * 100)

    rets = pd.Series(equity_curve).pct_change().dropna()
    sharpe = (
        float(rets.mean() / rets.std() * math.sqrt(periods_per_year(ticker)))
        if rets.std() > 0
        else 0.0
    )

    return BacktestResult(
        ticker=ticker,
        total_return_pct=round(total_return_pct, 2),
        buy_and_hold_pct=round(buy_and_hold_pct, 2),
        num_trades=len(trades),
        win_rate=round(win_rate, 3),
        max_drawdown_pct=round(max_dd, 2),
        sharpe_ratio=round(sharpe, 3),
        trades=trades,
        equity_curve=equity_curve,
    )
