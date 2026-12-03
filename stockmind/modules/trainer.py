"""
StockMind – Trainings-Engine
StockTrainer-Klasse: LLM-gestützte Zyklen, Methoden-Scoring, Persistenz je Symbol.
Modul-Funktionen bleiben erhalten (Compat: predictor.py, app.py).
"""

from __future__ import annotations

import json
import math
import os
import re
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
from config import (
    ANALYSIS_METHODS,
    TRAINING_STATE_DIR,
)

from modules import ml_model
from modules.bandits import (  # noqa: F401  (re-export)
    _BANDIT_NAMES,
    BanditBase,
    DiscountedUCB1,
    ThompsonSamplingBandit,
    UCB1Bandit,
    _make_comparison_figure,
    _replay_method_scores,
    compare_bandits,
    get_bandit,
)
from modules.features import build_features  # noqa: F401  (re-export)
from modules.logger import logger
from modules.persistence import _ROOT_DIR, _atomic_write_json, _safe_ticker  # noqa: F401

logger.debug(f"Module loaded: {__name__}")

# Methoden ohne "Auto (KI wählt)"
_METHODS = [m for m in ANALYSIS_METHODS if m != "Auto (KI wählt)"]


# ===========================================================================
# StockTrainer – Klasse
# ===========================================================================


class StockTrainer:
    """
    LLM-gestützte Trainings-Engine pro Aktien-Symbol.

    Persistiert Zustand als JSON unter data/training_state/{SYMBOL}.json.
    Jeder Trainingszyklus:
      1. Lädt OHLCV-Daten (6 Monate)
      2. Bereitet Kontext der letzten 60 Kerzen vor
      3. Fragt das LLM nach einer Richtungsvorhersage (UP/DOWN/NEUTRAL)
      4. Validiert gegen die tatsächliche letzte Kerze (Backtest)
      5. Speichert Ergebnis und aktualisiert method_scores

    State-Schema:
      symbol, cycles, accuracy_history, current_accuracy,
      best_method, method_scores, last_trained, model_used, insights,
      accuracy (Legacy), feature_importance (Legacy), training_log (Legacy)
    """

    TRAINING_PERIOD = "6mo"
    CANDLE_WINDOW = 60  # Kerzen im LLM-Kontext
    MAX_INSIGHTS = 15  # Maximale gespeicherte Insights
    TABLE_ROWS = 20  # Detailzeilen in der Kerzen-Tabelle
    NEUTRAL_BAND_PCT = 0.25  # |Änderung| unterhalb → Ist-Richtung NEUTRAL

    def __init__(self, base_dir: str | None = None) -> None:
        root = Path(os.path.dirname(os.path.dirname(__file__)))
        self._state_dir = root / (base_dir or TRAINING_STATE_DIR)
        self._state_dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------
    # State-Verwaltung
    # ------------------------------------------------------------------

    def _state_path(self, symbol: str) -> Path:
        return self._state_dir / f"{_safe_ticker(symbol)}.json"

    def _default_state(self, symbol: str) -> dict:
        return {
            # Neue Felder (Spec)
            "symbol": symbol.upper(),
            "cycles": 0,
            "accuracy_history": [],
            "current_accuracy": 0.0,
            "best_method": None,
            "method_scores": {},
            "last_trained": None,
            "model_used": None,
            "insights": [],
            # Legacy-Felder (app.py / predictor.py)
            "accuracy": None,
            "feature_importance": {},
            "training_log": [],
        }

    def load_state(self, symbol: str) -> dict:
        """Lädt Zustand aus JSON, füllt fehlende Schlüssel mit Defaults."""
        path = self._state_path(symbol)
        if not path.exists():
            return self._default_state(symbol)
        try:
            with open(path) as f:
                state = json.load(f)
        except (json.JSONDecodeError, OSError) as exc:
            logger.warning(
                f"Trainingszustand {path.name} unlesbar ({exc}) – Neustart mit Defaults."
            )
            return self._default_state(symbol)
        # Schema-Migration: fehlende Schlüssel ergänzen
        defaults = self._default_state(symbol)
        for key, val in defaults.items():
            state.setdefault(key, val)
        # "ticker" → "symbol" Migration (alte Dateien)
        if "ticker" in state and "symbol" not in state:
            state["symbol"] = state["ticker"]
        return state

    def _save_state(self, state: dict) -> None:
        _atomic_write_json(self._state_path(state["symbol"]), state)

    def list_trained(self) -> list[str]:
        return [p.stem for p in self._state_dir.glob("*.json")]

    # ------------------------------------------------------------------
    # 3. run_training_cycle
    # ------------------------------------------------------------------

    def run_training_cycle(
        self,
        symbol: str,
        method: str,
        model_name: str,
        provider: str | None = None,
    ) -> dict:
        """
        Führt einen Trainingszyklus durch:
        - Lädt OHLCV-Daten (6 Monate)
        - Erstellt LLM-Prompt mit letzten 60 Kerzen + Methoden-Indikatoren
        - Holt Vorhersage vom LLM (UP / DOWN / NEUTRAL)
        - Validiert gegen tatsächliche letzte Kerze
        - Aktualisiert State und gibt Ergebnis zurück

        Args:
            provider: Optionaler LLM-Provider-Name ("ollama"|"nvidia"); wird
                an is_llm_ready()/query_model() durchgereicht. None fällt auf
                den .env-Default zurück (siehe get_provider()).

        Returns:
            {"prediction": "UP", "confidence": 0.73, "reasoning": "...",
             "correct": True, "actual": "UP", "cycle": 5,
             "method": "RSI", "method_accuracy": 0.6, "overall_accuracy": 0.64}
        """
        from modules.data_fetcher import fetch_ohlcv
        from modules.model_manager import is_llm_ready, query_model

        # --- Daten laden ---
        df = fetch_ohlcv(symbol, period=self.TRAINING_PERIOD)
        if df.empty:
            err = df.attrs.get("error", "Keine Daten verfügbar")
            return self._error_result(err, symbol, method)

        if len(df) < 30:
            return self._error_result(
                f"Zu wenige Datenpunkte: {len(df)} (mind. 30)", symbol, method
            )

        # --- Backtest-Setup: zufälliger Validierungs-Cutoff ---
        # Ein fester Cutoff am letzten Balken würde in jedem Zyklus denselben
        # Tag bewerten – N Zyklen wären dann N Wiederholungen EINER Beobachtung.
        rng = np.random.default_rng()
        k = int(rng.integers(max(20, int(len(df) * 0.6)), len(df)))
        train_df = df.iloc[:k]  # LLM sieht nur Daten vor dem Validierungs-Bar
        close_prev = float(df["Close"].iloc[k - 1])
        close_now = float(df["Close"].iloc[k])
        actual_chg = (close_now - close_prev) / close_prev * 100
        # Dead-Band: kleine Bewegungen zählen als NEUTRAL – sonst kann eine
        # korrekte NEUTRAL-Vorhersage nie als Treffer gewertet werden
        if abs(actual_chg) < self.NEUTRAL_BAND_PCT:
            actual_dir = "NEUTRAL"
        else:
            actual_dir = "UP" if close_now > close_prev else "DOWN"

        # --- LLM-Anfrage ---
        if not is_llm_ready(provider):
            return self._error_result("KI-Anbieter nicht erreichbar", symbol, method)

        prompt = self._build_prompt(symbol, train_df, method)
        system = self._system_prompt()
        try:
            raw_response = query_model(
                model_name, prompt, system, temperature=0.1, provider=provider
            )
        except Exception as exc:
            logger.error(f"LLM-Anfrage fehlgeschlagen ({symbol}, {method}): {exc}")
            return self._error_result(str(exc), symbol, method)

        # --- Antwort parsen ---
        parsed = self._parse_llm_response(raw_response)
        prediction = parsed.get("prediction", "NEUTRAL")
        confidence = float(parsed.get("confidence", 0.5))
        reasoning = str(parsed.get("reasoning", raw_response[:300]))

        correct = prediction == actual_dir

        # --- State aktualisieren ---
        state = self.load_state(symbol)
        state["cycles"] += 1
        state["last_trained"] = datetime.now().isoformat()
        state["model_used"] = model_name

        # Method score (laufender Durchschnitt)
        prev_score = state["method_scores"].get(method)
        n_method = sum(1 for e in state["accuracy_history"] if e.get("method") == method)
        if prev_score is None:
            new_score = 1.0 if correct else 0.0
        else:
            new_score = (prev_score * n_method + (1.0 if correct else 0.0)) / (n_method + 1)
        state["method_scores"][method] = round(new_score, 4)

        # Best method
        state["best_method"] = max(state["method_scores"], key=lambda k: state["method_scores"][k])

        # Gesamtgenauigkeit
        prev_correct = sum(1 for e in state["accuracy_history"] if e.get("correct", False))
        state["current_accuracy"] = round(
            (prev_correct + (1 if correct else 0)) / state["cycles"], 4
        )
        state["accuracy"] = state["current_accuracy"]  # Legacy

        # Accuracy-History-Eintrag
        state["accuracy_history"].append(
            {
                "cycle": state["cycles"],
                "timestamp": state["last_trained"],
                "method": method,
                "prediction": prediction,
                "actual": actual_dir,
                "actual_change_pct": round(actual_chg, 3),
                "correct": correct,
                "confidence": round(confidence, 3),
                "accuracy_snapshot": state["current_accuracy"],
            }
        )

        # Insight speichern
        tick = "✓" if correct else "✗"
        insight = (
            f"[{state['cycles']}] {method}: {prediction} → {actual_dir} {tick} "
            f"({actual_chg:+.2f}%) | {reasoning[:180]}"
        )
        state["insights"].append(insight)
        state["insights"] = state["insights"][-self.MAX_INSIGHTS :]

        # Legacy training_log
        state["training_log"].append(
            {
                "cycle": state["cycles"],
                "timestamp": state["last_trained"],
                "method": method,
                "accuracy": state["current_accuracy"],
            }
        )

        self._save_state(state)

        return {
            "prediction": prediction,
            "confidence": round(confidence, 3),
            "reasoning": reasoning,
            "correct": correct,
            "actual": actual_dir,
            "actual_change_pct": round(actual_chg, 3),
            "cycle": state["cycles"],
            "method": method,
            "method_accuracy": round(new_score, 3),
            "overall_accuracy": state["current_accuracy"],
            "symbol": symbol.upper(),
        }

    # ------------------------------------------------------------------
    # 4. auto_mode
    # ------------------------------------------------------------------

    def auto_mode(
        self,
        symbol: str,
        model_name: str,
        bandit_name: str = "UCB1",
        provider: str | None = None,
    ) -> dict:
        """
        Wählt automatisch die nächste zu testende Methode nach dem gewählten
        Bandit-Algorithmus.

        Args:
            symbol:      Aktien-Symbol.
            model_name:  LLM-Modellname.
            bandit_name: "UCB1" | "D-UCB" | "Thompson"
            provider:    Optionaler LLM-Provider-Name, durchgereicht an
                         run_training_cycle().

        Returns:
            run_training_cycle-Ergebnis + {"selected_method", "preferred_method",
            "bandit_used"}
        """
        bandit = get_bandit(bandit_name)
        state = self.load_state(symbol)
        selected_method = self._select_next_method(state, bandit=bandit)
        result = self.run_training_cycle(symbol, selected_method, model_name, provider=provider)

        updated_state = self.load_state(symbol)
        result["selected_method"] = selected_method
        result["preferred_method"] = updated_state.get("best_method") or selected_method
        result["bandit_used"] = bandit_name
        return result

    def _select_next_method(
        self,
        state: dict,
        bandit: BanditBase | None = None,
    ) -> str:
        """
        Wählt die nächste Methode.

        Ungetestete Methoden werden immer zuerst priorisiert.
        Danach entscheidet der übergebene Bandit.

        Args:
            state:  Aktueller Trainingszustand.
            bandit: BanditBase-Instanz; None → UCB1Bandit (Rückwärtskompatibilität).
        """
        method_scores = state.get("method_scores", {})

        untested = [m for m in _METHODS if m not in method_scores]
        if untested:
            return untested[0]

        if bandit is None:
            bandit = UCB1Bandit()

        return bandit.select(state, _METHODS)

    # ------------------------------------------------------------------
    # 5. get_next_prediction
    # ------------------------------------------------------------------

    def get_next_prediction(
        self, symbol: str, model_name: str, provider: str | None = None
    ) -> dict:
        """
        Gibt eine neue Vorhersage mit der bisher besten Methode zurück.
        Fällt auf die erste verfügbare Methode zurück wenn kein Training vorliegt.

        Returns:
            run_training_cycle-Ergebnis (validiert gegen letzte bekannte Kerze)
        """
        state = self.load_state(symbol)
        best_method = state.get("best_method")
        if not best_method or best_method not in state.get("method_scores", {}):
            best_method = _METHODS[0]
        result = self.run_training_cycle(symbol, best_method, model_name, provider=provider)
        result["is_best_method_prediction"] = True
        return result

    # ------------------------------------------------------------------
    # Prompt-Aufbau
    # ------------------------------------------------------------------

    def _system_prompt(self) -> str:
        return (
            "Du bist ein quantitativer Finanzanalyst bei StockMind. "
            "Du analysierst Kursdaten und technische Indikatoren. "
            "Antworte AUSSCHLIESSLICH mit dem verlangten JSON-Objekt. "
            "Kein Text außerhalb des JSON. Antworte auf Deutsch."
        )

    @staticmethod
    def _anonymize(df: pd.DataFrame) -> pd.DataFrame:
        """
        Entfernt alles, woran ein LLM den Wert und den Zeitraum erkennen könnte.

        Das LLM hat Kursverläufe der Vergangenheit im Training gesehen. Mit Ticker,
        echten Daten und echten Preisen im Prompt könnte es sich an den
        tatsächlichen Folgetag "erinnern" – die gemessene Trefferquote wäre dann
        geschönt. Daher: Kurse auf 100 normiert (Verhältnisse und damit alle
        Indikator-Aussagen bleiben gleich), Volumen relativ zum Mittel,
        Datum durch T-n ersetzt.
        """
        out = df.copy()
        scale = 100.0 / float(out["Close"].iloc[0])
        for col in ("Open", "High", "Low", "Close"):
            if col in out.columns:
                out[col] = out[col] * scale
        if "Volume" in out.columns:
            mean_vol = float(out["Volume"].replace(0, np.nan).mean() or 0)
            out["Volume"] = out["Volume"] / mean_vol * 1e6 if mean_vol > 0 else 0.0
        n = len(out)
        out.index = [f"T-{n - 1 - i}" if i < n - 1 else "T-0" for i in range(n)]
        return out[[c for c in ("Open", "High", "Low", "Close", "Volume") if c in out.columns]]

    def _build_prompt(self, symbol: str, df: pd.DataFrame, method: str) -> str:
        """
        Erstellt einen strukturierten LLM-Prompt mit:
        - Kompakter Kerzen-Tabelle (letzte 20 Zeilen im Detail)
        - 60-Tage-Zusammenfassung
        - Methoden-spezifischen Indikatoren
        """
        ctx = self._anonymize(df.tail(self.CANDLE_WINDOW))
        n = len(ctx)

        summary = self._format_summary(ctx)
        table = self._format_candle_table(ctx)
        ind_text = self._format_indicators(ctx, method)

        latest_close = float(ctx["Close"].iloc[-1])
        prev_close = float(ctx["Close"].iloc[-2])
        day_chg = (latest_close - prev_close) / prev_close * 100

        return (
            f"Aktie: anonymisiert (Kurse auf 100 normiert)  |  Analyse-Methode: {method}\n\n"
            f"=== {n}-TAGE-ZUSAMMENFASSUNG ===\n{summary}\n\n"
            f"=== KERZEN-DETAILS (letzte {self.TABLE_ROWS} Handelstage) ===\n{table}\n\n"
            f"=== AKTUELLE INDIKATOREN ({method}) ===\n{ind_text}\n\n"
            f"Letzter Schlusskurs : {latest_close:.2f}  ({day_chg:+.2f}% zum Vortag)\n\n"
            "=== AUFGABE ===\n"
            f'Erstelle basierend auf der Methode "{method}" eine Vorhersage '
            "für den NÄCHSTEN Handelstag.\n"
            "Antworte NUR mit exakt diesem JSON (kein weiterer Text):\n\n"
            '{"prediction": "UP", "confidence": 0.75, '
            '"reasoning": "Kurze Begründung auf Deutsch"}\n\n'
            'prediction: "UP" (Kurs steigt) | "DOWN" (Kurs fällt) | "NEUTRAL" (seitwärts)\n'
            "confidence: 0.0 (unsicher) … 1.0 (sehr sicher)"
        )

    def _format_summary(self, df: pd.DataFrame) -> str:
        close = df["Close"]
        volume = df["Volume"]
        start_p = float(close.iloc[0])
        end_p = float(close.iloc[-1])
        trend = (end_p - start_p) / start_p * 100
        lines = [
            f"Zeitraum   : {str(df.index[0])[:10]} – {str(df.index[-1])[:10]} ({len(df)} Tage)",
            f"Kurs-Range : {float(close.min()):.2f} – {float(close.max()):.2f}",
            f"Trend      : {trend:+.2f}% (Start {start_p:.2f} → Aktuell {end_p:.2f})",
            f"Ø Volumen  : {float(volume.mean()):,.0f}  |  "
            f"Vol-Trend  : {'zunehmend' if float(volume.iloc[-5:].mean()) > float(volume.iloc[-20:-5].mean()) else 'abnehmend'}",
        ]
        return "\n".join(lines)

    def _format_candle_table(self, df: pd.DataFrame) -> str:
        """Letzte TABLE_ROWS Kerzen als kompakte Tabelle."""
        rows = df.tail(self.TABLE_ROWS)
        header = "Datum       | Schluss | Δ%    | Volumen"
        lines = [header, "-" * len(header)]
        prev = float(rows["Close"].iloc[0])
        for i, (idx, row) in enumerate(rows.iterrows()):
            c = float(row["Close"])
            chg = (c - prev) / prev * 100 if i > 0 else 0.0
            vol = float(row["Volume"])
            vol_str = f"{vol / 1e6:.1f}M" if vol >= 1e6 else f"{vol / 1e3:.0f}K"
            lines.append(f"{str(idx)[:10]} | {c:7.2f}  | {chg:+5.2f} | {vol_str}")
            prev = c
        return "\n".join(lines)

    def _format_indicators(self, df: pd.DataFrame, method: str) -> str:
        """Berechnet und formatiert methoden-spezifische Indikatoren."""
        close = df["Close"]
        lines: list[str] = []

        # --- RSI ---
        rsi_val = self._get_rsi(close)
        rsi_txt = "überkauft" if rsi_val > 70 else ("überverkauft" if rsi_val < 30 else "neutral")
        lines.append(f"RSI(14)         : {rsi_val:.1f}  [{rsi_txt}]")

        # --- MACD ---
        ema12 = close.ewm(span=12, adjust=False).mean()
        ema26 = close.ewm(span=26, adjust=False).mean()
        macd = ema12 - ema26
        sig = macd.ewm(span=9, adjust=False).mean()
        hist = macd - sig
        h_last = float(hist.iloc[-1])
        h_prev = float(hist.iloc[-2])
        cross = (
            "Bullish Crossover"
            if h_last > 0 > h_prev
            else ("Bearish Crossover" if h_last < 0 < h_prev else "")
        )
        lines.append(
            f"MACD-Histogramm : {h_last:+.4f}  "
            f"({'steigend' if h_last > h_prev else 'fallend'})"
            f"{'  ← ' + cross if cross else ''}"
        )

        # --- Bollinger Bands ---
        bb_mid = close.rolling(20).mean()
        bb_std = close.rolling(20).std()
        bb_up = bb_mid + 2 * bb_std
        bb_lo = bb_mid - 2 * bb_std
        bb_pct = (close - bb_lo) / (bb_up - bb_lo).replace(0, float("nan"))
        bpct = float(bb_pct.iloc[-1]) if not bb_pct.isna().iloc[-1] else 0.5
        lines.append(
            f"Bollinger %B    : {bpct:.2f}  "
            f"({'über oberem Band' if bpct > 1 else 'unter unterem Band' if bpct < 0 else f'{bpct * 100:.0f}% der Bandbreite'})"
        )

        # --- SMAs ---
        for w in (20, 50, 200):
            if len(close) >= w:
                sma = float(close.rolling(w).mean().iloc[-1])
                price = float(close.iloc[-1])
                pos = "darüber" if price > sma else "darunter"
                lines.append(f"SMA({w:<3})         : {sma:.2f}  [Kurs {pos}]")

        # --- Methoden-spezifische Extras ---
        if method == "SMA Crossover":
            if len(close) >= 50:
                sma20 = float(close.rolling(20).mean().iloc[-1])
                sma50 = float(close.rolling(50).mean().iloc[-1])
                prev20 = float(close.rolling(20).mean().iloc[-2])
                prev50 = float(close.rolling(50).mean().iloc[-2])
                if prev20 <= prev50 and sma20 > sma50:
                    lines.append("SMA-Signal      : Golden Cross (bullisch)")
                elif prev20 >= prev50 and sma20 < sma50:
                    lines.append("SMA-Signal      : Death Cross (bärisch)")
                else:
                    lines.append(f"SMA-Signal      : SMA20 {'>' if sma20 > sma50 else '<'} SMA50")

        elif method == "Support/Resistance":
            sr_levels = self._calc_support_resistance(df)
            price = float(close.iloc[-1])
            resistances = sorted([lv for lv in sr_levels if lv > price])[:2]
            supports = sorted([lv for lv in sr_levels if lv <= price], reverse=True)[:2]
            lines.append(
                f"Widerstände     : {', '.join(f'{x:.2f}' for x in resistances) or 'keine'}"
            )
            lines.append(f"Unterstützungen : {', '.join(f'{x:.2f}' for x in supports) or 'keine'}")

        elif method == "Candlestick Patterns":
            patterns = self._detect_candle_patterns(df.tail(5))
            lines.append(
                f"Kerzen-Muster   : {', '.join(patterns) if patterns else 'kein klares Muster'}"
            )

        return "\n".join(lines)

    # ------------------------------------------------------------------
    # Technische Hilfsberechnungen
    # ------------------------------------------------------------------

    @staticmethod
    def _get_rsi(close: pd.Series, period: int = 14) -> float:
        delta = close.diff()
        gain = delta.clip(lower=0).rolling(period).mean()
        loss = (-delta.clip(upper=0)).rolling(period).mean()
        rs = gain / loss.replace(0, float("nan"))
        rsi = 100 - (100 / (1 + rs))
        val = float(rsi.iloc[-1])
        return val if not math.isnan(val) else 50.0

    @staticmethod
    def _calc_support_resistance(df: pd.DataFrame, window: int = 5) -> list[float]:
        """Lokale Hochs und Tiefs als Support/Resistance-Niveaus."""
        highs = df["High"]
        lows = df["Low"]
        levels: list[float] = []
        for i in range(window, len(df) - window):
            h = float(highs.iloc[i])
            lo = float(lows.iloc[i])
            if h == float(highs.iloc[i - window : i + window + 1].max()):
                levels.append(h)
            if lo == float(lows.iloc[i - window : i + window + 1].min()):
                levels.append(lo)
        # Cluster: Niveaus innerhalb 0.5% zusammenfassen
        merged: list[float] = []
        for lv in sorted(levels):
            if not merged or abs(lv - merged[-1]) / merged[-1] > 0.005:
                merged.append(lv)
        return merged

    @staticmethod
    def _detect_candle_patterns(df: pd.DataFrame) -> list[str]:
        """Erkennt einfache Candlestick-Muster in den letzten Kerzen."""
        patterns: list[str] = []
        if len(df) < 2:
            return patterns

        for i in range(len(df)):
            o = float(df["Open"].iloc[i])
            h = float(df["High"].iloc[i])
            lo = float(df["Low"].iloc[i])
            c = float(df["Close"].iloc[i])
            body = abs(c - o)
            rng = h - lo if h != lo else 1e-9
            up_shd = h - max(c, o)
            dn_shd = min(c, o) - lo

            if body / rng < 0.1:
                patterns.append("Doji")
            elif dn_shd > 2 * body and up_shd < body:
                patterns.append("Hammer" if c > o else "Hanging Man")
            elif up_shd > 2 * body and dn_shd < body:
                patterns.append("Shooting Star" if c < o else "Inverted Hammer")

        # Engulfing (letzten 2 Kerzen)
        if len(df) >= 2:
            prev_o = float(df["Open"].iloc[-2])
            prev_c = float(df["Close"].iloc[-2])
            curr_o = float(df["Open"].iloc[-1])
            curr_c = float(df["Close"].iloc[-1])
            if curr_c > curr_o and prev_c < prev_o:
                if curr_o <= prev_c and curr_c >= prev_o:
                    patterns.append("Bullish Engulfing")
            elif curr_c < curr_o and prev_c > prev_o:
                if curr_o >= prev_c and curr_c <= prev_o:
                    patterns.append("Bearish Engulfing")

        return list(dict.fromkeys(patterns))  # Deduplizieren

    # ------------------------------------------------------------------
    # LLM-Antwort parsen
    # ------------------------------------------------------------------

    @staticmethod
    def _parse_llm_response(response: str) -> dict:
        """
        Parst die LLM-Antwort mit 4-stufiger Fallback-Strategie:
        1. Direkte json.loads() auf die Antwort
        2. JSON-Block aus ```json … ``` oder dem ersten {…}
        3. Regex-Extraktion von prediction + confidence
        4. Keyword-Suche (UP/DOWN/NEUTRAL, KAUFEN/VERKAUFEN)
        """
        clean = response.strip()

        # 1. Direkte Konvertierung
        try:
            data = json.loads(clean)
            return _normalize_parsed(data)
        except Exception:
            logger.debug("LLM-Antwort kein direktes JSON – versuche Extraktion")

        # 2. JSON-Block suchen
        # ```json { ... } ``` oder erstes vollständiges { ... }
        block_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", clean, re.DOTALL)
        if not block_match:
            block_match = re.search(r"(\{[^{}]*\})", clean, re.DOTALL)
        if block_match:
            try:
                data = json.loads(block_match.group(1))
                return _normalize_parsed(data)
            except Exception:
                logger.debug("JSON-Block in LLM-Antwort nicht parsebar – verwende Regex")

        # 3. Regex-Extraktion
        pred_match = re.search(
            r"\b(UP|DOWN|NEUTRAL"
            r"|STEIG[ET]N?|F[AÄ]LLT?|F[AÄ]LLEN"
            r"|SEITW[ÄA]RTS|KAUFEN|VERKAUFEN|HALTEN"
            r"|BUY|SELL|HOLD)\b",
            clean,
            re.IGNORECASE,
        )
        conf_match = re.search(
            r"(?:confidence|konfidenz|wahrscheinlichkeit)[^\d]*([01]?\.\d+)",
            clean,
            re.IGNORECASE,
        )
        if not conf_match:
            conf_match = re.search(r"\b(0\.\d{1,3}|1\.0)\b", clean)

        prediction = "NEUTRAL"
        if pred_match:
            raw = pred_match.group(1).upper()
            # Normalisierung auf UP / DOWN / NEUTRAL
            if re.match(r"UP|STEIG|KAUFEN|BUY", raw):
                prediction = "UP"
            elif re.match(r"DOWN|F[AÄ]LL|VERKAUFEN|SELL", raw):
                prediction = "DOWN"
            else:
                prediction = "NEUTRAL"

        confidence = float(conf_match.group(1)) if conf_match else 0.5

        return {
            "prediction": prediction,
            "confidence": round(min(max(confidence, 0.0), 1.0), 3),
            "reasoning": clean[:400],
        }

    # ------------------------------------------------------------------
    # Hilfsmethoden
    # ------------------------------------------------------------------

    @staticmethod
    def _error_result(error: str, symbol: str, method: str) -> dict:
        return {
            "error": error,
            "prediction": None,
            "confidence": 0.0,
            "reasoning": error,
            "correct": None,
            "actual": None,
            "cycle": 0,
            "method": method,
            "method_accuracy": None,
            "overall_accuracy": None,
            "symbol": symbol.upper(),
        }


def _normalize_parsed(data: dict) -> dict:
    """Normalisiert ein gepartes Dict auf einheitliche Schlüssel + Typen."""
    # prediction
    raw_pred = str(data.get("prediction", data.get("direction", "NEUTRAL"))).upper()
    mapping = {
        "UP": "UP",
        "STEIGT": "UP",
        "KAUFEN": "UP",
        "BUY": "UP",
        "DOWN": "DOWN",
        "FÄLLT": "DOWN",
        "VERKAUFEN": "DOWN",
        "SELL": "DOWN",
        "NEUTRAL": "NEUTRAL",
        "HOLD": "NEUTRAL",
        "HALTEN": "NEUTRAL",
        "SEITWÄRTS": "NEUTRAL",
    }
    prediction = mapping.get(raw_pred, "NEUTRAL")

    # confidence
    try:
        confidence = float(data.get("confidence", data.get("konfidenz", 0.5)))
        confidence = min(max(confidence, 0.0), 1.0)
    except (TypeError, ValueError):
        confidence = 0.5

    # reasoning
    reasoning = str(data.get("reasoning", data.get("begründung", data.get("reason", ""))))

    return {"prediction": prediction, "confidence": round(confidence, 3), "reasoning": reasoning}


# ---------------------------------------------------------------------------
# Re-Exporte (Rückwärtskompatibilität: from modules.trainer import train, …)
# ---------------------------------------------------------------------------
_file_sha256 = ml_model._file_sha256
_model_hash_path = ml_model._model_hash_path
_model_path = ml_model._model_path
build_labels = ml_model.build_labels
list_trained_stocks = ml_model.list_trained_stocks
load_model = ml_model.load_model
load_state = ml_model.load_state
save_state = ml_model.save_state
train = ml_model.train
