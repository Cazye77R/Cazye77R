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
from ui.state import TIMEFRAMES, cached_ohlcv, timeframe_controls
from ui.style import section


@st.cache_data(ttl=3600, show_spinner=False)
def _run(
    tickers: tuple[str, ...], train_window: int, test_window: int, interval: str = "1d"
) -> PortfolioLabResult:
    data = {}
    missing = []
    for t in tickers:
        df = cached_ohlcv(t, TIMEFRAMES[interval]["period"], interval)
        if df is None or df.empty:
            missing.append(t)
        else:
            data[t] = df
    if not data:
        raise ValueError("Für keinen Ticker konnten Kurse geladen werden.")
    res = run_portfolio_lab(
        data, train_window=train_window, test_window=test_window, interval=interval
    )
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


def _render_lab() -> None:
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
    interval, train_window, test_window = timeframe_controls("pf")

    b1, b2 = st.columns(2)
    if b1.button("💾 Watchlist speichern", key="btn_pf_save", disabled=not tickers):
        save_watchlist(tickers)
        st.toast("Watchlist gespeichert.", icon="✅")
    if b2.button(
        "🧪 Portfolio testen", type="primary", key="btn_pf_run", disabled=len(tickers) < 2
    ):
        save_watchlist(tickers)
        with st.spinner(f"Teste {len(tickers)} Werte ({TIMEFRAMES[interval]['label']})…"):
            try:
                st.session_state["pf_result"] = _run(
                    tuple(tickers), train_window, test_window, interval
                )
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


def _render_autopilot() -> None:
    from modules.autopilot import load_state, run_once
    from modules.narrator import summarize_news
    from modules.paper_trader import PaperTrader

    from ui.state import current_provider

    section("🤖 Autopilot-Portfolio")
    st.caption(
        "Das Portfolio „autopilot“ wird vom Autopiloten gehandelt (Startskript oder Server). "
        "Hier kannst du es ansehen und einen Durchlauf von Hand starten. Die Erklärung "
        "schreibt das LLM (Ollama) – ohne LLM gibt es eine kurze Regel-Zusammenfassung."
    )
    pt = PaperTrader(name="autopilot")
    state = pt.load()
    summary = pt.get_portfolio_summary()
    a1, a2, a3 = st.columns(3)
    a1.metric("Wert", f"{summary['total_value']:,.0f} €", f"{summary['total_return_pct']:+.1f}%")
    a2.metric("Cash", f"{summary['cash']:,.0f} €")
    a3.metric("Positionen", summary["num_open_positions"])
    if summary["positions"]:
        st.dataframe(
            pd.DataFrame(summary["positions"])[
                ["symbol", "quantity", "avg_price", "current_price", "value", "unrealized_pnl"]
            ].rename(
                columns={
                    "symbol": "Wert",
                    "quantity": "Menge",
                    "avg_price": "Einstand €",
                    "current_price": "Kurs €",
                    "value": "Wert €",
                    "unrealized_pnl": "Unreal. G/V €",
                }
            ),
            width="stretch",
            hide_index=True,
        )
    st.caption("Kurse der Positionen: Stand des letzten Autopilot-Laufs.")

    last = load_state().get("_last_summary")
    if last:
        st.markdown(f"**Letzter Lauf ({last['time'].replace('T', ' ')}):** {last['text']}")
        if last.get("source") == "regel":
            st.caption("Regel-Zusammenfassung – kein LLM erreichbar.")

    c1, c2 = st.columns(2)
    if c1.button("▶ Autopilot-Durchlauf jetzt", key="btn_ap_run"):
        with st.spinner("Autopilot läuft (Daten laden, Strategien prüfen, umschichten)…"):
            # Zeitebene wie beim laufenden Autopiloten (Startskript/Server), sonst Tageskerzen
            ap_state = load_state()
            tf = next(
                (
                    e.get("interval", "1d")
                    for k, e in ap_state.items()
                    if not k.startswith("_") and isinstance(e, dict)
                ),
                "1d",
            )
            out = run_once(
                load_watchlist(), pt, explain=True, provider=current_provider(), interval=tf
            )
        st.session_state["ap_last_run"] = out
        st.rerun()
    if c2.button("📰 News zur Watchlist", key="btn_ap_news"):
        with st.spinner("Schlagzeilen laden und zusammenfassen…"):
            st.session_state["ap_news"] = summarize_news(
                load_watchlist(), provider=current_provider()
            )
    news = st.session_state.get("ap_news")
    if news:
        with st.expander("📰 News-Zusammenfassung", expanded=True):
            st.markdown(news["text"])
            if news["source"] == "regel":
                st.caption("Ohne LLM: Schlagzeilen ungekürzt.")
    if state.auto_log:
        with st.expander("📋 Autopilot-Protokoll (letzte Einträge)"):
            st.dataframe(
                pd.DataFrame(state.auto_log[-30:][::-1])[
                    ["timestamp", "symbol", "decision", "reasoning", "portfolio_value"]
                ],
                width="stretch",
                hide_index=True,
            )


def render() -> None:
    _render_lab()
    st.divider()
    _render_autopilot()
