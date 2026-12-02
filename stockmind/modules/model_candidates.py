"""
StockMind – Lernende Modelle als Kandidaten im Strategie-Labor.

Anders als die Regel-Strategien müssen Modelle pro Walk-Forward-Fenster neu
trainiert werden: Training nur auf dem Auswahl-Fenster, Vorhersage nur auf dem
folgenden, ungesehenen Test-Fenster. So stehen ML und LSTM unter exakt
demselben Maßstab wie jede Regel-Strategie (gleiche Kosten, gleiche
Ausführung am nächsten Close, gleicher Vergleich mit Buy & Hold).

Jeder Kandidat liefert für die Test-Zeilen eine Position (1 = investiert,
0 = Cash), berechnet ausschließlich aus Daten bis zur jeweiligen Zeile.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from typing import Callable

import numpy as np
import pandas as pd

from modules.features import build_features


@dataclass(frozen=True)
class ModelCandidate:
    key: str
    label: str
    # (df bis Test-Ende, Start Train, Ende Train = Start Test, Ende Test) -> Positionen der Test-Zeilen
    fit_predict: Callable[[pd.DataFrame, int, int, int], np.ndarray]
    available: Callable[[], bool] = lambda: True


# ---------------------------------------------------------------------------
# ML: Gradient Boosting auf denselben Merkmalen wie das App-Modell
# ---------------------------------------------------------------------------


def _ml_fit_predict(df: pd.DataFrame, tr_start: int, tr_end: int, te_end: int) -> np.ndarray:
    from sklearn.ensemble import GradientBoostingClassifier

    feats = build_features(df.iloc[:te_end]).reindex(df.index[:te_end])
    close = df["Close"].iloc[:te_end]
    # Label: steigt der Kurs am nächsten Tag? Die letzte Train-Zeile wird
    # ausgelassen, weil ihr Label bereits den ersten Test-Tag kennen würde.
    label = (close.shift(-1) > close).astype(int)
    train = feats.iloc[tr_start : tr_end - 1].assign(y=label.iloc[tr_start : tr_end - 1]).dropna()
    out = np.zeros(te_end - tr_end)
    if len(train) < 50 or train["y"].nunique() < 2:
        return out
    clf = GradientBoostingClassifier(n_estimators=100, max_depth=3, random_state=42)
    clf.fit(train.drop(columns="y").to_numpy(), train["y"].to_numpy())
    test = feats.iloc[tr_end:te_end]
    ok = test.notna().all(axis=1).to_numpy()
    if ok.any():
        proba = clf.predict_proba(test[ok].to_numpy())[:, 1]
        out[ok] = (proba > 0.5).astype(float)
    return out


# ---------------------------------------------------------------------------
# LSTM aus stock_model/ (optional, benötigt torch)
# ---------------------------------------------------------------------------

LSTM_WINDOW = 20


def _torch_available() -> bool:
    try:
        import torch  # noqa: F401
    except ImportError:
        return False
    return True


def _import_stock_model():
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    if root not in sys.path:
        sys.path.insert(0, root)
    from stock_model.data import PriceWindowDataset, compute_norm_stats
    from stock_model.model import ReturnLSTM
    from stock_model.train import fit_model

    return PriceWindowDataset, compute_norm_stats, ReturnLSTM, fit_model


def _lstm_fit_predict(df: pd.DataFrame, tr_start: int, tr_end: int, te_end: int) -> np.ndarray:
    import torch
    from torch.utils.data import DataLoader

    PriceWindowDataset, compute_norm_stats, ReturnLSTM, fit_model = _import_stock_model()

    rets = df["Close"].iloc[:te_end].pct_change().fillna(0.0).to_numpy(dtype=np.float32)
    train_raw = rets[tr_start:tr_end]
    mean, std = compute_norm_stats(train_raw)
    norm = (rets - mean) / std
    out = np.zeros(te_end - tr_end)

    cut = int(len(train_raw) * 0.8)
    if cut <= LSTM_WINDOW + 10 or len(train_raw) - cut <= LSTM_WINDOW + 5:
        return out
    tr_norm = norm[tr_start : tr_start + cut]
    va_norm = norm[
        tr_start + cut - LSTM_WINDOW : tr_end
    ]  # Fenster-Kontext für die ersten Val-Ziele

    torch.manual_seed(0)
    model = ReturnLSTM(hidden_size=16, num_layers=1, dropout=0.0)
    fit_model(
        model,
        DataLoader(PriceWindowDataset(tr_norm, LSTM_WINDOW), batch_size=64, shuffle=True),
        DataLoader(PriceWindowDataset(va_norm, LSTM_WINDOW), batch_size=256),
        epochs=15,
        lr=3e-3,
        device="cpu",
        patience=3,
    )
    # Position an Zeile t: Vorhersage der Rendite t+1 aus den Renditen bis t
    windows = np.stack([norm[t - LSTM_WINDOW + 1 : t + 1] for t in range(tr_end, te_end)])
    model.eval()
    with torch.no_grad():
        pred = model(torch.from_numpy(windows).unsqueeze(-1)).numpy().reshape(-1)
    out[:] = (pred * std + mean > 0).astype(float)
    return out


MODEL_CANDIDATES: dict[str, ModelCandidate] = {
    c.key: c
    for c in [
        ModelCandidate("ml_gbm", "ML: Gradient Boosting (Merkmale)", _ml_fit_predict),
        ModelCandidate("lstm", "LSTM (Renditen)", _lstm_fit_predict, _torch_available),
    ]
}


def walk_forward_positions(
    df: pd.DataFrame, key: str, train_window: int, test_window: int
) -> pd.Series:
    """Positionen eines Modell-Kandidaten über alle Test-Fenster (außerhalb: 0)."""
    cand = MODEL_CANDIDATES[key]
    n = len(df)
    pos = np.zeros(n)
    start = train_window
    while start + test_window <= n:
        pos[start : start + test_window] = cand.fit_predict(
            df, start - train_window, start, start + test_window
        )
        start += test_window
    return pd.Series(pos, index=df.index)
