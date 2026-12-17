# 🧠 StockMind

**Lokales KI-gestütztes Aktienanalyse-Tool** – läuft vollständig auf deinem Rechner.
Keine Cloud, keine API-Kosten, keine Datenweitergabe.

> ⚠️ **Haftungsausschluss:** StockMind ist ein experimentelles Bildungs- und
> Unterhaltungsprojekt. Alle Analysen stellen **keine Anlageberatung** dar.

---

## 📸 Screenshots

| Dashboard | Paper Trading | Modell-Manager |
|---|---|---|
| *(Screenshot folgt)* | *(Screenshot folgt)* | *(Screenshot folgt)* |

---

## Voraussetzungen

| Komponente | Version | Hinweis |
|---|---|---|
| **Python** | 3.11+ | `python --version` |
| **Ollama** | aktuell | [ollama.ai](https://ollama.ai) – für KI-Funktionen |
| **pip** | aktuell | `pip install --upgrade pip` |

> **Nur Marktdaten & Charts** benötigen kein Ollama – sie funktionieren sofort.

---

## Installation

```bash
cd stockmind
pip install -r requirements.txt
```

> **Zum Aktualisieren der Pins** (nach Änderungen in `requirements.in`):
> ```bash
> pip install pip-tools
> pip-compile requirements.in
> ```
> `requirements.in` enthält die gewünschten Abhängigkeiten ohne Versionspins.
> `requirements.txt` enthält die gepinnten Versionen für reproduzierbare Builds.

---

## Schnellstart in 3 Schritten

### 1. Abhängigkeiten installieren

```bash
cd stockmind
pip install -r requirements.txt
```

### 2. Ollama starten & Modell laden *(optional, für KI-Analyse)*

```bash
# Ollama installieren: https://ollama.ai
ollama serve          # in separatem Terminal
ollama pull llama3    # ~4 GB, einmalig
```

### 3. App starten

```bash
streamlit run app.py
```

Browser öffnet sich automatisch unter **http://localhost:8501**

---

## Features

### 📊 Tab 1 – Analyse & Training
- **Suche** nach Ticker, WKN oder Firmenname (z. B. `SAP.DE`, `519000`, `Apple`)
- **Interaktiver Candlestick-Chart** mit Indikatoren (RSI, MACD, Bollinger Bands, SMAs)
- **LLM-Training**: KI analysiert historische Kerzen und lernt Muster
- **Auto-Modus**: UCB1-Algorithmus wählt automatisch die beste Methode
- **Backtesting**: Strategie-Backtest mit Equity Curve & Sharpe Ratio

### 🧪 Strategie-Labor (Tab 1 → Training & Backtesting)

Der gemeinsame Maßstab für alles, was Signale erzeugt:

- 10 Regel-Strategien mit Parameter-Gittern werden per Walk-Forward getestet: Auswahl
  nur auf der Vergangenheit, Bewertung auf dem folgenden, ungesehenen Zeitraum.
- Optional laufen **ML (Gradient Boosting)** und **LSTM** (aus `stock_model/`, benötigt
  `pip install torch`) mit: Sie werden je Fenster neu trainiert und unter denselben
  Kosten gegen Buy & Hold verglichen (t-Wert).
- Der Backtesting-Tab zeigt zusätzlich denselben „Labor-Maßstab“.
- Das LLM (Ollama lokal) sagt standardmäßig nichts vorher: Es erklärt die Entscheidungen des
  Autopiloten und fasst News zur Watchlist zusammen (Tab Portfolio-Labor). Die alten
  LLM-Vorhersage-Funktionen lassen sich mit `ENABLE_LLM_PREDICTIONS=true` in `.env` einblenden;
  ihre Prompts sind anonymisiert (kein Ticker, kein Datum, Kurse auf 100 normiert).

### 🗂️ Portfolio-Labor

Eine gemischte Watchlist (z. B. `AAPL, SAP.DE, BTC-USD, ETH-USD`) wird gemeinsam getestet:
je Wert Walk-Forward-Auswahl, Kapital gleich verteilt auf alle Werte mit Signal „investiert“
(höchstens 35 % je Wert, Rest Cash), Vergleich mit Buy & Hold des Korbs. Die Watchlist wird in
`data/watchlist.txt` gespeichert. Markt-Regeln: Krypto 365 Tage/Jahr und 0,1 % Gebühr, Aktien
252 Tage und 1 € je Order plus Spread; das Paper-Konto rechnet USD-Kurse in EUR um.

### 💰 Tab 2 – Paper Trading
- Starte mit virtuellem Kapital (Standard: 10.000 €)
- Manuelle Orders oder vollautomatischer KI-Handel
- Portfolio-Übersicht mit Gewinn/Verlust, Win-Rate und Performance-Chart
- Konfigurierbare Ordergebühren & Spreads

### ⚙️ Tab 3 – Modell-Manager
- Ollama-Status auf einen Blick
- Modelle herunterladen mit Echtzeit-Fortschrittsanzeige
- Vergleichstabelle für alle unterstützten Modelle

---

## Projektstruktur

```
stockmind/                     # Import-Wurzel (modules, config, ui)
├── app.py                     # Streamlit-Einstieg (Tabs aus ui/)
├── autopilot.py               # Autopilot-Start (CLI)
├── config/                    # Zentrale Konfiguration (Modelle, Speicher, Trading)
├── ui/                        # Oberfläche: Sidebar, Tabs, Strategie-Labor, Charts
├── modules/
│   ├── data_fetcher.py        # Suche, OHLCV-Download, Bereinigung, Cache
│   ├── features.py            # ML-Merkmale (einzige Quelle für Training + Vorhersage)
│   ├── strategies.py          # Regel-Strategien + gemeinsames Kostenmodell (simulate)
│   ├── strategy_selector.py   # Walk-Forward-Auswahl, Vergleich mit Buy & Hold
│   ├── model_candidates.py    # ML/LSTM als Labor-Kandidaten
│   ├── walk_forward.py        # Generischer Walk-Forward-Backtest
│   ├── signal_backtest.py     # Euro-Backtest von KAUFEN/VERKAUFEN-Signalen
│   ├── metrics.py             # Performance-Kennzahlen
│   ├── paper_trader.py        # Paper-Portfolio, Orders, Auto-/Strategie-Trading
│   ├── autopilot.py           # Dauerbetrieb des Strategie-Tradings
│   ├── risk_manager.py        # Stops, Positionsgröße, Exposure-Grenzen
│   ├── trainer.py             # LLM-Trainingszyklen (anonymisierter Prompt)
│   ├── bandits.py             # Methodenauswahl (UCB1, D-UCB, Thompson)
│   ├── ml_model.py            # sklearn-Modell je Ticker (Training, Hash-gesichert)
│   ├── predictor.py           # Signal-Berechnung (SMA, RSI, MACD, BB, ML)
│   ├── stats.py               # Konfidenzintervall + Baseline der Trefferquote
│   ├── model_manager.py, llm_providers/  # Ollama/NVIDIA-Anbindung
│   ├── explainer.py, sentiment_analyzer.py
│   ├── backtester.py          # Kompatibilitäts-Fassade (alte Importe)
│   └── easter_eggs.py         # 🤫 Überraschungen
└── data/                      # Lokal generierte Daten (gitignore)
    ├── cache/                 # OHLCV-Cache
    ├── training_state/        # Trainingszustand + Modelle je Aktie
    └── portfolio/             # Paper-Trading-Portfolios
```

Gestartet wird immer aus `stockmind/` (bzw. über die Startskripte); die Tests setzen den
Importpfad über `pyproject.toml`.

---

## Unterstützte Modelle

| Modell | Größe | Beschreibung |
|---|---|---|
| `llama3` | ~4.7 GB | ⭐ Empfohlen – ausgewogen, gut für Analyse |
| `mistral` | ~4.1 GB | Schnell & effizient |
| `phi3` | ~2.3 GB | Klein & sparsam, ideal für schwache Hardware |
| `gemma2` | ~5.5 GB | Googles Modell, detaillierte Erklärungen |
| `qwen2` | ~4.4 GB | Mehrsprachig (DE/EN besonders gut) |

---

## Konfiguration

Alle Parameter in `config.py` anpassbar:

```python
ORDER_COST_EUR   = 5.0        # Ordergebühr
SPREAD_PERCENT   = 0.1        # Spread in %
DEFAULT_BUDGET   = 10_000.0   # Startkapital Paper-Trading
LAMBO_PRICE_EUR  = 536_000.0  # 🏎️ Das große Ziel
CACHE_TTL_HOURS  = 24         # OHLCV-Cache Lebensdauer
```

---

## Easter Eggs 🥚

StockMind enthält einige versteckte Überraschungen.

Hinweis: Schau genau hin – manchmal lohnt es sich, öfter auf dasselbe zu klicken.
Und wer fleißig trainiert, wird belohnt... 🤫

> Easter Eggs lassen sich in `.env` deaktivieren: `ENABLE_EASTER_EGGS=false`

---

## Lizenz

MIT – do whatever you want, but don't blame us for YOLO trades.

## Autopilot (Paper-Trading im Dauerbetrieb)

Ohne Browser: handelt die gespeicherte Watchlist (`data/watchlist.txt`, im Portfolio-Labor
bearbeitbar) in einem eigenen Paper-Portfolio `autopilot`.

- Je Wert wählt die KI per Walk-Forward die beste Strategie und wählt alle 7 Tage neu.
- Das Kapital wird **gleich verteilt** auf alle Werte mit Signal „investiert“ (höchstens
  34 % je Wert, Rest Cash); bei jedem Lauf wird auf diese Zielgewichte umgeschichtet.
  Kleine Abweichungen (unter 25 % des Zielwerts bzw. 50 €) bleiben liegen, um Gebühren zu sparen.
- Stop-Loss/Take-Profit je Position; nach einem Stop wird erst wieder gekauft, wenn das
  Signal zwischendurch auf Cash ging.
- Gehandelt wird nur bei Urteil „besser“ oder „unklar“ (sonst mit `--force`).
- Kosten und Währung wie im Paper-Konto (Krypto 0,1 %, Aktien 1 € + Spread, Konto in EUR).

### Auf dem Laptop

```bash
start_autopilot.bat               # Windows (Doppelklick) – nutzt die Watchlist
./start_autopilot.sh              # Linux/macOS
python autopilot.py --once        # ein Durchlauf, z. B. täglich per Aufgabenplanung
python autopilot.py AAPL BTC-USD  # eigene Ticker statt Watchlist
```

Standard: Prüfung alle 6 Stunden (`--interval` in Minuten). Beenden mit Strg+C oder einer
leeren Datei `data/AUTOPILOT_STOP`.

### Stundenkerzen

Labor, Portfolio-Labor und Autopilot können auch mit **1-Stunden-Kerzen** arbeiten
(Umschalter „Zeitebene“ bzw. `python autopilot.py --timeframe 1h`, prüft dann stündlich).
Fenster zählen dann in Stunden (Standard: 1000 Auswahl, 250 Test). Krypto kommt von Binance
(lange Historie), Aktien von Yahoo (nur ~2 Jahre Stundenhistorie, Handelszeiten). Bei
Stundenkerzen wiegen die Kosten deutlich schwerer – im Labor vorher prüfen, ob sich das lohnt.

### Auf einem Server (Docker)

```bash
cd stockmind
docker compose up -d --build      # Dashboard auf Port 8501 + Autopilot im Hintergrund
docker compose logs -f autopilot  # Protokoll ansehen
docker compose down               # stoppen
```

- `./data` wird in beide Container eingebunden: Watchlist, Portfolios und Cache bleiben
  erhalten. Die Watchlist kannst du im Dashboard pflegen; der Autopilot liest sie bei jedem Start.
- Ollama läuft auf dem Server selbst (nicht im Container) und wird über
  `host.docker.internal:11434` erreicht; abweichend per `OLLAMA_HOST` in `.env`.
- Port 8501 nicht ungeschützt ins Internet stellen (kein Login) – z. B. nur im Heimnetz,
  per VPN oder hinter einem Reverse-Proxy mit Passwort.
- Nur Simulation – keine echten Orders.
