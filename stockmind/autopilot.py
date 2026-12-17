"""Autopilot: handelt die Watchlist dauerhaft im Paper-Trading (Portfolio 'autopilot').

Je Wert wählt die KI die beste Strategie (Walk-Forward); das Kapital wird gleich auf
alle Werte mit Signal "investiert" verteilt (höchstens die Grenze je Wert, Rest Cash).

Beispiele:
    python autopilot.py                          # Watchlist aus data/watchlist.txt, läuft bis Strg+C
    python autopilot.py --once                   # ein Durchlauf (z. B. täglich per Cron/Aufgabenplanung)
    python autopilot.py AAPL SAP.DE BTC-USD      # eigene Ticker statt Watchlist
    python autopilot.py --interval 360           # alle 6 Stunden prüfen
    python autopilot.py --timeframe 1h           # Stundenkerzen, prüft stündlich

Beenden: Strg+C oder Datei data/AUTOPILOT_STOP anlegen.
"""

from __future__ import annotations

import argparse
import sys

from config import MAX_SYMBOL_EXPOSURE_PCT
from modules.autopilot import run_forever, run_once, stop_path
from modules.paper_trader import PaperTrader
from modules.watchlist import load_watchlist, parse_tickers


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument(
        "tickers",
        nargs="*",
        help="Ticker, z. B. AAPL BTC-USD (ohne Angabe: gespeicherte Watchlist)",
    )
    ap.add_argument("--once", action="store_true", help="Nur ein Durchlauf, dann beenden")
    ap.add_argument(
        "--timeframe",
        choices=["1d", "1h"],
        default="1d",
        help="Zeitebene der Kerzen: 1d = Tageskerzen (Standard), 1h = Stundenkerzen",
    )
    ap.add_argument(
        "--interval",
        type=float,
        default=None,
        help="Minuten zwischen Läufen (Standard: 360 bei 1d, 60 bei 1h)",
    )
    ap.add_argument("--reselect-days", type=int, default=7, help="Strategie alle N Tage neu wählen")
    ap.add_argument(
        "--max-weight",
        type=float,
        default=MAX_SYMBOL_EXPOSURE_PCT - 1,
        help="Höchstanteil je Wert in Prozent",
    )
    ap.add_argument(
        "--budget", type=float, default=None, help="Startkapital des Autopilot-Portfolios"
    )
    ap.add_argument(
        "--no-explain",
        action="store_true",
        help="Keine Zusammenfassung des Laufs durch das LLM (Ollama)",
    )
    ap.add_argument(
        "--force",
        action="store_true",
        help="Auch bei Urteil 'schlechter' / 'zu wenig Daten' handeln",
    )
    args = ap.parse_args(argv)
    if args.interval is None:
        args.interval = 360.0 if args.timeframe == "1d" else 60.0
    if args.interval <= 0 or args.reselect_days < 1:
        ap.error("--interval muss > 0 und --reselect-days >= 1 sein")
    if not 1 <= args.max_weight <= MAX_SYMBOL_EXPOSURE_PCT:
        ap.error(f"--max-weight muss zwischen 1 und {MAX_SYMBOL_EXPOSURE_PCT:.0f} liegen")
    tickers = parse_tickers(" ".join(args.tickers)) if args.tickers else load_watchlist()

    stop_path().unlink(missing_ok=True)
    trader = PaperTrader(name="autopilot", **({"start_budget": args.budget} if args.budget else {}))
    tf_label = "Tageskerzen" if args.timeframe == "1d" else "Stundenkerzen"
    print(f"Autopilot für {', '.join(tickers)} – {tf_label}, Paper-Trading, Portfolio 'autopilot'.")
    print(f"Beenden: Strg+C oder Datei {stop_path()} anlegen.")
    common = dict(
        trader=trader,
        reselect_days=args.reselect_days,
        max_weight=args.max_weight / 100,
        force_trade=args.force,
        explain=not args.no_explain,
        interval=args.timeframe,
        log=print,
    )
    try:
        if args.once:
            run_once(tickers, **common)
        else:
            run_forever(tickers, interval_min=args.interval, **common)
    except KeyboardInterrupt:
        print("\nAutopilot beendet.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
