"""Tests für Markt-Regeln: Anlageklasse, Jahrestage, Kosten, Währung."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from modules import markets


@pytest.mark.parametrize(
    "sym,cls,ppy,ccy",
    [
        ("BTC-USD", "crypto", 365, "USD"),
        ("eth-eur", "crypto", 365, "EUR"),
        ("SOL-USDT", "crypto", 365, "USD"),
        ("AAPL", "stock", 252, "USD"),
        ("SAP.DE", "stock", 252, "EUR"),
        ("BMW.F", "stock", 252, "EUR"),
        ("VOD.L", "stock", 252, "GBp"),
        ("NESN.SW", "stock", 252, "CHF"),
        ("^GDAXI", "stock", 252, "EUR"),
        ("^GSPC", "stock", 252, "USD"),
        ("BRK-B", "stock", 252, "USD"),  # Bindestrich, aber keine Krypto-Quote
        ("EURUSD=X", "stock", 252, "USD"),
    ],
)
def test_classification(sym, cls, ppy, ccy):
    assert markets.asset_class(sym) == cls
    assert markets.periods_per_year(sym) == ppy
    assert markets.currency(sym) == ccy


def test_trade_costs_per_market():
    assert markets.trade_costs("BTC-USD") == (0.0, 0.0, 0.1)
    fixed, spread, fee = markets.trade_costs("AAPL")
    assert (fixed, spread, fee) == (1.0, 0.05, 0.0)
    assert markets.lab_cost_bps("BTC-USD") == 10.0
    assert markets.lab_cost_bps("AAPL") == 10.0  # 5 bp Spread + 1 € auf 2.000 €
    assert markets.lab_cost_bps("AAPL", position_eur=500) == 25.0


@pytest.mark.real_fx
def test_fx_conversion_uses_rate_and_falls_back(monkeypatch):
    markets._fx_cache.clear()
    from modules import data_fetcher

    monkeypatch.setattr(
        data_fetcher, "fetch_ohlcv", lambda *a, **k: pd.DataFrame({"Close": [1.10, 1.25]})
    )
    assert markets.to_eur("AAPL", 125.0) == pytest.approx(100.0)  # 1 EUR = 1,25 USD
    assert markets.to_eur("SAP.DE", 100.0) == 100.0
    markets._fx_cache.clear()
    monkeypatch.setattr(data_fetcher, "fetch_ohlcv", lambda *a, **k: pd.DataFrame())
    assert markets.fx_to_eur("USD") == pytest.approx(1 / markets._FX_FALLBACK["USD"])
    markets._fx_cache.clear()


def test_paper_trader_books_usd_in_eur_and_charges_crypto_fee(tmp_path, monkeypatch):
    from modules.paper_trader import PaperTrader

    monkeypatch.setattr(markets, "_eur_rate", lambda ccy: 2.0)  # 1 EUR = 2 USD
    monkeypatch.setattr(
        "modules.risk_manager.RiskManager.validate_trade", lambda self, **k: (True, "")
    )
    pt = PaperTrader(name="fx", base_dir=str(tmp_path))
    pt.reset(10_000)
    r = pt.place_order("BTC-USD", "BUY", 0.1, 40_000.0)  # 4.000 USD = 2.000 EUR
    assert r["ok"]
    assert r["price"] == pytest.approx(20_000.0)
    assert r["currency"] == "USD"
    assert r["order_cost"] == pytest.approx(2.0)  # 0,1 % von 2.000 €
    assert pt.load().cash == pytest.approx(10_000 - 2_000 - 2.0)
    summary = pt.get_portfolio_summary({"BTC-USD": 44_000.0})  # +10 %
    assert summary["position_value"] == pytest.approx(2_200.0)


def test_paper_trader_stock_fee_is_fixed(tmp_path, monkeypatch):
    from modules.paper_trader import PaperTrader

    monkeypatch.setattr(
        "modules.risk_manager.RiskManager.validate_trade", lambda self, **k: (True, "")
    )
    pt = PaperTrader(name="st", base_dir=str(tmp_path))
    pt.reset(10_000)
    r = pt.place_order("SAP.DE", "BUY", 10, 100.0)
    assert r["order_cost"] == pytest.approx(1.0)
    assert r["exec_price"] == pytest.approx(100.05)


def test_selector_uses_365_days_for_crypto():
    from modules.strategy_selector import select_strategy

    rng = np.random.default_rng(1)
    idx = pd.date_range("2020-01-01", periods=900, freq="D")
    c = pd.Series(100 * np.exp(np.cumsum(rng.normal(0.001, 0.02, 900))), index=idx)
    df = pd.DataFrame({"Open": c, "High": c, "Low": c, "Close": c, "Volume": 1.0})
    res = select_strategy(df, train_window=252, test_window=63, symbol="BTC-USD")
    assert res.metrics["periods_per_year"] == 365
    assert res.metrics["cost_bps"] == 10.0
    stock = select_strategy(df, train_window=252, test_window=63, symbol="AAPL")
    ratio = res.metrics["buy_hold"]["sharpe"] / stock.metrics["buy_hold"]["sharpe"]
    assert ratio == pytest.approx((365 / 252) ** 0.5, rel=1e-3)
