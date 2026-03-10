"""
Scheduler de jobs periódicos usando APScheduler.

Jobs:
- ingest_listings: cada CHECK_INTERVAL_MINUTES (default 30 min)
- euribor_refresh: cada 24h a las 08:00
- remind_check: cada 15 min
"""
from __future__ import annotations

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from src.config.logger import get_logger, setup_logging
from src.config.settings import settings
from src.scheduler.pipeline import run_ingestion_pipeline, run_euribor_refresh, run_remind_check

log = get_logger(__name__)


def start_scheduler() -> None:
    setup_logging()
    scheduler = BlockingScheduler(timezone="Europe/Madrid")

    scheduler.add_job(
        run_ingestion_pipeline,
        trigger=IntervalTrigger(minutes=settings.CHECK_INTERVAL_MINUTES),
        id="ingest_listings",
        name="Ingestión de anuncios",
        max_instances=1,
        coalesce=True,
        misfire_grace_time=60,
    )

    scheduler.add_job(
        run_euribor_refresh,
        trigger=CronTrigger(hour=8, minute=0),
        id="euribor_refresh",
        name="Actualización Euríbor",
        max_instances=1,
    )

    scheduler.add_job(
        run_remind_check,
        trigger=IntervalTrigger(minutes=15),
        id="remind_check",
        name="Comprobación de recordatorios",
        max_instances=1,
    )

    log.info("scheduler_starting", jobs=len(scheduler.get_jobs()))

    # Ejecutar ingestion inmediatamente al arrancar (no esperar al primer intervalo)
    scheduler.add_job(
        run_ingestion_pipeline,
        trigger="date",
        id="ingest_on_start",
        name="Ingestión inicial",
    )

    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        log.info("scheduler_stopped")
