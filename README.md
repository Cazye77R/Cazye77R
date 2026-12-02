# StockMind-Workspace

Persönliches Werkzeug für Aktienanalyse und Paper-Trading zum Üben. ⚠️ Alles ist ein
experimentelles Bildungsprojekt und **keine Anlageberatung**.

| Ordner | Was es ist | Start | Doku |
|---|---|---|---|
| [`stockmind/`](stockmind/README.md) | Streamlit-Dashboard: Marktdaten, technische Indikatoren, lokale LLM-Analyse (Ollama/NVIDIA), Bandit-Training, Paper-Trading, Backtests | `./start.sh` (Linux/macOS) bzw. `stockmind/start.bat` (Windows) | [stockmind/README.md](stockmind/README.md) |
| [`stock_model/`](stock_model/README.md) | PyTorch-LSTM (Rendite-Prognose); läuft als Kandidat im Strategie-Labor, CLI-Training über `python -m stock_model.train` | – | [stock_model/README.md](stock_model/README.md) |
| [`archive/`](archive/README.md) | Eingefroren: Next.js-Frontend und die alte LSTM-Streamlit-App | – | [archive/README.md](archive/README.md) |

## Entwicklung

```bash
pip install -r requirements.txt      # alle Python-Teilprojekte
pytest tests/                         # Tests (stock_model-Tests brauchen torch)
ruff check stockmind/ stock_model/    # Lint
```

Die CI (`.github/workflows/ci.yml`) führt Lint, Typprüfung und Tests für
`stockmind/` und `stock_model/` aus; das Archiv wird nicht gebaut.

`AUDIT_REPORT.md` enthält das ursprüngliche Sicherheits-/Qualitäts-Audit;
die dort genannten kritischen Befunde sind inzwischen behoben (siehe
Git-Historie, Commits `fix: …`).
