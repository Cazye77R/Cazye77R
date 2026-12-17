"""
StockMind – Paper-Trading: persistiertes Portfolio, Orders, Auto-Trade.
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

import pandas as pd
from config import (
    DEFAULT_BUDGET_EUR,
    LAMBO_PRICE_EUR,
    ORDER_COST_EUR,
    PORTFOLIO_DIR,
    SPREAD_PERCENT,
)

from modules.lambo import lambo_value
from modules.logger import logger
from modules.markets import currency, fx_to_eur, to_eur, trade_costs

logger.debug(f"Module loaded: {__name__}")


# ===========================================================================
# Datenklassen
# ===========================================================================


@dataclass
class TradeRecord:
    """Einzelner Trade-Eintrag (BUY oder SELL)."""

    id: str  # Eindeutige Trade-ID
    symbol: str
    direction: str  # "BUY" | "SELL"
    quantity: float
    price: float  # Marktpreis
    exec_price: float  # Tatsächlicher Preis inkl. Spread
    order_cost: float  # Ordergebühr
    total_cost: float  # Gesamtkosten / Erlös
    timestamp: str
    pnl: float = 0.0  # Realisierter G/V (nur SELL)
    pnl_pct: float = 0.0
    signal: str = ""  # Auslösendes Signal
    reasoning: str = ""  # KI-Begründung (Auto-Modus)
    method: str = ""  # Analysemethode


@dataclass
class Position:
    """Offene Position in einem Symbol."""

    symbol: str
    quantity: float
    avg_price: float  # Durchschnittlicher Einstandspreis (inkl. Spread)
    opened_at: str
    last_updated: str


@dataclass
class PortfolioState:
    """Vollständiger Portfolio-Zustand."""

    name: str
    start_budget: float
    cash: float
    order_cost: float = ORDER_COST_EUR
    spread_pct: float = SPREAD_PERCENT
    positions: dict = field(default_factory=dict)  # symbol → Position-dict
    trades: list = field(default_factory=list)  # list[TradeRecord-dict]
    equity_ts: list = field(default_factory=list)  # [{ts, value}]
    created_at: str = field(default_factory=lambda: _now())
    auto_log: list = field(default_factory=list)  # Auto-Trade Entscheidungs-Log


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _trade_id() -> str:
    """Eindeutige Trade-ID – Timestamp allein kollidiert bei zwei Orders
    in derselben Millisekunde und läuft nach ~116 Tagen über."""
    import uuid

    return f"T{uuid.uuid4().hex[:12]}"


# ===========================================================================
# PaperTrader – Klasse
# ===========================================================================


class PaperTrader:
    """
    Paper-Trading-Engine mit Persistenz unter data/portfolio/{name}_trades.json.

    Konfigurierbare Parameter:
        start_budget : Startkapital in EUR  (Default: 10 000 €)
        order_cost   : Gebühr je Aktien-Order (Default: 1 €; Krypto: CRYPTO_FEE_PCT)
        spread_pct   : Aktien-Spread in Prozent (Default: 0,05 %)
        Kurse werden in Handelswährung übergeben und intern in EUR umgerechnet.

    Alle Werte lassen sich über den Konstruktor überschreiben (UI-Override).
    """

    def __init__(
        self,
        name: str = "default",
        start_budget: float = DEFAULT_BUDGET_EUR,
        order_cost: float = ORDER_COST_EUR,
        spread_pct: float = SPREAD_PERCENT,
        base_dir: str | None = None,
    ) -> None:
        self.name = name
        self.start_budget = start_budget
        self.order_cost = order_cost
        self.spread_pct = spread_pct

        root = Path(os.path.dirname(os.path.dirname(__file__)))
        self._pf_dir = root / (base_dir or PORTFOLIO_DIR)
        self._pf_dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------
    # Persistenz
    # ------------------------------------------------------------------

    def _path(self) -> Path:
        return self._pf_dir / f"{self.name}_trades.json"

    def load(self) -> PortfolioState:
        """Lädt den Portfolio-Zustand. Erstellt neuen bei fehlendem Zustand."""
        p = self._path()
        if not p.exists():
            return PortfolioState(
                name=self.name,
                start_budget=self.start_budget,
                cash=self.start_budget,
                order_cost=self.order_cost,
                spread_pct=self.spread_pct,
            )
        try:
            with open(p) as f:
                data = json.load(f)
        except (json.JSONDecodeError, OSError) as exc:
            logger.error(
                f"Portfolio-Datei {p.name} unlesbar ({exc}) – "
                f"starte mit leerem Portfolio. Datei bleibt zur Analyse erhalten."
            )
            return PortfolioState(
                name=self.name,
                start_budget=self.start_budget,
                cash=self.start_budget,
                order_cost=self.order_cost,
                spread_pct=self.spread_pct,
            )
        return PortfolioState(
            name=data.get("name", self.name),
            start_budget=data.get("start_budget", self.start_budget),
            cash=data.get("cash", self.start_budget),
            # Kosten kommen aus den aktuellen Einstellungen, nicht aus der Datei –
            # sonst wirkt eine Änderung in der Sidebar nie auf bestehende Portfolios
            order_cost=self.order_cost,
            spread_pct=self.spread_pct,
            positions=data.get("positions", {}),
            trades=data.get("trades", []),
            equity_ts=data.get("equity_ts", []),
            created_at=data.get("created_at", _now()),
            auto_log=data.get("auto_log", []),
        )

    def save(self, state: PortfolioState) -> None:
        # Atomar (tmp + replace) – ein Crash mitten im Schreiben zerstört
        # sonst das gesamte Portfolio-JSON
        p = self._path()
        tmp = p.with_suffix(".json.tmp")
        with open(tmp, "w") as f:
            json.dump(asdict(state), f, indent=2, default=str)
        os.replace(tmp, p)

    def reset(self, new_budget: float | None = None) -> PortfolioState:
        """Setzt das Portfolio zurück (altes Portfolio wird überschrieben)."""
        budget = new_budget if new_budget is not None else self.start_budget
        state = PortfolioState(
            name=self.name,
            start_budget=budget,
            cash=budget,
            order_cost=self.order_cost,
            spread_pct=self.spread_pct,
        )
        self.save(state)
        return state

    # ------------------------------------------------------------------
    # 3a. place_order
    # ------------------------------------------------------------------

    def place_order(
        self,
        symbol: str,
        direction: str,  # "BUY" | "SELL"
        quantity: float,
        price: float,
        timestamp: str | None = None,
        signal: str = "",
        reasoning: str = "",
        method: str = "",
    ) -> dict[str, object]:
        """
        Platziert eine Order und aktualisiert Cash + Positionen.

        Berechnet:
          BUY:  exec_price = price * (1 + spread_pct/100)
          SELL: exec_price = price * (1 - spread_pct/100)
          total_cost = quantity * exec_price + order_cost  (BUY)
          total_cost = quantity * exec_price - order_cost  (SELL, Erlös)

        Returns:
            TradeRecord als dict + "ok": True/False + "error": str
        """
        direction = direction.upper()
        if direction not in ("BUY", "SELL"):
            return {"ok": False, "error": f"Ungültige Richtung: {direction!r}"}
        if quantity <= 0:
            return {"ok": False, "error": f"Ungültige Menge: {quantity}"}
        if price <= 0:
            return {"ok": False, "error": f"Ungültiger Preis: {price}"}

        state = self.load()
        ts = timestamp or _now()

        # Kurse kommen in der Handelswährung (USD, EUR, …); das Konto rechnet in EUR
        ccy = currency(symbol)
        native_price = price
        price = price * fx_to_eur(ccy)
        # Kosten je Markt: Aktien feste Gebühr + Spread, Krypto prozentuale Gebühr
        fixed_fee, spread_pct, fee_pct = trade_costs(symbol, state.order_cost, state.spread_pct)

        spread = price * spread_pct / 100
        if direction == "BUY":
            exec_price = price + spread
            gross = quantity * exec_price
            fee = fixed_fee + gross * fee_pct / 100
            total_cost = gross + fee
            if total_cost > state.cash:
                return {
                    "ok": False,
                    "error": (
                        f"Nicht genug Cash: benötigt {total_cost:.2f} €, "
                        f"verfügbar {state.cash:.2f} €"
                    ),
                }

            # Risk-Management-Gate: Drawdown-Schutz + korrelierte Exposure
            from modules.risk_manager import RiskManager

            _pos_val = sum(
                p["quantity"] * (p.get("last_price") or p["avg_price"])
                for p in state.positions.values()
            )
            ok_risk, risk_reason = RiskManager().validate_trade(
                direction="BUY",
                ticker=symbol,
                entry_price=price,
                equity=state.cash + _pos_val,
                cash=state.cash,
                positions=state.positions,
                equity_curve=[e["value"] for e in state.equity_ts],
                order_value=gross,
            )
            if not ok_risk:
                return {"ok": False, "error": f"Risk-Manager: {risk_reason}"}
            state.cash -= total_cost

            # Position aktualisieren (avg-Price-Methode).
            # Ordergebühr fließt in die Kostenbasis ein – sonst ist der
            # realisierte PnL pro Roundtrip um die Kaufgebühr überhöht.
            per_share_cost = total_cost / quantity
            pos = state.positions.get(symbol)
            if pos:
                old_qty = pos["quantity"]
                old_avg = pos["avg_price"]
                new_qty = old_qty + quantity
                new_avg = (old_qty * old_avg + total_cost) / new_qty
                state.positions[symbol] = {
                    **pos,
                    "symbol": symbol,
                    "quantity": round(new_qty, 8),
                    "avg_price": round(new_avg, 6),
                    "last_price": round(price, 6),
                    "last_updated": ts,
                }
            else:
                state.positions[symbol] = {
                    "symbol": symbol,
                    "quantity": round(quantity, 8),
                    "avg_price": round(per_share_cost, 6),
                    "last_price": round(price, 6),
                    "opened_at": ts,
                    "last_updated": ts,
                }
            pnl = 0.0
            pnl_pct = 0.0

        else:  # SELL
            pos = state.positions.get(symbol)
            if not pos or pos["quantity"] <= 0:
                return {"ok": False, "error": f"Keine offene Position in {symbol}."}
            sell_qty = min(quantity, pos["quantity"])
            exec_price = price - spread
            gross = sell_qty * exec_price
            fee = fixed_fee + gross * fee_pct / 100
            total_cost = gross - fee  # Erlös nach Gebühr
            cost_basis = sell_qty * pos["avg_price"]
            pnl = total_cost - cost_basis
            pnl_pct = pnl / cost_basis * 100 if cost_basis > 0 else 0.0

            state.cash += total_cost
            remaining = pos["quantity"] - sell_qty
            if remaining > 1e-8:
                state.positions[symbol] = {
                    **pos,
                    "quantity": round(remaining, 8),
                    "last_price": round(price, 6),
                    "last_updated": ts,
                }
            else:
                del state.positions[symbol]

            quantity = sell_qty

        rec = {
            "id": _trade_id(),
            "symbol": symbol,
            "direction": direction,
            "quantity": round(quantity, 8),
            "price": round(price, 4),
            "price_native": round(native_price, 6),
            "currency": ccy,
            "exec_price": round(exec_price, 4),
            "order_cost": round(fee, 2),
            "total_cost": round(total_cost, 4),
            "timestamp": ts,
            "pnl": round(pnl, 4),
            "pnl_pct": round(pnl_pct, 4),
            "signal": signal,
            "reasoning": reasoning,
            "method": method,
        }
        state.trades.append(rec)

        # Equity-Zeitreihe aktualisieren – Mark-to-Market: zuletzt bekannter
        # Marktpreis je Position statt Einstandskurs
        pos_val = sum(
            p["quantity"]
            * (price if p["symbol"] == symbol else p.get("last_price") or p["avg_price"])
            for p in state.positions.values()
        )
        state.equity_ts.append({"ts": ts, "value": round(state.cash + pos_val, 2)})

        self.save(state)
        return {"ok": True, "error": "", **rec}

    # ------------------------------------------------------------------
    # 3b. close_position
    # ------------------------------------------------------------------

    def close_position(
        self,
        symbol: str,
        price: float,
        timestamp: str | None = None,
        reasoning: str = "",
    ) -> dict[str, object]:
        """
        Schließt die gesamte offene Position in `symbol`.

        Returns:
            dict mit P&L-Informationen und Trade-Record
        """
        state = self.load()
        pos = state.positions.get(symbol)
        if not pos or pos["quantity"] <= 0:
            return {"ok": False, "error": f"Keine offene Position in {symbol}."}

        return self.place_order(
            symbol=symbol,
            direction="SELL",
            quantity=pos["quantity"],
            price=price,
            timestamp=timestamp,
            signal="CLOSE",
            reasoning=reasoning,
        )

    # ------------------------------------------------------------------
    # 3c. get_portfolio_summary
    # ------------------------------------------------------------------

    def get_portfolio_summary(
        self,
        current_prices: dict[str, float] | None = None,
    ) -> dict[str, object]:
        """
        Gibt vollständige Portfolio-Kennzahlen zurück.

        Args:
            current_prices: {symbol: kurs} – wird für offene Positionen benötigt.
                            Fällt pro Position auf den zuletzt bekannten
                            Handelspreis (place_order setzt "last_price" bei
                            jedem Trade) und erst danach auf avg_price zurück,
                            falls für ein Symbol kein aktueller Kurs übergeben wird.

        Returns:
            {
              total_value, cash, position_value,
              realized_pnl, unrealized_pnl,
              total_return_pct, win_rate,
              best_trade, worst_trade,
              num_trades, num_open_positions,
              lambo_value, lambo_pct,
              positions: [...], closed_trades: [...]
            }
        """
        state = self.load()
        prices = current_prices or {}

        # Positions-Werte
        pos_value = 0.0
        unrealized = 0.0
        positions_d = []
        for sym, pos in state.positions.items():
            # Übergebene Kurse sind in Handelswährung; gespeicherte bereits in EUR
            curr = (
                to_eur(sym, prices[sym])
                if prices.get(sym)
                else pos.get("last_price") or pos["avg_price"]
            )
            val = pos["quantity"] * curr
            unrlz = (curr - pos["avg_price"]) * pos["quantity"]
            pos_value += val
            unrealized += unrlz
            positions_d.append(
                {
                    "symbol": sym,
                    "quantity": round(pos["quantity"], 6),
                    "avg_price": round(pos["avg_price"], 4),
                    "current_price": round(curr, 4),
                    "value": round(val, 2),
                    "unrealized_pnl": round(unrlz, 2),
                    "unrealized_pnl_pct": round(
                        unrlz / (pos["quantity"] * pos["avg_price"]) * 100, 2
                    )
                    if pos["avg_price"] > 0
                    else 0.0,
                }
            )

        total_value = state.cash + pos_value
        realized_pnl = sum(t.get("pnl", 0.0) for t in state.trades if t["direction"] == "SELL")
        total_return = total_value - state.start_budget
        total_return_pct = (
            total_return / state.start_budget * 100 if state.start_budget > 0 else 0.0
        )

        # Win / Loss
        sell_trades = [t for t in state.trades if t["direction"] == "SELL"]
        wins = [t for t in sell_trades if t.get("pnl", 0) > 0]
        win_rate = len(wins) / len(sell_trades) if sell_trades else 0.0

        best_trade = max(sell_trades, key=lambda t: t.get("pnl", 0), default=None)
        worst_trade = min(sell_trades, key=lambda t: t.get("pnl", 0), default=None)

        return {
            "total_value": round(total_value, 2),
            "cash": round(state.cash, 2),
            "position_value": round(pos_value, 2),
            "realized_pnl": round(realized_pnl, 2),
            "unrealized_pnl": round(unrealized, 2),
            "total_return": round(total_return, 2),
            "total_return_pct": round(total_return_pct, 4),
            "win_rate": round(win_rate, 4),
            "best_trade": best_trade,
            "worst_trade": worst_trade,
            "num_trades": len(state.trades),
            "num_sell_trades": len(sell_trades),
            "num_open_positions": len(state.positions),
            "lambo_value": lambo_value(total_value),
            "lambo_pct": round(total_value / LAMBO_PRICE_EUR * 100, 4),
            "start_budget": state.start_budget,
            "positions": positions_d,
            "closed_trades": sell_trades,
        }

    # ------------------------------------------------------------------
    # 3d. get_performance_chart
    # ------------------------------------------------------------------

    def get_performance_chart(self) -> pd.DataFrame:
        """
        Gibt die Portfolio-Wert-Zeitreihe als DataFrame zurück.

        Returns:
            DataFrame mit Spalten: timestamp (DatetimeIndex), value,
            return_pct, drawdown_pct
            Geeignet für Plotly-Chart.
        """
        state = self.load()
        if not state.equity_ts:
            # Nur Startpunkt
            return pd.DataFrame(
                [
                    {
                        "timestamp": state.created_at,
                        "value": state.start_budget,
                        "return_pct": 0.0,
                        "drawdown_pct": 0.0,
                    }
                ]
            )

        df = pd.DataFrame(state.equity_ts)
        df["timestamp"] = pd.to_datetime(df["ts"])
        df["value"] = df["value"].astype(float)
        df["return_pct"] = (df["value"] / state.start_budget - 1) * 100

        # Drawdown
        peak = df["value"].cummax()
        df["drawdown_pct"] = (df["value"] - peak) / peak.replace(0, float("nan")) * 100

        return df[["timestamp", "value", "return_pct", "drawdown_pct"]].reset_index(drop=True)

    # ------------------------------------------------------------------
    # 5. auto_trade
    # ------------------------------------------------------------------

    def _check_risk_exit(
        self, state: PortfolioState, symbol: str, current_price: float
    ) -> tuple[str, dict]:
        """Schließt die Position bei Stop-Loss/Take-Profit. Gibt (decision, trade_result) zurück."""
        open_pos = state.positions.get(symbol)
        if open_pos:
            sl = open_pos.get("stop_loss")
            tp = open_pos.get("take_profit")
            if sl and current_price <= sl:
                res = self.close_position(
                    symbol=symbol,
                    price=current_price,
                    reasoning=f"Stop-Loss ausgelöst ({current_price:.2f} ≤ {sl:.2f})",
                )
                return ("STOP_LOSS" if res.get("ok") else "SELL_FAILED"), res
            if tp and current_price >= tp:
                res = self.close_position(
                    symbol=symbol,
                    price=current_price,
                    reasoning=f"Take-Profit erreicht ({current_price:.2f} ≥ {tp:.2f})",
                )
                return ("TAKE_PROFIT" if res.get("ok") else "SELL_FAILED"), res
        return "HOLD", {}

    def _open_long(
        self,
        state: PortfolioState,
        symbol: str,
        df: pd.DataFrame,
        current_price: float,
        invest_pct: float,
        signal_label: str,
        reasoning: str,
        method: str,
    ) -> tuple[str, dict]:
        """Eröffnet eine Long-Position mit ATR-Stops und Risk-Manager-Größe."""
        from modules.risk_manager import RiskManager

        rm = RiskManager()
        # Stop-Loss/Take-Profit via ATR, Größe über Risk-Manager
        sl_price, tp_price = rm.compute_stops(df, current_price)
        fx = fx_to_eur(currency(symbol))
        _pos_val = sum(
            p["quantity"] * (p.get("last_price") or p["avg_price"])
            for p in state.positions.values()
        )
        equity = state.cash + _pos_val
        risk_qty = rm.position_size(equity, current_price * fx, sl_price * fx)
        # Budget-Cap: invest_pct des Cashs abzüglich Ordergebühr
        invest_eur = max(state.cash * invest_pct - self.order_cost, 0.0)
        _, spread_pct, fee_pct = trade_costs(symbol, state.order_cost, state.spread_pct)
        cash_qty = invest_eur / (current_price * fx * (1 + (spread_pct + fee_pct) / 100))
        quantity = min(risk_qty, cash_qty) if risk_qty > 0 else 0.0
        if quantity <= 0:
            return "HOLD_RISK_LIMIT", {}
        trade_result = self.place_order(
            symbol=symbol,
            direction="BUY",
            quantity=quantity,
            price=current_price,
            signal=f"{signal_label} SL:{sl_price:.2f} TP:{tp_price:.2f}",
            reasoning=reasoning,
            method=method,
        )
        if not trade_result.get("ok"):
            return "BUY_FAILED", trade_result
        # Stops an der Position persistieren (für Exits)
        st2 = self.load()
        if symbol in st2.positions:
            st2.positions[symbol]["stop_loss"] = sl_price
            st2.positions[symbol]["take_profit"] = tp_price
            self.save(st2)
        return "BUY", trade_result

    def strategy_trade(
        self,
        symbol: str,
        strategy_key: str,
        params: dict,
        invest_pct: float = 0.2,
        label: str = "",
        interval: str = "1d",
    ) -> dict[str, object]:
        """
        Handelt EIN Signal einer regelbasierten Strategie (ohne LLM).

        Berechnet die Zielposition (investiert/Cash) aus den aktuellen Daten:
        Stops zuerst, dann Kauf bei Ziel=1 ohne Position bzw. Verkauf bei
        Ziel=0 mit Position. Erneutes Ausführen ist idempotent.
        """
        from modules.data_fetcher import fetch_ohlcv
        from modules.strategies import STRATEGIES

        strat = STRATEGIES.get(strategy_key)
        if strat is None:
            return {"decision": "SKIP", "reason": f"Unbekannte Strategie '{strategy_key}'"}
        # Gleiche Zeitebene wie bei der Auswahl – sonst passen die Parameter nicht
        df = fetch_ohlcv(symbol, period="2y" if interval == "1d" else "60d", interval=interval)
        if df.empty:
            return {"decision": "SKIP", "reason": "Kein Kurs abrufbar"}
        target = int(strat.positions(df, params).iloc[-1] >= 0.5)
        current_price = float(df["Close"].iloc[-1])
        name = label or strat.label
        state = self.load()

        decision, trade_result = self._check_risk_exit(state, symbol, current_price)
        if decision == "HOLD":
            if target == 1 and symbol not in state.positions:
                if state.cash > self.order_cost * 3:
                    decision, trade_result = self._open_long(
                        state,
                        symbol,
                        df,
                        current_price,
                        invest_pct,
                        signal_label=f"STRAT/{strategy_key}",
                        reasoning=f"Strategie '{name}' ist investiert.",
                        method=name,
                    )
                else:
                    decision = "HOLD_LOW_CASH"
            elif target == 0 and symbol in state.positions:
                trade_result = self.close_position(
                    symbol=symbol,
                    price=current_price,
                    reasoning=f"Strategie '{name}' signalisiert Cash.",
                )
                decision = "SELL" if trade_result.get("ok") else "SELL_FAILED"
            else:
                decision = "HOLD_ALREADY_IN" if target == 1 else "HOLD_NO_POSITION"

        summary = self.get_portfolio_summary({symbol: current_price})
        entry = {
            "cycle": 1,
            "symbol": symbol,
            "method": name,
            "prediction": "UP" if target == 1 else "DOWN",
            "confidence": 1.0,
            "current_price": current_price,
            "decision": decision,
            "reasoning": f"Strategie '{name}' → {'investiert' if target else 'Cash'}",
            "pnl": trade_result.get("pnl", 0.0),
            "portfolio_value": summary["total_value"],
            "lambo_value": summary["lambo_value"],
            "timestamp": _now(),
        }
        state2 = self.load()
        state2.auto_log.append(entry)
        state2.auto_log = state2.auto_log[-50:]
        self.save(state2)
        return entry

    def auto_trade(
        self,
        symbol: str,
        model_name: str,
        cycles: int = 5,
        method: str = "Auto (KI wählt)",
        invest_pct: float = 0.2,  # Anteil des Cashs je BUY-Signal
        provider: str | None = None,
    ) -> list[dict[str, object]]:
        """
        Automatischer Trading-Modus:
        - Holt KI-Vorhersage via StockTrainer
        - Kauft bei UP-Signal (invest_pct des verfügbaren Cashs), setzt dabei
          ATR-basierte Stop-Loss/Take-Profit-Marken auf der Position
        - Prüft bei jedem Zyklus zuerst diese Stops (unabhängig von der
          nächsten LLM-Vorhersage), bevor es neue UP/DOWN-Signale auswertet
        - Schließt offene Position bei DOWN-Signal
        - Ignoriert NEUTRAL
        - Loggt alle Entscheidungen mit Begründung

        Hinweis: Stop-Loss/Take-Profit werden NUR für Positionen gesetzt,
        die auto_trade() selbst eröffnet hat. Über den Tab "Manuelle Order"
        gekaufte Positionen haben keine Stops und werden von dieser
        Risiko-Prüfung nicht automatisch geschlossen, selbst wenn sie
        gleichzeitig offen sind.

        Args:
            symbol:     Aktien-Symbol
            model_name: Ollama-Modellname
            cycles:     Anzahl Trainingszyklen / Vorhersagen
            method:     Analysemethode ("Auto (KI wählt)" → StockTrainer.auto_mode)
            invest_pct: Anteil des Cashs der pro BUY investiert wird (0.0–1.0)
            provider:   Optionaler LLM-Provider-Name, durchgereicht an den
                        Trainer, damit die UI-Auswahl auch hier gilt statt
                        stillschweigend auf den .env-Default zu fallen.

        Returns:
            Liste der Auto-Log-Einträge dieser Session
        """
        from modules.data_fetcher import fetch_ohlcv
        from modules.trainer import StockTrainer

        trainer = StockTrainer()
        log = []

        for i in range(cycles):
            # Vorhersage holen
            if method == "Auto (KI wählt)":
                result = trainer.auto_mode(symbol, model_name, provider=provider)
            else:
                result = trainer.run_training_cycle(symbol, method, model_name, provider=provider)

            if result.get("error"):
                entry = {
                    "cycle": i + 1,
                    "symbol": symbol,
                    "decision": "SKIP",
                    "reason": result["error"],
                    "timestamp": _now(),
                }
                log.append(entry)
                continue

            prediction = result.get("prediction")
            confidence = result.get("confidence", 0.0)
            reasoning = result.get("reasoning", "")
            used_method = result.get("method", method)

            # Aktuellen Kurs laden. "1mo" statt "5d", damit compute_stops()
            # unten tatsächlich ein ATR(14) berechnen kann (mind. 14
            # Handelstage Historie) statt eines faktischen ATR(3-5).
            df = fetch_ohlcv(symbol, period="1mo")
            if df.empty:
                log.append({"cycle": i + 1, "decision": "SKIP", "reason": "Kein Kurs abrufbar"})
                continue
            current_price = float(df["Close"].iloc[-1])

            state = self.load()

            # Trading-Logik
            decision = "HOLD"
            trade_result: dict = {}

            # 0. Risk-Exits zuerst: Stop-Loss / Take-Profit der offenen Position
            #    prüfen – unabhängig von der LLM-Vorhersage (begrenzt Verluste
            #    auch wenn das Modell weiter UP sagt).
            decision, trade_result = self._check_risk_exit(state, symbol, current_price)

            if decision != "HOLD":
                pass  # Risk-Exit hat bereits gehandelt

            elif prediction == "UP" and confidence >= 0.5:
                # Kaufen falls keine offene Position UND genug Cash
                if symbol not in state.positions and state.cash > self.order_cost * 3:
                    decision, trade_result = self._open_long(
                        state,
                        symbol,
                        df,
                        current_price,
                        invest_pct,
                        signal_label=f"UP/{confidence:.0%}",
                        reasoning=reasoning,
                        method=used_method,
                    )
                else:
                    decision = "HOLD_ALREADY_IN" if symbol in state.positions else "HOLD_LOW_CASH"

            elif prediction == "DOWN" and confidence >= 0.5:
                # Verkaufen falls Position offen
                if symbol in state.positions:
                    trade_result = self.close_position(
                        symbol=symbol,
                        price=current_price,
                        reasoning=reasoning,
                    )
                    decision = "SELL" if trade_result.get("ok") else "SELL_FAILED"
                else:
                    decision = "HOLD_NO_POSITION"
            else:
                decision = "HOLD_NEUTRAL"

            summary = self.get_portfolio_summary({symbol: current_price})
            entry = {
                "cycle": i + 1,
                "symbol": symbol,
                "method": used_method,
                "prediction": prediction,
                "confidence": confidence,
                "current_price": current_price,
                "decision": decision,
                "reasoning": reasoning[:300],
                "pnl": trade_result.get("pnl", 0.0),
                "portfolio_value": summary["total_value"],
                "lambo_value": summary["lambo_value"],
                "timestamp": _now(),
            }
            log.append(entry)

            # Im Portfolio-Zustand persistieren
            state2 = self.load()
            state2.auto_log.extend(log[-1:])
            state2.auto_log = state2.auto_log[-50:]  # Maximal 50 Einträge
            self.save(state2)

        return log
