"""
StockMind – Autopilot: handelt die automatisch gewählte Strategie im Paper-Trading.

Läuft ohne Streamlit. Pro Durchlauf über die Watchlist:
  1. Je Wert die Strategie wählen bzw. alle ``reselect_days`` neu wählen
     (Walk-Forward, 10 Jahre); bei Urteil "schlechter"/"zu wenig Daten" nicht handeln
  2. Kapital gleich auf alle Werte mit Signal "investiert" verteilen (Grenze je Wert)
  3. Auf diese Zielgewichte umschichten (idempotent, kleine Abweichungen bleiben)

Handelt ausschließlich ein separates Paper-Portfolio ("autopilot"). Ein
Durchlauf ist idempotent und darf beliebig oft wiederholt werden.
"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, TypedDict

import pandas as pd
from config import DATA_DIR, MAX_SYMBOL_EXPOSURE_PCT

from modules.data_fetcher import fetch_ohlcv
from modules.logger import logger
from modules.markets import to_eur, trade_costs
from modules.paper_trader import PaperTrader
from modules.portfolio_lab import equal_weights
from modules.risk_manager import RiskManager
from modules.strategies import STRATEGIES
from modules.strategy_selector import select_strategy

STOP_FILE = "AUTOPILOT_STOP"
TRADEABLE_VERDICTS = {"besser", "unklar"}


def _root() -> Path:
    return Path(os.path.dirname(os.path.dirname(__file__))) / DATA_DIR


def state_path() -> Path:
    return _root() / "autopilot_state.json"


def stop_path() -> Path:
    return _root() / STOP_FILE


def load_state(path: Path | None = None) -> dict:
    p = path or state_path()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def save_state(state: dict, path: Path | None = None) -> None:
    p = path or state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, p)


class _Timeframe(TypedDict):
    history: str
    recent: str
    train: int
    test: int


# Datenzeitraum und Walk-Forward-Fenster je Zeitebene (Fenster in Kerzen)
TIMEFRAME_SETTINGS: dict[str, _Timeframe] = {
    "1d": {"history": "10y", "recent": "2y", "train": 504, "test": 63},
    "1h": {"history": "730d", "recent": "60d", "train": 1000, "test": 250},
}


def _needs_reselect(
    entry: dict | None, reselect_days: int, now: datetime, interval: str = "1d"
) -> bool:
    if not entry or "selected_at" not in entry:
        return True
    if entry.get("interval", "1d") != interval:
        return True
    try:
        age = now - datetime.fromisoformat(entry["selected_at"])
    except ValueError:
        return True
    return age >= timedelta(days=reselect_days)


def _ensure_selection(
    ticker: str,
    state: dict,
    reselect_days: int,
    now: datetime,
    state_file: Path | None,
    log: Callable[[str], None],
    interval: str = "1d",
) -> dict:
    """Gespeicherte Strategie-Auswahl des Tickers, alle ``reselect_days`` neu gewählt."""
    entry = state.get(ticker)
    if not _needs_reselect(entry, reselect_days, now, interval):
        assert entry is not None
        return entry
    tf = TIMEFRAME_SETTINGS[interval]
    df = fetch_ohlcv(ticker, period=tf["history"], interval=interval)
    if df.empty:
        raise RuntimeError(df.attrs.get("error", "Keine Daten"))
    res = select_strategy(
        df, symbol=ticker, interval=interval, train_window=tf["train"], test_window=tf["test"]
    )
    if not res.current:
        raise RuntimeError("Keine Strategie wählbar")
    entry = {
        "key": res.current["key"],
        "params": res.current["params"],
        "label": res.current["strategy"],
        "verdict": res.verdict,
        "excess_tstat": res.metrics["excess_tstat"],
        "selected_at": now.isoformat(timespec="seconds"),
        "interval": interval,
    }
    state[ticker] = entry
    save_state(state, state_file)
    log(
        f"[{ticker}] Neue Strategie: {entry['label']} "
        f"(Urteil: {entry['verdict']}, t={entry['excess_tstat']:+.2f})"
    )
    return entry


def run_once(
    tickers: list[str],
    trader: PaperTrader | None = None,
    reselect_days: int = 7,
    max_weight: float = (MAX_SYMBOL_EXPOSURE_PCT - 1) / 100,
    force_trade: bool = False,
    state_file: Path | None = None,
    now: datetime | None = None,
    log: Callable[[str], None] = logger.info,
    min_trade_eur: float = 50.0,
    tolerance: float = 0.25,
    explain: bool = False,
    provider: str | None = None,
    interval: str = "1d",
) -> list[dict]:
    """
    Ein Durchlauf über die Watchlist: Signale bestimmen, dann auf gleiche Gewichte umschichten.

    1. Je Ticker die gewählte Strategie (neu wählen, wenn älter als ``reselect_days``),
       Stop-Loss/Take-Profit prüfen und das heutige Signal (investiert/Cash) berechnen.
       Nach einem Stop wird erst wieder gekauft, wenn das Signal einmal auf Cash ging.
    2. Zielgewicht = gleich verteilt auf alle "investiert"-Werte, höchstens ``max_weight``.
    3. Erst verkaufen/reduzieren, dann kaufen/aufstocken. Abweichungen unter
       ``tolerance`` × Zielwert bzw. unter ``min_trade_eur`` werden nicht gehandelt
       (spart Gebühren). Positionen von Tickern außerhalb der Watchlist werden verkauft.
    Fehler eines Tickers stoppen die anderen nicht.

    Mit ``explain=True`` fasst das LLM (bzw. ohne LLM eine Regel) den Lauf in Worten
    zusammen; die Zusammenfassung landet im Log und im Zustand (``_last_summary``).
    ``interval`` ("1d" oder "1h") bestimmt die Zeitebene für Auswahl und Signale.
    """
    if interval not in TIMEFRAME_SETTINGS:
        raise ValueError(f"Nicht unterstützte Zeitebene: {interval}")
    trader = trader or PaperTrader(name="autopilot")
    now = now or datetime.now()
    state = load_state(state_file)
    stopped: dict = state.setdefault("_stopped", {})
    results: dict[str, dict] = {}
    prices: dict[str, float] = {}
    frames: dict[str, pd.DataFrame] = {}
    active: dict[str, float] = {}

    # --- 1. Signale + Stops ------------------------------------------------
    for ticker in tickers:
        try:
            entry = _ensure_selection(ticker, state, reselect_days, now, state_file, log, interval)
            df = fetch_ohlcv(
                ticker, period=TIMEFRAME_SETTINGS[interval]["recent"], interval=interval
            )
            if df.empty:
                raise RuntimeError(df.attrs.get("error", "Kein Kurs abrufbar"))
            frames[ticker], prices[ticker] = df, float(df["Close"].iloc[-1])
            strat = STRATEGIES[entry["key"]]
            signal = int(strat.positions(df, entry["params"]).iloc[-1] >= 0.5)

            exit_decision, _ = trader._check_risk_exit(trader.load(), ticker, prices[ticker])
            if exit_decision in ("STOP_LOSS", "TAKE_PROFIT"):
                stopped[ticker] = now.isoformat(timespec="seconds")
                results[ticker] = {"ticker": ticker, "decision": exit_decision}
                log(f"[{ticker}] {exit_decision} ausgelöst – Position geschlossen")
            if signal == 0:
                stopped.pop(ticker, None)  # Signal auf Cash: Stop-Sperre aufheben

            tradeable = entry["verdict"] in TRADEABLE_VERDICTS or force_trade
            active[ticker] = float(signal == 1 and tradeable and ticker not in stopped)
            reason = (
                f"Strategie '{entry['label']}' → {'investiert' if signal else 'Cash'}"
                + ("" if tradeable else f" (nicht gehandelt: Urteil '{entry['verdict']}')")
                + (" (wartet nach Stop auf neues Signal)" if ticker in stopped else "")
            )
            results.setdefault(ticker, {"ticker": ticker, "decision": "HOLD"})
            results[ticker].update({"signal": signal, "reason": reason, "label": entry["label"]})
        except Exception as exc:  # ein defekter Ticker darf den Lauf nicht beenden
            logger.warning(f"[{ticker}] Autopilot-Fehler: {exc}")
            results[ticker] = {"ticker": ticker, "decision": "ERROR", "reason": str(exc)}
    save_state(state, state_file)

    # --- 2. Zielgewichte -----------------------------------------------------
    weights = equal_weights(pd.DataFrame([active]), max_weight).iloc[0].to_dict() if active else {}

    # --- 3. Umschichten: erst verkaufen, dann kaufen ---------------------------
    pf = trader.load()
    summary = trader.get_portfolio_summary(prices)
    total = float(summary["total_value"])  # type: ignore[arg-type]
    for sym, pos in list(pf.positions.items()):
        if sym in results and results[sym]["decision"] == "ERROR":
            continue  # ohne aktuellen Kurs nichts anfassen
        if sym not in tickers:
            res = trader.close_position(
                sym,
                pos.get("last_price") or pos["avg_price"],
                reasoning="Nicht mehr in der Watchlist",
            )
            results[sym] = {
                "ticker": sym,
                "decision": "SELL" if res.get("ok") else "SELL_FAILED",
                "reason": "Nicht mehr in der Watchlist",
                "pnl": res.get("pnl", 0.0),
            }
            continue
        px_eur = to_eur(sym, prices[sym])
        cur_val = pos["quantity"] * px_eur
        target_val = weights.get(sym, 0.0) * total
        if target_val <= 0:
            res = trader.close_position(sym, prices[sym], reasoning=results[sym].get("reason", ""))
            results[sym].update(
                decision="SELL" if res.get("ok") else "SELL_FAILED", pnl=res.get("pnl", 0.0)
            )
        elif cur_val - target_val > max(min_trade_eur, tolerance * target_val):
            qty = (cur_val - target_val) / px_eur
            res = trader.place_order(
                sym,
                "SELL",
                qty,
                prices[sym],
                signal="REBALANCE",
                reasoning="Auf Zielgewicht reduziert",
            )
            results[sym].update(
                decision="REDUCE" if res.get("ok") else "SELL_FAILED", pnl=res.get("pnl", 0.0)
            )

    pf = trader.load()
    for sym, w in weights.items():
        if w <= 0 or results[sym]["decision"] in ("STOP_LOSS", "TAKE_PROFIT"):
            continue
        px_eur = to_eur(sym, prices[sym])
        pos = pf.positions.get(sym)
        cur_val = pos["quantity"] * px_eur if pos else 0.0
        diff = w * total - cur_val
        if diff <= max(min_trade_eur, tolerance * w * total):
            continue
        _, spread_pct, fee_pct = trade_costs(sym, pf.order_cost, pf.spread_pct)
        budget = min(diff, trader.load().cash - pf.order_cost - 1.0)
        qty = budget / (px_eur * (1 + (spread_pct + fee_pct) / 100))
        if qty <= 0:
            results[sym].update(decision="HOLD_LOW_CASH")
            continue
        res = trader.place_order(
            sym,
            "BUY",
            qty,
            prices[sym],
            signal=f"STRAT/{w:.0%}",
            reasoning=results[sym].get("reason", ""),
            method=results[sym].get("label", ""),
        )
        if not res.get("ok"):
            results[sym].update(decision="BUY_FAILED", reason=str(res.get("error")))
            continue
        results[sym].update(decision="ADD" if pos else "BUY")
        if not pos:  # neue Position: ATR-Stops setzen (in Handelswährung)
            sl, tp = RiskManager().compute_stops(frames[sym], prices[sym])
            st2 = trader.load()
            if sym in st2.positions:
                st2.positions[sym].update(stop_loss=sl, take_profit=tp)
                trader.save(st2)

    # --- Protokoll ------------------------------------------------------------
    summary = trader.get_portfolio_summary(prices)
    st3 = trader.load()
    for sym, r in results.items():
        r["target_weight"] = round(weights.get(sym, 0.0), 4)
        r["portfolio_value"] = summary["total_value"]
        log(f"[{sym}] {r['decision']} (Ziel {r['target_weight']:.0%}) – {r.get('reason', '')}")
        st3.auto_log.append(
            {
                "cycle": 1,
                "symbol": sym,
                "method": r.get("label", "Autopilot"),
                "prediction": "UP" if r.get("signal") else "DOWN",
                "confidence": 1.0,
                "current_price": prices.get(sym),
                "decision": r["decision"],
                "reasoning": r.get("reason", ""),
                "pnl": r.get("pnl", 0.0),
                "portfolio_value": summary["total_value"],
                "lambo_value": summary["lambo_value"],
                "timestamp": now.isoformat(timespec="seconds"),
            }
        )
    st3.auto_log = st3.auto_log[-200:]
    trader.save(st3)

    out = list(results.values())
    if explain:
        from modules.narrator import explain_autopilot_run

        summary_txt = explain_autopilot_run(out, provider=provider)
        state = load_state(state_file)
        state["_last_summary"] = {
            "time": now.isoformat(timespec="seconds"),
            "source": summary_txt["source"],
            "text": summary_txt["text"],
        }
        save_state(state, state_file)
        log(f"Zusammenfassung ({summary_txt['source']}): {summary_txt['text']}")
    return out


def run_forever(
    tickers: list[str],
    interval_min: float = 60.0,
    sleep: Callable[[float], None] = time.sleep,
    max_runs: int | None = None,
    **kwargs: Any,
) -> int:
    """Wiederholt ``run_once`` bis Strg+C oder die Stop-Datei existiert. Gibt die Zahl der Läufe zurück."""
    runs = 0
    while max_runs is None or runs < max_runs:
        if stop_path().exists():
            logger.info("Stop-Datei gefunden – Autopilot beendet.")
            break
        run_once(tickers, **kwargs)
        runs += 1
        if max_runs is not None and runs >= max_runs:
            break
        # In kleinen Schritten schlafen, damit die Stop-Datei schnell wirkt
        waited = 0.0
        while waited < interval_min * 60 and not stop_path().exists():
            sleep(min(30.0, interval_min * 60 - waited))
            waited += 30.0
    return runs
