"""
StockMind – gemeinsame Helfer für das Speichern von Trainingsdaten.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from modules.features import build_features  # noqa: F401  (re-export)

# Repo-Root als Anker für alle Persistenz-Pfade (unabhängig vom CWD)
_ROOT_DIR = Path(os.path.dirname(os.path.dirname(__file__)))


def _safe_ticker(ticker: str) -> str:
    """
    Sanitisiert einen Ticker für die Verwendung als Dateiname.
    Pfad-Separatoren und Sonderzeichen werden ersetzt, führende Punkte
    entfernt (kein Traversal wie '../../x', keine versteckten Dateien).
    """
    cleaned = re.sub(r"[^A-Za-z0-9.^=-]", "_", ticker.upper()).lstrip(".")
    return cleaned or "_"


def _atomic_write_json(path: Path, payload: dict) -> None:
    """Schreibt JSON atomar (tmp + os.replace) – kein Datenverlust bei Crash."""
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w") as f:
        json.dump(payload, f, indent=2, default=str)
    os.replace(tmp, path)
