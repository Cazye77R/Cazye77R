"""
StockMind – ML-Merkmale aus OHLCV-Daten.

Einzige Quelle für die Feature-Berechnung: Training (trainer.train) und
Vorhersage (predictor.predict) müssen exakt dieselben Spalten sehen.
"""

from __future__ import annotations

import pandas as pd


def build_features(df: pd.DataFrame, sentiment_score: float = 0.0) -> pd.DataFrame:
    """
    Berechnet numerische ML-Features aus OHLCV-Daten.

    Args:
        df:              OHLCV-DataFrame.
        sentiment_score: Aktueller News-Sentiment-Score [-1, +1].
                         Beim Training historischer Daten auf 0.0 (neutral) belassen,
                         da historische Sentiment-Daten nicht verfügbar sind.
                         Bei Live-Vorhersagen den echten Wert aus analyze_news() übergeben.
    """
    feat = pd.DataFrame(index=df.index)
    close = df["Close"]
    high = df["High"]
    low = df["Low"]
    volume = df["Volume"]

    feat["ret_1d"] = close.pct_change(1)
    feat["ret_5d"] = close.pct_change(5)
    feat["ret_20d"] = close.pct_change(20)
    feat["sma_20"] = close.rolling(20).mean() / close - 1
    feat["sma_50"] = close.rolling(50).mean() / close - 1
    feat["sma_cross"] = feat["sma_20"] - feat["sma_50"]
    feat["volatility_20d"] = close.pct_change().rolling(20).std()
    feat["vol_ratio"] = volume / volume.rolling(20).mean()

    delta = close.diff()
    gain = delta.clip(lower=0).rolling(14).mean()
    loss = (-delta.clip(upper=0)).rolling(14).mean()
    feat["rsi"] = 100 - (100 / (1 + gain / loss.replace(0, float("nan"))))

    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    macd = ema12 - ema26
    signal = macd.ewm(span=9, adjust=False).mean()
    feat["macd_hist"] = macd - signal

    bb_mid = close.rolling(20).mean()
    bb_std = close.rolling(20).std()
    feat["bb_pos"] = (close - bb_mid) / (2 * bb_std)
    feat["hl_range"] = (high - low) / close

    feat["sentiment"] = float(sentiment_score)

    feat.dropna(inplace=True)
    return feat
