"""
StockMind – Portfolio-Labor: Walk-Forward-Auswahl für eine ganze Watchlist.

Pro Wert wählt ``select_strategy`` in jedem Fenster die beste Strategie und
handelt sie ungesehen. Das Portfolio verteilt das Kapital an jedem Tag gleich
auf alle Werte, deren gewählte Strategie gerade "investiert" meldet (Rest
Cash), höchstens ``max_weight`` je Wert. Verglichen wird mit Buy & Hold des
gleichgewichteten Korbs im selben Zeitraum.

Annahmen: Aktien und Krypto werden auf einen gemeinsamen Kalender gelegt
(Wochenenden: Aktienrendite 0, Position unverändert). Renditen in
Handelswährung – Wechselkursschwankungen gehen nicht ein.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd
from config import MAX_SYMBOL_EXPOSURE_PCT

from modules.markets import bars_per_year_from_calendar, lab_cost_bps
from modules.strategies import annualized_sharpe, max_drawdown_pct, total_return_pct
from modules.strategy_selector import (
    MIN_OOS_DAYS,
    SelectionResult,
    _tstat,
    select_strategy,
)


@dataclass
class PortfolioLabResult:
    per_symbol: dict[str, SelectionResult]
    portfolio_returns: pd.Series
    basket_returns: pd.Series
    weights: pd.DataFrame  # Gewicht je Wert und Tag (Test-Zeitraum)
    metrics: dict
    verdict: str
    target_weights: dict[str, float]  # heutige Zielgewichte aus den aktuellen Signalen
    errors: dict[str, str] = field(default_factory=dict)


def equal_weights(active: pd.DataFrame, max_weight: float) -> pd.DataFrame:
    """Gleiche Gewichte auf aktive Werte (1/0-Matrix), je Wert gedeckelt; Rest Cash."""
    n = active.sum(axis=1)
    w = active.div(n.replace(0, np.nan), axis=0).fillna(0.0)
    return w.clip(upper=max_weight)


def _portfolio_returns(
    closes: pd.DataFrame, weights: pd.DataFrame, cost_bps: pd.Series
) -> pd.Series:
    """Tagesrenditen: Gewicht von gestern × Rendite heute − Kosten der Umschichtung."""
    rets = closes.pct_change().fillna(0.0)
    held = weights.shift(1).fillna(0.0)
    turnover = held.diff().abs().fillna(held.abs())
    costs = turnover.mul(cost_bps / 10_000, axis=1).sum(axis=1)
    return (held * rets).sum(axis=1) - costs


def run_portfolio_lab(
    data: dict[str, pd.DataFrame],
    train_window: int = 504,
    test_window: int = 63,
    max_weight: float = MAX_SYMBOL_EXPOSURE_PCT / 100,
    model_candidates: tuple[str, ...] = (),
    interval: str = "1d",
) -> PortfolioLabResult:
    """
    Args:
        data:         {Ticker: OHLCV-DataFrame}
        train_window: Auswahl-Fenster je Wert (Handelstage bzw. Kalendertage bei Krypto)
        test_window:  Test-Fenster je Wert
        max_weight:   Obergrenze je Wert (Anteil 0–1), wie im Risk-Manager
        interval:     Zeitebene ("1d" oder "1h"); Fenster zählen in Kerzen
    """
    per_symbol: dict[str, SelectionResult] = {}
    errors: dict[str, str] = {}
    for sym, df in data.items():
        try:
            per_symbol[sym] = select_strategy(
                df,
                train_window=train_window,
                test_window=test_window,
                model_candidates=model_candidates,
                symbol=sym,
                interval=interval,
            )
        except ValueError as exc:
            errors[sym] = str(exc)
    if not per_symbol:
        raise ValueError(
            "Für keinen Wert genug Daten. " + " | ".join(f"{k}: {v}" for k, v in errors.items())
        )

    # Gemeinsamer Test-Zeitraum: nur Tage, an denen ALLE Werte out-of-sample sind
    start = max(r.oos_positions.index.min() for r in per_symbol.values())
    end = min(r.oos_positions.index.max() for r in per_symbol.values())
    calendar = pd.DatetimeIndex(sorted(set().union(*(data[s].index for s in per_symbol))))
    calendar = calendar[(calendar >= start) & (calendar <= end)]
    if len(calendar) < MIN_OOS_DAYS:
        raise ValueError(
            f"Gemeinsamer Test-Zeitraum zu kurz ({len(calendar)} Kerzen): Werte mit kurzer "
            "Historie entfernen oder kürzere Fenster wählen."
        )

    syms = list(per_symbol)
    closes = pd.DataFrame(
        {
            s: data[s]["Close"].reindex(calendar.union(data[s].index)).ffill().reindex(calendar)
            for s in syms
        }
    )
    active = pd.DataFrame(
        {s: per_symbol[s].oos_positions.reindex(calendar).ffill().fillna(0.0) for s in syms}
    )
    available = closes.notna().astype(float)
    closes = closes.ffill().bfill()
    cost = pd.Series({s: lab_cost_bps(s) for s in syms})

    weights = equal_weights(active * available, max_weight)
    basket_w = equal_weights(available, 1.0)
    port = _portfolio_returns(closes, weights, cost)
    basket = _portfolio_returns(closes, basket_w, cost)

    # Kerzen pro Jahr aus dem gemeinsamen Kalender: Tageskerzen mit Krypto ≈ 365,
    # reine Aktien ≈ 252; Stundenkerzen entsprechend mehr
    ppy = bars_per_year_from_calendar(calendar)
    t = _tstat(port - basket)

    def _m(r: pd.Series) -> dict:
        return {
            "total_return_pct": round(total_return_pct(r), 2),
            "sharpe": round(annualized_sharpe(r, ppy), 3),
            "max_drawdown_pct": round(max_drawdown_pct(r), 2),
            "days": int(len(r)),
        }

    metrics = {
        "portfolio": _m(port),
        "basket": _m(basket),
        "excess_tstat": round(t, 2),
        "avg_invested_pct": round(float(weights.sum(axis=1).mean()) * 100, 1),
        "avg_active": round(float((weights > 0).sum(axis=1).mean()), 2),
        "start": str(calendar[0].date()),
        "end": str(calendar[-1].date()),
        "periods_per_year": ppy,
        "max_weight_pct": round(max_weight * 100, 1),
        "interval": interval,
    }
    if t > 1.96:
        verdict = "besser"
    elif t < -1.96:
        verdict = "schlechter"
    else:
        verdict = "unklar"

    now_active = pd.DataFrame(
        [{s: float(per_symbol[s].current.get("position_now") == "INVESTIERT") for s in syms}]
    )
    target = equal_weights(now_active, max_weight).iloc[0].to_dict()

    return PortfolioLabResult(
        per_symbol=per_symbol,
        portfolio_returns=port,
        basket_returns=basket,
        weights=weights,
        metrics=metrics,
        verdict=verdict,
        target_weights={k: round(float(v), 4) for k, v in target.items()},
        errors=errors,
    )
