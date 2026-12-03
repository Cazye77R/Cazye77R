# StockMind – Dashboard und Autopilot als Container (z. B. für einen Server)
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app/stockmind

COPY stockmind/requirements.txt ./requirements.txt
RUN pip install -r requirements.txt

# stock_model/ wird für den optionalen LSTM-Kandidaten importiert (torch ist nicht enthalten)
COPY stock_model /app/stock_model
COPY stockmind /app/stockmind

# Daten (Watchlist, Portfolios, Cache) liegen in einem Volume
VOLUME ["/app/stockmind/data"]
EXPOSE 8501

CMD ["python", "-m", "streamlit", "run", "app.py", "--server.address=0.0.0.0", "--server.headless=true"]
