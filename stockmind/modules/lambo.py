"""
StockMind – Lambo-Konverter (Portfoliowert in Lamborghinis).
"""

from __future__ import annotations

from config import (
    LAMBO_PRICE_EUR,
)

from modules.logger import logger

logger.debug(f"Module loaded: {__name__}")


# ===========================================================================
# 4. Lambo-Konverter (Modul-Ebene)
# ===========================================================================


def lambo_value(eur_value: float) -> float:
    """
    Rechnet EUR in Lamborghini Aventador SVJ um.

    Beispiel: lambo_value(12_000) → 0.0224 (Lambos)

    Returns:
        Float – Anzahl Lambos (üblicherweise < 1)
    """
    if LAMBO_PRICE_EUR <= 0:
        return 0.0
    return round(eur_value / LAMBO_PRICE_EUR, 8)


def lambo_display(eur_value: float) -> str:
    """Gibt lesbaren Lambo-String zurück, z.B. '0.0224 🏎️ Lambos'."""
    lv = lambo_value(eur_value)
    if lv >= 1.0:
        return f"{lv:.4f} 🏎️ Lambos (ZIEL ERREICHT! 🎉)"
    if lv >= 0.1:
        return f"{lv:.4f} 🏎️ Lambos ({lv * 100:.1f}% eines Lambos)"
    if lv >= 0.01:
        return f"{lv:.4f} 🏎️ Lambos ({lv * 100:.2f}% eines Lambos)"
    return f"{lv:.6f} 🏎️ Lambos (noch ein langer Weg…)"


def lambo_progress(eur_value: float) -> tuple[float, str]:
    """Gibt (Prozent 0-100, Motivationstext) für den Lambo-Fortschrittsbalken zurück."""
    pct = min(100.0, eur_value / LAMBO_PRICE_EUR * 100)
    if pct >= 100:
        msg = "🏎️ LAMBO UNLOCKED! Herzlichen Glückwunsch!"
    elif pct >= 75:
        msg = "🔥 Noch ein letzter Sprint!"
    elif pct >= 50:
        msg = "💪 Halbzeit! Du schaffst das!"
    elif pct >= 25:
        msg = "📈 Solide Basis. Weiter so!"
    elif pct >= 10:
        msg = "🌱 Guter Start. Geduld zahlt sich aus."
    else:
        msg = "🐣 Der erste Schritt ist getan."
    return pct, msg
