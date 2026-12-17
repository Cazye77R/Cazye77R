"""
StockMind – sklearn-Modell je Ticker: Training, sichere Persistenz (Hash), Laden.
Dazu die modulweiten Zustands-Helfer (load_state/save_state).
"""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path
from typing import Optional

import joblib
import numpy as np
import pandas as pd
from config import (
    TRAINING_STATE_DIR,
)
from sklearn.ensemble import GradientBoostingClassifier
from sklearn.metrics import balanced_accuracy_score
from sklearn.model_selection import TimeSeriesSplit
from sklearn.preprocessing import StandardScaler
from sklearn.utils.class_weight import compute_sample_weight

from modules.features import build_features
from modules.logger import logger
from modules.persistence import _ROOT_DIR, _atomic_write_json, _safe_ticker

# ===========================================================================
# Modul-Funktionen (Backward-Kompatibilität für app.py und predictor.py)
# ===========================================================================


def _state_path(ticker: str) -> Path:
    path = _ROOT_DIR / TRAINING_STATE_DIR
    path.mkdir(parents=True, exist_ok=True)
    return path / f"{_safe_ticker(ticker)}.json"


def _model_path(ticker: str) -> Path:
    path = _ROOT_DIR / TRAINING_STATE_DIR
    path.mkdir(parents=True, exist_ok=True)
    return path / f"{_safe_ticker(ticker)}_model.joblib"


def _model_hash_path(ticker: str) -> Path:
    return _model_path(ticker).with_suffix(".joblib.sha256")


def _file_sha256(path: Path) -> str:
    import hashlib

    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def load_state(ticker: str) -> dict:
    """Lädt Trainingszustand (kompatibel mit neuem und altem Schema)."""
    from modules.trainer import StockTrainer  # lazy: trainer importiert dieses Modul

    return StockTrainer().load_state(ticker)


def save_state(ticker: str, state: dict) -> None:
    """Persistiert den Zustand als JSON (atomar)."""
    _atomic_write_json(_state_path(ticker), state)


def list_trained_stocks() -> list[str]:
    """Gibt alle Symbole zurück, für die ein Trainingszustand existiert."""
    from modules.trainer import StockTrainer  # lazy: trainer importiert dieses Modul

    return StockTrainer().list_trained()


# ---------------------------------------------------------------------------
# Feature-Engineering (predictor.py)
# ---------------------------------------------------------------------------


def build_labels(df: pd.DataFrame, horizon: int = 5, threshold: float = 0.01) -> pd.Series:
    """
    Binäre Labels: 1 = Kurs steigt ≥ threshold in `horizon` Tagen.

    Die letzten `horizon` Zeilen haben keinen bekannten Future-Return und werden
    explizit gedroppt. Ohne diesen Drop würde NaN → 0 (False) gecasted,
    was einen Look-Ahead-Bias-ähnlichen Fehler beim Training verursacht.
    """
    future_ret = df["Close"].pct_change(horizon).shift(-horizon)
    valid_mask = future_ret.notna()
    return (future_ret[valid_mask] >= threshold).astype(int)


# ---------------------------------------------------------------------------
# sklearn-Training (app.py Trainingsseite)
# ---------------------------------------------------------------------------


def train(ticker: str, df: pd.DataFrame, horizon: int = 5) -> dict:
    """
    Trainiert ein GradientBoosting-Modell für einen Ticker.
    Persistiert Modell (joblib + SHA256) + State (json).
    Returns aktualisierter State-Dict.
    """
    state = load_state(ticker)
    features = build_features(df)
    labels = build_labels(df, horizon=horizon)

    idx = features.index.intersection(labels.index)
    X = features.loc[idx].values
    y = labels.loc[idx].values

    if len(X) < 60:
        raise ValueError(f"Zu wenige Datenpunkte für Training: {len(X)} (mind. 60 nötig)")
    if len(np.unique(y)) < 2:
        raise ValueError(
            "Labels enthalten nur eine Klasse – Training nicht sinnvoll "
            "(z. B. durchgehend steigende/fallende Periode)."
        )

    # TimeSeriesSplit: kein zufälliges Sampling, strenge zeitliche Reihenfolge.
    # Jeder Fold: Scaler nur auf Train-Slice fitten (kein Data Leakage).
    tscv = TimeSeriesSplit(n_splits=5)
    cv_scores = []

    for fold_train_idx, fold_test_idx in tscv.split(X):
        # Embargo: die letzten `horizon` Trainingszeilen tragen Forward-Labels
        # aus dem Test-Fenster – ohne Purge leckt Zukunftsinformation
        if len(fold_train_idx) > horizon:
            fold_train_idx = fold_train_idx[:-horizon]
        X_tr, X_te = X[fold_train_idx], X[fold_test_idx]
        y_tr, y_te = y[fold_train_idx], y[fold_test_idx]
        if len(np.unique(y_tr)) < 2:
            continue

        sc = StandardScaler()
        X_tr_s = sc.fit_transform(X_tr)  # fit NUR auf Train
        X_te_s = sc.transform(X_te)  # transform (kein fit) auf Test

        # GBC unterstützt kein class_weight → sample_weights für Balance
        sw = compute_sample_weight("balanced", y_tr)
        clf = GradientBoostingClassifier(n_estimators=100, max_depth=3, random_state=42)
        clf.fit(X_tr_s, y_tr, sample_weight=sw)

        # Balanced Accuracy: plain Accuracy belohnt bei unausgeglichenen
        # Klassen schon den Mehrheits-Rater
        cv_scores.append(float(balanced_accuracy_score(y_te, clf.predict(X_te_s))))

    if not cv_scores:
        raise ValueError("Kein CV-Fold mit beiden Klassen – Training abgebrochen.")
    accuracy = float(np.mean(cv_scores))

    # Finaler Refit auf ALLEN Daten – das persistierte Modell soll auch die
    # jüngste Historie kennen; cv_scores bleiben die Out-of-Sample-Schätzung
    scaler = StandardScaler()
    X_all = scaler.fit_transform(X)
    sw_all = compute_sample_weight("balanced", y)
    model = GradientBoostingClassifier(n_estimators=100, max_depth=3, random_state=42)
    model.fit(X_all, y, sample_weight=sw_all)

    # Atomar schreiben (tmp + os.replace): verhindert, dass ein paralleler
    # load_model() eine nur halb geschriebene große .joblib-Datei liest.
    # Reihenfolge Modell-Rename vor Hash-Rename lässt zwischen beiden
    # Schritten ein kurzes Fenster offen, in dem load_model() die ALTE
    # Prüfsumme gegen das NEUE Modell prüft und (korrekt, fail-closed)
    # ablehnt – siehe die entsprechende Hinweis-Formulierung in load_model().
    model_path = _model_path(ticker)
    model_tmp_path = model_path.with_suffix(model_path.suffix + ".tmp")
    joblib.dump(
        {"model": model, "scaler": scaler, "feature_names": list(features.columns)},
        model_tmp_path,
        compress=3,
    )
    model_hash = _file_sha256(model_tmp_path)
    os.replace(model_tmp_path, model_path)

    hash_path = _model_hash_path(ticker)
    hash_tmp_path = hash_path.with_suffix(hash_path.suffix + ".tmp")
    hash_tmp_path.write_text(model_hash)
    os.replace(hash_tmp_path, hash_path)

    # State aktualisieren (neues + Legacy-Schema)
    state["symbol"] = ticker.upper()
    state["cycles"] = state.get("cycles", 0) + 1
    state["last_trained"] = datetime.now().isoformat()
    state["accuracy"] = round(accuracy, 4)
    state["current_accuracy"] = round(accuracy, 4)
    state["feature_importance"] = dict(
        zip(features.columns, [round(v, 4) for v in model.feature_importances_])
    )
    state["training_log"].append(
        {
            "cycle": state["cycles"],
            "timestamp": state["last_trained"],
            "accuracy": state["accuracy"],
            "samples": len(X),
            "horizon_days": horizon,
        }
    )
    state["accuracy_history"].append(
        {
            "cycle": state["cycles"],
            "timestamp": state["last_trained"],
            "method": "sklearn/GBM",
            "correct": None,
            "accuracy_snapshot": state["accuracy"],
        }
    )
    save_state(ticker, state)
    return state


def load_model(ticker: str) -> Optional[dict]:
    """
    Lädt gespeichertes sklearn-Modell + Scaler.

    joblib deserialisiert beliebigen Code – deshalb wird die Datei nur
    geladen, wenn die beim Training geschriebene SHA256-Prüfsumme passt.
    Gibt None zurück wenn kein (verifizierbares) Modell existiert.
    """
    p = _model_path(ticker)
    if not p.exists():
        return None

    hp = _model_hash_path(ticker)
    if not hp.exists():
        logger.warning(
            f"Modell {p.name} ohne Prüfsummen-Datei – wird nicht geladen. Bitte neu trainieren."
        )
        return None
    expected = hp.read_text().strip()
    actual = _file_sha256(p)
    if actual != expected:
        logger.error(
            f"Prüfsummen-Mismatch für {p.name} (erwartet {expected[:12]}…, "
            f"ist {actual[:12]}…) – wird nicht geladen. Mögliche Ursachen: "
            f"Datei manipuliert/beschädigt, ODER ein gleichzeitiger "
            f"train()-Lauf für denselben Ticker war mitten im Schreiben "
            f"(dann hilft ein erneuter Ladeversuch nach Trainingsende)."
        )
        return None

    return joblib.load(p)
