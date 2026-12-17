"""Tests für den Portfolio-Autopiloten (ohne Netzwerk)."""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from modules import autopilot
from modules.paper_trader import PaperTrader


def _trend(direction: float, n: int = 300, start: float = 100.0) -> pd.DataFrame:
    idx = pd.bdate_range("2023-01-02", periods=n)
    c = pd.Series(start * np.exp(np.cumsum(np.full(n, direction))), index=idx)
    return pd.DataFrame({"Open": c, "High": c * 1.01, "Low": c * 0.99, "Close": c, "Volume": 1e6})


UP, DOWN = _trend(0.003), _trend(-0.003)


@pytest.fixture
def env(tmp_path, monkeypatch):
    frames = {"AAA": UP, "BBB": UP}
    verdicts = {"AAA": "besser", "BBB": "unklar"}
    calls = {"select": 0}

    def fetch(sym, period="2y", interval="1d"):
        if sym == "BAD":
            raise RuntimeError("kaputt")
        return frames[sym]

    def select(df, symbol=None, **k):
        calls["select"] += 1
        return SimpleNamespace(
            current={"key": "trend_filter", "params": {"window": 50}, "strategy": "Trend"},
            verdict=verdicts[symbol],
            metrics={"excess_tstat": 2.5},
        )

    monkeypatch.setattr(autopilot, "fetch_ohlcv", fetch)
    monkeypatch.setattr(autopilot, "select_strategy", select)
    pt = PaperTrader(name="ap", base_dir=str(tmp_path))
    pt.reset(10_000)
    run = lambda tickers, **k: autopilot.run_once(  # noqa: E731
        tickers, pt, state_file=tmp_path / "s.json", log=lambda m: None, **k
    )
    return SimpleNamespace(frames=frames, verdicts=verdicts, calls=calls, pt=pt, run=run)


def _decisions(out):
    return {r["ticker"]: r["decision"] for r in out}


def test_buys_equal_weights_capped_and_is_idempotent(env):
    out = env.run(["AAA", "BBB"])
    assert _decisions(out) == {"AAA": "BUY", "BBB": "BUY"}
    summary = env.pt.get_portfolio_summary({"AAA": UP["Close"].iloc[-1], "BBB": UP["Close"].iloc[-1]})
    for p in summary["positions"]:
        assert 0.30 <= p["value"] / summary["total_value"] <= 0.345  # 2 aktiv -> je max. 34 %
    assert all(p["symbol"] in ("AAA", "BBB") for p in summary["positions"])
    # zweiter Lauf: nichts mehr zu tun
    assert set(_decisions(env.run(["AAA", "BBB"])).values()) == {"HOLD"}


def test_sells_when_signal_turns_and_when_removed_from_watchlist(env):
    env.run(["AAA", "BBB"])
    env.frames["AAA"] = DOWN
    assert _decisions(env.run(["AAA", "BBB"]))["AAA"] in {"SELL", "STOP_LOSS"}
    assert "AAA" not in env.pt.load().positions
    out = env.run(["AAA"])  # BBB aus der Watchlist entfernt
    assert _decisions(out)["BBB"] == "SELL"
    assert env.pt.load().positions == {}


@pytest.mark.parametrize("verdict", ["schlechter", "zu_wenig_daten"])
def test_bad_verdict_is_not_traded_unless_forced(env, verdict):
    env.verdicts["AAA"] = verdict
    out = env.run(["AAA"])
    assert _decisions(out)["AAA"] == "HOLD" and "nicht gehandelt" in out[0]["reason"]
    assert _decisions(env.run(["AAA"], force_trade=True))["AAA"] == "BUY"


def test_one_failing_ticker_does_not_stop_the_others(env):
    out = env.run(["BAD", "AAA"])
    assert _decisions(out) == {"BAD": "ERROR", "AAA": "BUY"}


def test_selection_is_cached_and_refreshed(env, tmp_path):
    t0 = datetime(2026, 1, 1)
    env.run(["AAA"], now=t0)
    env.run(["AAA"], now=t0 + timedelta(days=3))
    assert env.calls["select"] == 1
    env.run(["AAA"], now=t0 + timedelta(days=8))
    assert env.calls["select"] == 2


def test_no_rebuy_after_stop_until_signal_resets(env):
    env.run(["AAA"])
    st = env.pt.load()
    st.positions["AAA"]["stop_loss"] = UP["Close"].iloc[-1] * 2  # Stop sofort auslösen
    env.pt.save(st)
    assert _decisions(env.run(["AAA"]))["AAA"] == "STOP_LOSS"
    assert _decisions(env.run(["AAA"]))["AAA"] == "HOLD"  # Signal weiter "investiert": kein Wiedereinstieg
    env.frames["AAA"] = DOWN
    env.run(["AAA"])  # Signal auf Cash hebt die Sperre auf
    env.frames["AAA"] = UP
    assert _decisions(env.run(["AAA"]))["AAA"] == "BUY"


def test_run_forever_respects_max_runs_and_stop_file(tmp_path, monkeypatch):
    monkeypatch.setattr(autopilot, "stop_path", lambda: tmp_path / "STOP")
    runs = []
    monkeypatch.setattr(autopilot, "run_once", lambda tickers, **k: runs.append(tickers))
    sleeps = []
    assert autopilot.run_forever(["AAA"], interval_min=1, sleep=sleeps.append, max_runs=3) == 3
    assert len(runs) == 3 and sleeps
    (tmp_path / "STOP").write_text("")
    assert autopilot.run_forever(["AAA"], sleep=sleeps.append) == 0


def test_cli_uses_watchlist_when_no_tickers(monkeypatch, tmp_path):
    import autopilot as cli

    monkeypatch.setattr(cli, "stop_path", lambda: tmp_path / "STOP")
    monkeypatch.setattr(cli, "load_watchlist", lambda: ["ETH-USD", "SAP.DE"])
    monkeypatch.setattr(cli, "PaperTrader", lambda **k: object())
    seen = []
    monkeypatch.setattr(cli, "run_once", lambda tickers, **k: seen.append((tickers, k["max_weight"])))
    cli.main(["--once"])
    cli.main(["btc-usd", "--once", "--max-weight", "20"])
    assert seen == [(["ETH-USD", "SAP.DE"], 0.34), (["BTC-USD"], 0.20)]


def test_explain_stores_summary(env, tmp_path, monkeypatch):
    import modules.narrator as nar

    monkeypatch.setattr(nar, "_ask", lambda *a, **k: None)
    env.run(["AAA"], explain=True)
    last = autopilot.load_state(tmp_path / "s.json")["_last_summary"]
    assert last["source"] == "regel" and "AAA" in last["text"]


def test_timeframe_switch_reselects_and_fetches_hourly(env, monkeypatch):
    seen = []
    orig = autopilot.fetch_ohlcv
    monkeypatch.setattr(
        autopilot, "fetch_ohlcv", lambda s, period="2y", interval="1d": seen.append(interval) or orig(s)
    )
    env.run(["AAA"])
    env.run(["AAA"], interval="1h")
    assert env.calls["select"] == 2  # Wechsel der Zeitebene erzwingt neue Auswahl
    assert seen[-1] == "1h"
    with pytest.raises(ValueError):
        env.run(["AAA"], interval="5m")


def test_cli_timeframe_sets_default_interval(monkeypatch, tmp_path):
    import autopilot as cli

    monkeypatch.setattr(cli, "stop_path", lambda: tmp_path / "STOP")
    monkeypatch.setattr(cli, "load_watchlist", lambda: ["BTC-USD"])
    monkeypatch.setattr(cli, "PaperTrader", lambda **k: object())
    seen = []
    monkeypatch.setattr(
        cli, "run_forever", lambda t, interval_min, **k: seen.append((interval_min, k["interval"]))
    )
    cli.main(["--timeframe", "1h"])
    cli.main([])
    assert seen == [(60.0, "1h"), (360.0, "1d")]
