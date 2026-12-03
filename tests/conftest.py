"""Gemeinsame Test-Fixtures."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _no_network_fx(monkeypatch, request):
    """Wechselkurse nie live abrufen: 1 EUR = 1 Fremdwährung (außer im FX-Test selbst)."""
    if "real_fx" in request.keywords:
        return
    from modules import markets

    markets._fx_cache.clear()
    monkeypatch.setattr(markets, "_eur_rate", lambda ccy: 1.0)
