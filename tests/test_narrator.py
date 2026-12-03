"""Tests für das LLM als Erklärer (Autopilot-Zusammenfassung, News)."""

from __future__ import annotations

from modules import narrator

RESULTS = [
    {"ticker": "BTC-USD", "decision": "BUY", "target_weight": 0.34, "reason": "Trend → investiert"},
    {"ticker": "AAPL", "decision": "SELL", "target_weight": 0.0, "reason": "Trend → Cash"},
    {"ticker": "SAP.DE", "decision": "HOLD", "target_weight": 0.34, "reason": ""},
]


def test_fallback_without_llm(monkeypatch):
    monkeypatch.setattr(narrator, "_ask", lambda *a, **k: None)
    out = narrator.explain_autopilot_run(RESULTS)
    assert out["source"] == "regel"
    assert "Gekauft: BTC-USD (34%)" in out["text"]
    assert "Verkauft: AAPL" in out["text"]


def test_llm_text_used_and_prompt_contains_decisions(monkeypatch):
    seen = {}

    def fake_ask(prompt, provider=None, model=""):
        seen["prompt"] = prompt
        return "BTC wurde gekauft, AAPL verkauft."

    monkeypatch.setattr(narrator, "_ask", fake_ask)
    out = narrator.explain_autopilot_run(RESULTS)
    assert out == {"text": "BTC wurde gekauft, AAPL verkauft.", "source": "llm"}
    assert "BTC-USD: gekauft, Zielgewicht 34%" in seen["prompt"]
    assert "Keine Prognose" in seen["prompt"]


def test_ask_returns_none_when_llm_offline(monkeypatch):
    import modules.model_manager as mm

    monkeypatch.setattr(mm, "is_llm_ready", lambda provider=None: False)
    assert narrator._ask("hallo") is None


def test_news_summary_with_and_without_llm(monkeypatch):
    import modules.sentiment_analyzer as sa

    heads = {"AAPL": ["Apple stellt neues iPhone vor"], "BTC-USD": []}
    monkeypatch.setattr(sa, "_fetch_headlines", lambda t, n: heads[t])
    monkeypatch.setattr(narrator, "_ask", lambda *a, **k: None)
    out = narrator.summarize_news(["AAPL", "BTC-USD"])
    assert out["source"] == "regel" and "Apple stellt neues iPhone vor" in out["text"]
    monkeypatch.setattr(
        narrator, "_ask", lambda prompt, *a, **k: "Zusammenfassung" if "AAPL" in prompt else None
    )
    assert narrator.summarize_news(["AAPL"])["text"] == "Zusammenfassung"
    monkeypatch.setattr(sa, "_fetch_headlines", lambda t, n: [])
    assert narrator.summarize_news(["AAPL"])["text"] == "Keine Schlagzeilen gefunden."
