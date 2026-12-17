"""Tests für Datenbereinigung, Offline-Cache und Ticker-Notfallsuche."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd


from modules import data_fetcher as df_mod  # noqa: E402


def _raw():
    idx = pd.to_datetime(["2024-01-03", "2024-01-01", "2024-01-02", "2024-01-02", "2024-01-04"])
    return pd.DataFrame(
        {
            "Open": [10, 10, 0, 11, 12],
            "High": [9, 11, 12, 12, 13],  # Zeile 0: High < Close
            "Low": [9, 9, 10, 10, 11],
            "Close": [10, 10, 11, 11.5, -1],  # letzte Zeile: negativ
            "Volume": [100, np.nan, -5, 100, 100],
        },
        index=idx,
    )


def test_clean_ohlcv_sorts_dedupes_and_repairs():
    out = df_mod.clean_ohlcv(_raw())
    assert out.index.is_monotonic_increasing
    assert not out.index.duplicated().any()
    assert (out["Close"] > 0).all()
    assert (out["High"] >= out[["Open", "Close"]].max(axis=1)).all()
    assert (out["Low"] <= out[["Open", "Close"]].min(axis=1)).all()
    assert (out["Volume"] >= 0).all()
    assert out.attrs["cleaned"]["rows_dropped"] >= 2


def test_with_retry_recovers_from_transient_error(monkeypatch):
    monkeypatch.setattr(df_mod.time, "sleep", lambda s: None)
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            raise ConnectionError("boom")
        return "ok"

    assert df_mod._with_retry(flaky) == "ok"
    assert calls["n"] == 3


def test_fetch_falls_back_to_stale_cache(monkeypatch, tmp_path):
    good = pd.DataFrame(
        {"Open": [1.0, 2], "High": [1.0, 2], "Low": [1.0, 2], "Close": [1.0, 2], "Volume": [1, 1]},
        index=pd.to_datetime(["2024-01-01", "2024-01-02"]),
    )
    monkeypatch.setattr(df_mod, "_fetch_yf_history", lambda *a, **k: None)
    monkeypatch.setattr(df_mod, "_fetch_yf_download", lambda *a, **k: None)
    monkeypatch.setattr(
        df_mod, "_load_cache", lambda s, p, i, allow_stale=False: good if allow_stale else None
    )
    monkeypatch.setattr(df_mod, "_cache_path", lambda *a: tmp_path / "x.parquet")
    (tmp_path / "x.parquet").write_bytes(b"")
    out = df_mod.fetch_ohlcv("ZZZZ", "1y", "1d")
    assert out.attrs.get("stale") is True
    assert not out.empty
    assert any("Veraltete" in i for i in df_mod.get_data_quality_report(out)["issues"])


def test_search_probes_ticker_when_yahoo_search_is_down(monkeypatch):
    monkeypatch.setattr(df_mod, "_yahoo_search", lambda q: [{"error": "down"}])
    monkeypatch.setattr(df_mod, "_search_crypto_static", lambda q: [])
    seen = []

    def probe(sym, period, interval):
        seen.append(sym)
        return pd.DataFrame({"Close": [1, 2]}) if sym == "SAP.DE" else None

    monkeypatch.setattr(df_mod, "_fetch_yf_history", probe)
    res = df_mod.search_stocks("sap")
    assert res and res[0]["symbol"] == "SAP.DE"
    assert seen == ["SAP", "SAP.DE"]
    assert df_mod.search_stocks("not a ticker!!") == []


def test_period_days_and_yahoo_intraday_clamp():
    assert df_mod.period_days("10y") == 3650
    assert df_mod.period_days("6mo") == 180
    assert df_mod.period_days("730d") == 730
    assert df_mod._yf_period("10y", "1h") == "729d"
    assert df_mod._yf_period("60d", "1h") == "60d"
    assert df_mod._yf_period("10y", "1d") == "10y"


def test_binance_pair_mapping():
    assert df_mod._binance_pair("BTC-USD") == "BTCUSDT"
    assert df_mod._binance_pair("eth-eur") == "ETHEUR"
    assert df_mod._binance_pair("AAPL") is None
    assert df_mod._binance_pair("BRK-B") is None


def test_binance_paginates_until_end(monkeypatch):
    """3500 Stundenkerzen → 4 Anfragen à max. 1000, lückenlos aneinandergehängt."""
    hour = 3_600_000
    start = 1_700_000_000_000
    total = 3500
    calls = []

    class Resp:
        def __init__(self, data):
            self._d = data

        def raise_for_status(self):
            pass

        def json(self):
            return self._d

    def fake_get(url, params, timeout):
        calls.append(params)
        first = max(0, (params["startTime"] - start) // hour)
        idx = range(first, min(first + params["limit"], total))
        return Resp([[start + i * hour, "1", "2", "0.5", str(100 + i), "10"] for i in idx])

    monkeypatch.setattr(df_mod.requests, "get", fake_get)
    monkeypatch.setattr(df_mod.time, "time", lambda: (start + total * hour) / 1000)
    monkeypatch.setattr(df_mod, "period_days", lambda p: (total * hour) // 86_400_000 + 1)
    out = df_mod._fetch_binance_ohlcv("BTC-USD", "x", "1h")
    assert len(calls) == 4 and all(c["limit"] == 1000 for c in calls)
    assert len(out) == total
    assert out.index.is_monotonic_increasing and not out.index.duplicated().any()
    assert out["Close"].iloc[-1] == 100 + total - 1
