"""
Punto de entrada del agente inmobiliario.

Modos:
  python main.py          → producción: scheduler + bot en el mismo proceso
  python main.py run      → ejecuta el pipeline una sola vez (test/debug)
  python main.py euribor  → actualiza el Euríbor manualmente
"""
from __future__ import annotations

import sys
import threading

from src.config.logger import setup_logging, get_logger

log = get_logger(__name__)


def main() -> None:
    setup_logging()
    mode = sys.argv[1] if len(sys.argv) > 1 else "start"

    if mode == "start":
        log.info("starting_agent")
        _start_production()

    elif mode == "run":
        log.info("running_pipeline_once")
        from src.scheduler.pipeline import run_ingestion_pipeline
        run_ingestion_pipeline()

    elif mode == "euribor":
        log.info("refreshing_euribor")
        from src.scheduler.pipeline import run_euribor_refresh
        run_euribor_refresh()

    else:
        print(f"Modo desconocido: {mode}")
        print("Usa: (sin args) | run | euribor")
        sys.exit(1)


def _start_production() -> None:
    """
    Arranca scheduler y bot de Telegram en paralelo.
    El scheduler corre en un thread de background.
    El bot corre en el thread principal (necesita el event loop).
    """
    from src.scheduler.jobs import start_scheduler
    from src.notifications.telegram_bot import run_bot

    # Scheduler en thread daemon — muere solo si el proceso principal muere
    scheduler_thread = threading.Thread(
        target=start_scheduler,
        name="scheduler",
        daemon=True,
    )
    scheduler_thread.start()
    log.info("scheduler_thread_started")

    # Bot en el thread principal — bloquea hasta Ctrl+C o señal de parada
    log.info("starting_telegram_bot")
    run_bot()


if __name__ == "__main__":
    main()
