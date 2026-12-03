"""Portfolio-Labor: automatische Strategie-Auswahl für eine ganze Watchlist."""

from __future__ import annotations

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from modules.markets import asset_class, lab_cost_bps
from modules.portfolio_lab import PortfolioLabResult, run_portfolio_lab
from modules.strategy_selector import COMPARE_TEXT
from modules.watchlist import load_watchlist, parse_tickers, save_watchlist

from ui.charts import GREEN, RED
from ui.state import cached_ohlcv
from ui.style import section


@st.cache_data(ttl=3600, show_spinner=False)
def _run(tickers: tuple[str, ...], train_window: int, test_window: int) -> PortfolioLabResult:
    data = {}
    missing = []
    for t in tickers:
        df = cached_ohlcv(t, "10y")
        if df is None or df.empty:
            missing.append(t)
        else:
            data[t] = df
    if not data:
        raise ValueError("Für keinen Ticker konnten Kurse geladen werden.")
    res = run_portfolio_lab(data, train_window=train_window, test_window=test_window)
    for t in missing:
        res.errors[t] = "Keine Kursdaten"
    return res


def _equity_fig(res: PortfolioLabResult) -> go.Figure:
    fig = go.Figure()
    for r, name, color, dash in (
        (res.portfolio_returns, "Portfolio (Auto-Auswahl, out-of-sample)", GREEN, None),
        (res.basket_returns, "Buy & Hold des Korbs", RED, "dot"),
    ):
        fig.add_trace(
            go.Scatter(
                x=r.index, y=(1 + r).cumprod(), name=name, line={"color": color, "dash": dash}
            )
        )
    fig.update_layout(
        height=340,
        margin={"l": 10, "r": 10, "t": 30, "b": 10},
        template="plotly_dark",
        yaxis_title="Wert (Start = 1)",
        legend={"orientation": "h", "y": 1.12},
    )
    return fig


def render() -> None:
    section("🗂️ Portfolio-Labor – Aktien und Krypto gemeinsam")
    st.caption(
        "Für jeden Wert wählt die KI per Walk-Forward die beste Strategie. Das Portfolio "
        "verteilt das Kapital an jedem Tag gleich auf alle Werte, die gerade „investiert“ "
        "melden (höchstens die Grenze je Wert, Rest Cash). Verglichen wird mit Buy & Hold "
        "des gleichgewichteten Korbs – nur ungesehene Zeiträume zählen."
    )

    text = st.text_area(
        "Watchlist (Ticker durch Komma oder Zeilen getrennt)",
        value=", ".join(load_watchlist()),
        key="pf_watchlist",
        help="Wird gespeichert und auch vom Autopiloten verwendet.",
    )
    tickers = parse_tickers(text)
    if tickers:
        st.caption(
            " · ".join(
                f"{t} ({'Krypto' if asset_class(t) == 'crypto' else 'Aktie'}, "
                f"{lab_cost_bps(t):.0f} bp)"
                for t in tickers
            )
        )
    c1, c2 = st.columns(2)
    train_window = c1.select_slider("Auswahl-Fenster (Tage)", [252, 378, 504, 756], value=504)
    test_window = c2.select_slider("Test-Fenster (Tage)", [21, 42, 63, 126], value=63)

    b1, b2 = st.columns(2)
    if b1.button("💾 Watchlist speichern", key="btn_pf_save", disabled=not tickers):
        save_watchlist(tickers)
        st.toast("Watchlist gespeichert.", icon="✅")
    if b2.button(
        "🧪 Portfolio testen", type="primary", key="btn_pf_run", disabled=len(tickers) < 2
    ):
        save_watchlist(tickers)
        with st.spinner(f"Teste {len(tickers)} Werte (10 Jahre Historie)…"):
            try:
                st.session_state["pf_result"] = _run(tuple(tickers), train_window, test_window)
            except ValueError as exc:
                st.session_state["pf_result"] = None
                st.error(str(exc))

    res: PortfolioLabResult | None = st.session_state.get("pf_result")
    if not res:
        if len(tickers) < 2:
            st.info("Mindestens zwei Ticker eintragen.")
        return

    m = res.metrics
    k1, k2, k3, k4 = st.columns(4)
    k1.metric("Portfolio-Rendite", f"{m['portfolio']['total_return_pct']:+.1f}%")
    k2.metric("Korb Buy & Hold", f"{m['basket']['total_return_pct']:+.1f}%")
    k3.metric(
        "Max. Drawdown",
        f"{m['portfolio']['max_drawdown_pct']:.1f}%",
        delta=f"Korb {m['basket']['max_drawdown_pct']:.1f}%",
        delta_color="off",
    )
    k4.metric("Ø investiert", f"{m['avg_invested_pct']:.0f}%")
    {"besser": st.success, "schlechter": st.error, "unklar": st.info}[res.verdict](
        f"Portfolio: {COMPARE_TEXT[res.verdict]} (t = {m['excess_tstat']:+.2f}; Sharpe "
        f"{m['portfolio']['sharpe']:.2f} vs. {m['basket']['sharpe']:.2f}; "
        f"Zeitraum {m['start']} – {m['end']})"
    )
    st.plotly_chart(_equity_fig(res), width="stretch")

    rows = []
    for sym, r in res.per_symbol.items():
        cur = r.current or {}
        rows.append(
            {
                "Wert": sym,
                "Aktuelle Strategie": cur.get("strategy", "–"),
                "Signal": cur.get("position_now", "–"),
                "Zielgewicht": f"{res.target_weights.get(sym, 0):.0%}",
                "OOS-Rendite %": r.metrics["auto"]["total_return_pct"],
                "B&H %": r.metrics["buy_hold"]["total_return_pct"],
                "t vs. B&H": r.metrics["excess_tstat"],
            }
        )
    st.markdown("**Je Wert** (Zielgewicht = heutige Verteilung für den Autopiloten)")
    st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True)
    if res.errors:
        st.warning("Nicht berücksichtigt: " + "; ".join(f"{k}: {v}" for k, v in res.errors.items()))
    st.caption(
        f"Grenze je Wert {m['max_weight_pct']:.0f}% · Kosten je Markt (Krypto 0,1 %, Aktien "
        "Spread + 1 €) · Wechselkursschwankungen sind nicht enthalten · keine Anlageberatung."
    )
