# Archiv (eingefroren)

Diese Teile werden für StockMind als persönliches Analyse- und Paper-Trading-Werkzeug
derzeit nicht gebraucht. Sie liegen hier unverändert, falls sie wieder nützlich werden.
Sie werden weder getestet noch in der CI gebaut und können veralten.

| Ordner | Was es war | Wiederherstellen |
|---|---|---|
| `frontend/` | Next.js-16-Weboberfläche, nur mit Beispieldaten, ohne Backend | `git mv archive/frontend frontend`, dann `npm ci && npm run dev`; den CI-Job `frontend` aus der Git-Historie zurückholen |
| `stock_model_app/` | Eigene Streamlit-App für das LSTM (`app.py`, Starter `run.py`) | `git mv archive/stock_model_app/app.py stock_model/app.py` und `git mv archive/stock_model_app/run.py run.py`, Start mit `streamlit run run.py` aus dem Repo-Root |

Das LSTM selbst (`stock_model/` mit Daten, Modell und Training) ist **nicht** archiviert:
Es läuft als Kandidat im Strategie-Labor von StockMind.
