"""Tests für Strategien, Simulation und die Walk-Forward-Auswahl."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest


from modules.strategies import STRATEGIES, simulate  # noqa: E402
from modules.strategy_selector import select_strategy  # noqa: E402


def _ohlc(close: np.ndarray) -> pd.DataFrame:
    idx = pd.bdate_range("2018-01-01", periods=len(close))
    c = pd.Series(close, index=idx)
    return pd.DataFrame(
        {"Open": c, "High": c * 1.005, "Low": c * 0.995, "Close": c, "Volume": 1e6}, index=idx
    )


def _random_walk(n=1200, drift=0.0, vol=0.01, seed=0) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    return _ohlc(100 * np.exp(np.cumsum(rng.normal(drift, vol, n))))


@pytest.mark.parametrize("key", list(STRATEGIES))
def test_every_strategy_returns_binary_aligned_positions(key):
    df = _random_walk(600)
    strat = STRATEGIES[key]
    for params in strat.param_sets()[:3]:
        pos = strat.positions(df, params)
        assert pos.index.equals(df.index)
        assert set(pos.unique()) <= {0.0, 1.0}
        assert not pos.isna().any()


@pytest.mark.parametrize("key", [k for k in STRATEGIES if k != "buy_hold"])
def test_strategies_are_causal(key):
    """Position bei t darf sich nicht ändern, wenn Daten NACH t verändert werden."""
    df = _random_walk(700, seed=3)
    strat = STRATEGIES[key]
    params = strat.param_sets()[0]
    full = strat.positions(df, params)
    cut = 500
    tampered = df.copy()
    tampered.iloc[cut:, tampered.columns.get_loc("Close")] *= 1.5
    tampered["High"] = tampered["Close"] * 1.005
    tampered["Low"] = tampered["Close"] * 0.995
    alt = strat.positions(tampered, params)
    pd.testing.assert_series_equal(full.iloc[:cut], alt.iloc[:cut])


def test_simulate_executes_next_bar_and_charges_costs():
    close = pd.Series([100.0, 110.0, 121.0, 121.0], index=pd.bdate_range("2020-01-01", periods=4))
    pos = pd.Series([1.0, 1.0, 0.0, 0.0], index=close.index)
    r = simulate(close, pos, cost_bps=0)
    # Position von Bar 0 wirkt erst auf die Rendite von Bar 1
    assert r.iloc[0] == 0
    assert r.iloc[1] == pytest.approx(0.10)
    assert r.iloc[2] == pytest.approx(0.10)
    assert r.iloc[3] == 0
    costly = simulate(close, pos, cost_bps=100)
    assert costly.iloc[1] == pytest.approx(0.10 - 0.01)  # Einstieg
    assert costly.iloc[3] == pytest.approx(-0.01)  # Ausstieg


def test_select_strategy_requires_enough_data():
    with pytest.raises(ValueError, match="Zu wenig Daten"):
        select_strategy(_random_walk(300))


def test_select_strategy_finds_trend_in_trending_market():
    # Zwei lange Trendphasen (hoch, runter): Trendfolger sollen beim Crash helfen
    rng = np.random.default_rng(5)
    up = rng.normal(0.002, 0.008, 700)
    down = rng.normal(-0.003, 0.008, 400)
    up2 = rng.normal(0.002, 0.008, 500)
    df = _ohlc(100 * np.exp(np.cumsum(np.concatenate([up, down, up2]))))
    res = select_strategy(df, train_window=252, test_window=63)
    assert res.metrics["n_folds"] >= 10
    assert len(res.oos_returns) == len(res.bh_returns)
    assert res.current["position_now"] in {"INVESTIERT", "CASH"}
    assert res.verdict in {"besser", "schlechter", "unklar", "zu_wenig_daten"}
    # Drawdown der Auswahl soll im Crash nicht schlimmer sein als bei Buy & Hold
    assert (
        res.metrics["auto"]["max_drawdown_pct"] >= res.metrics["buy_hold"]["max_drawdown_pct"] - 5
    )


def test_select_strategy_does_not_see_the_future():
    """Ändern der Daten NACH dem letzten Fold darf frühere Fold-Entscheidungen nicht verändern."""
    df = _random_walk(1000, seed=11)
    a = select_strategy(df, train_window=252, test_window=63)
    tampered = df.copy()
    tampered.iloc[-60:, tampered.columns.get_loc("Close")] *= 2
    tampered["High"], tampered["Low"] = tampered["Close"] * 1.005, tampered["Close"] * 0.995
    b = select_strategy(tampered, train_window=252, test_window=63)
    common = min(len(a.folds), len(b.folds)) - 2
    assert [f.choice for f in a.folds[:common]] == [f.choice for f in b.folds[:common]]


def test_random_walk_rarely_shows_significant_edge():
    """Auf reinem Rauschen darf die Auswahl nicht systematisch 'besser' melden."""
    better = 0
    for seed in range(6):
        res = select_strategy(_random_walk(1100, seed=100 + seed), train_window=252, test_window=63)
        better += res.verdict == "besser"
    assert better <= 1


def test_lab_ui_renders_end_to_end(monkeypatch):
    from streamlit.testing.v1 import AppTest

    df = _random_walk(1500, seed=2)

    def app():
        from unittest import mock

        import streamlit as st
        import ui.tab_lab as lab

        with mock.patch.object(lab, "cached_ohlcv", return_value=st.session_state["df_test"]):
            lab.render("TEST")

    at = AppTest.from_function(app, default_timeout=120)
    at.session_state["df_test"] = df
    at.run()
    at.button(key="btn_lab").click().run()
    assert not at.exception
    assert any("Aktuelle Auswahl" in m.value for m in at.markdown)


def test_strategy_trade_buys_then_is_idempotent_then_sells(tmp_path, monkeypatch):
    from modules import data_fetcher
    from modules.backtester import PaperTrader

    up = _ohlc(100 * np.exp(np.cumsum(np.full(400, 0.003))))
    down = _ohlc(200 * np.exp(np.cumsum(np.full(400, -0.004))))
    frames = {"df": up}
    monkeypatch.setattr(data_fetcher, "fetch_ohlcv", lambda *a, **k: frames["df"])

    pt = PaperTrader(name="strat_test", base_dir=str(tmp_path))
    pt.reset(10_000)
    e1 = pt.strategy_trade("TEST", "trend_filter", {"window": 50})
    assert e1["decision"] == "BUY"
    e2 = pt.strategy_trade("TEST", "trend_filter", {"window": 50})
    assert e2["decision"] == "HOLD_ALREADY_IN"
    frames["df"] = down
    e3 = pt.strategy_trade("TEST", "trend_filter", {"window": 50})
    assert e3["decision"] in {"SELL", "STOP_LOSS"}
    assert "TEST" not in pt.load().positions
    assert pt.strategy_trade("TEST", "gibtsnicht", {})["decision"] == "SKIP"


def test_signals_to_positions_holds_state():
    from modules.strategies import signals_to_positions

    s = pd.Series(["HALTEN", "KAUFEN", "HALTEN", "VERKAUFEN", "HALTEN", "KAUFEN"])
    assert signals_to_positions(s).tolist() == [0, 1, 1, 0, 0, 1]


def test_compare_with_buy_hold_matches_lab_costs():
    from modules.strategy_selector import compare_with_buy_hold

    df = _random_walk(400, seed=4)
    always = pd.Series(1.0, index=df.index)
    res = compare_with_buy_hold(df["Close"], always)
    # Dauerhaft investiert == Buy & Hold (gleiche Kosten) -> kein Unterschied
    assert res["strategy"] == res["buy_hold"]
    assert res["verdict"] == "unklar"
    assert res["time_in_market_pct"] == 100.0
    flat = compare_with_buy_hold(df["Close"], pd.Series(0.0, index=df.index))
    assert flat["strategy"]["total_return_pct"] == 0.0


def _ar1(n=1100, phi=0.3, seed=0):
    rng = np.random.default_rng(seed)
    e = rng.normal(0, 0.01, n)
    r = np.zeros(n)
    for i in range(1, n):
        r[i] = phi * r[i - 1] + e[i]
    return _ohlc(100 * np.exp(np.cumsum(r)))


@pytest.mark.parametrize("key", ["ml_gbm", "lstm"])
def test_model_candidates_are_causal(key):
    if key == "lstm":
        pytest.importorskip("torch")
    from modules.model_candidates import walk_forward_positions

    df = _ar1(800)
    a = walk_forward_positions(df, key, 252, 63)
    tampered = df.copy()
    tampered.iloc[700:, :4] *= 1.7
    b = walk_forward_positions(tampered, key, 252, 63)
    # Bis zum Ende des Fensters VOR der Manipulation identisch
    assert (a.iloc[:693] == b.iloc[:693]).all()
    assert set(a.unique()) <= {0.0, 1.0}
    assert (a.iloc[:252] == 0).all()  # vor dem ersten Test-Fenster keine Position


def test_lstm_finds_real_structure_in_ar1_series():
    pytest.importorskip("torch")
    df = _ar1(1100, phi=0.3)
    res = select_strategy(df, train_window=252, test_window=63, model_candidates=("lstm",))
    assert res.family_oos["lstm"]["t_vs_bh"] > 1.0


def test_model_candidates_do_not_enter_auto_selection():
    df = _random_walk(900, seed=8)
    res = select_strategy(df, train_window=252, test_window=63, model_candidates=("ml_gbm",))
    assert "ml_gbm" in res.family_oos
    assert all("ML" not in f.choice for f in res.folds)


def _daily(n, seed, drift=0.0005, vol=0.02):
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2019-01-01", periods=n, freq="D")
    c = pd.Series(100 * np.exp(np.cumsum(rng.normal(drift, vol, n))), index=idx)
    return pd.DataFrame({"Open": c, "High": c * 1.01, "Low": c * 0.99, "Close": c, "Volume": 1e6})


def test_equal_weights_caps_and_keeps_cash():
    from modules.portfolio_lab import equal_weights

    active = pd.DataFrame({"A": [1, 1, 0, 1], "B": [1, 0, 0, 1], "C": [0, 0, 0, 1]}, dtype=float)
    w = equal_weights(active, max_weight=0.35)
    assert w.iloc[0].tolist() == [0.35, 0.35, 0.0]  # 2 aktiv: je 50 % -> gedeckelt
    assert w.iloc[1].tolist() == [0.35, 0.0, 0.0]
    assert w.iloc[2].sum() == 0.0  # niemand aktiv -> Cash
    assert w.iloc[3].tolist() == pytest.approx([1 / 3] * 3)


def test_portfolio_lab_mixed_stock_and_crypto():
    from modules.portfolio_lab import run_portfolio_lab

    crypto = _daily(1100, 1)
    stock = _daily(1100, 2, vol=0.01)
    stock = stock[stock.index.dayofweek < 5]  # Aktien: nur Werktage
    res = run_portfolio_lab({"BTC-USD": crypto, "AAPL": stock}, train_window=252, test_window=63)
    m = res.metrics
    assert 360 <= m["periods_per_year"] <= 370  # gemeinsamer Kalender inkl. Wochenenden
    assert len(res.portfolio_returns) == len(res.basket_returns) >= 120
    assert (res.weights.sum(axis=1) <= 0.7 + 1e-9).all()  # 2 Werte x 35 %
    assert set(res.target_weights) == {"BTC-USD", "AAPL"}
    assert res.verdict in {"besser", "schlechter", "unklar"}


def test_portfolio_lab_reports_symbols_without_enough_data():
    from modules.portfolio_lab import run_portfolio_lab

    res = run_portfolio_lab(
        {"BTC-USD": _daily(1000, 3), "NEW-USD": _daily(200, 4)}, train_window=252, test_window=63
    )
    assert "NEW-USD" in res.errors and "BTC-USD" in res.per_symbol


def test_watchlist_parse_save_load(tmp_path):
    from modules.watchlist import DEFAULT_WATCHLIST, load_watchlist, parse_tickers, save_watchlist

    assert parse_tickers("aapl, btc-usd\nSAP.DE;aapl  ,, ok!") == [
        "AAPL",
        "BTC-USD",
        "SAP.DE",
    ]
    p = tmp_path / "w.txt"
    assert load_watchlist(p) == DEFAULT_WATCHLIST
    save_watchlist(["ETH-USD", "MSFT"], p)
    assert load_watchlist(p) == ["ETH-USD", "MSFT"]


def test_portfolio_tab_renders_end_to_end(tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest

    frames = {"BTC-USD": _daily(1100, 1), "AAPL": _daily(1100, 2, vol=0.01)}

    def app():
        from unittest import mock

        import streamlit as st
        import ui.tab_portfolio as tp

        frames = st.session_state["frames"]
        with (
            mock.patch.object(tp, "cached_ohlcv", side_effect=lambda t, p, i="1d": frames[t]),
            mock.patch.object(tp, "save_watchlist"),
            mock.patch.object(tp, "load_watchlist", return_value=list(frames)),
        ):
            tp.render()

    at = AppTest.from_function(app, default_timeout=120)
    at.session_state["frames"] = frames
    at.run()
    at.button(key="btn_pf_run").click().run()
    assert not at.exception
    assert any("Je Wert" in m.value for m in at.markdown)
    assert len(at.dataframe) >= 1


@pytest.mark.parametrize("llm_on", [False, True])
def test_analysis_tab_respects_llm_prediction_flag(llm_on, monkeypatch):
    from streamlit.testing.v1 import AppTest

    df = _random_walk(300)

    def app():
        import streamlit as st
        import ui.tab_analyse as ta
        from ui.state import init_session

        init_session()
        st.session_state.df = st.session_state["df_in"]
        st.session_state.ticker = "TEST"
        ta.ENABLE_LLM_PREDICTIONS = st.session_state["llm_on"]
        ta.render()

    at = AppTest.from_function(app, default_timeout=120)
    at.session_state["df_in"] = df
    at.session_state["llm_on"] = llm_on
    at.run()
    assert not at.exception
    labels = [t.label for t in at.tabs]
    assert ("🤖 LLM-Zyklus" in labels) is llm_on
    assert "🧪 Strategie-Labor" in labels


def _hourly(n, seed, crypto=True):
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2024-01-01", periods=n, freq="h")
    c = pd.Series(100 * np.exp(np.cumsum(rng.normal(0, 0.004, n))), index=idx)
    df = pd.DataFrame({"Open": c, "High": c * 1.002, "Low": c * 0.998, "Close": c, "Volume": 1e4})
    if not crypto:  # Aktie: nur 9–16 Uhr an Werktagen (7 Kerzen je Tag)
        df = df[(df.index.dayofweek < 5) & (df.index.hour >= 9) & (df.index.hour < 16)]
    return df


def test_hourly_annualization():
    from modules.markets import periods_per_year

    assert periods_per_year("BTC-USD", "1h") == 24 * 365
    stock = _hourly(24 * 60, 1, crypto=False)
    assert periods_per_year("AAPL", "1h", stock.index) == 252 * 7
    with pytest.raises(ValueError):
        periods_per_year("AAPL", "5m")


def test_portfolio_lab_hourly_mixed():
    from modules.portfolio_lab import run_portfolio_lab

    crypto = _hourly(24 * 400, 5)
    stock = _hourly(24 * 400, 6, crypto=False)  # ~2000 Stundenkerzen
    res = run_portfolio_lab(
        {"BTC-USD": crypto, "AAPL": stock}, train_window=1000, test_window=250, interval="1h"
    )
    assert res.metrics["interval"] == "1h"
    assert res.metrics["periods_per_year"] > 8000  # gemeinsamer Stundenkalender inkl. Krypto
    assert res.per_symbol["AAPL"].metrics["periods_per_year"] == 252 * 7
