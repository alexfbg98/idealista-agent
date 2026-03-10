"""
Pipeline principal del agente.

Este módulo orquesta el flujo completo:
1. Ingestion (scraping/API)
2. Normalización y deduplicación
3. Detección de nuevos anuncios y cambios de precio
4. Enriquecimiento con datos de mercado
5. Scoring determinista
6. Análisis OpenAI (si procede)
7. Alerta por Telegram
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone, timedelta

from src.config.logger import get_logger
from src.config.settings import settings
from src.ingestion.idealista_scraper import search_listings
from src.ingestion.market_client import fetch_euribor, save_euribor, estimate_monthly_mortgage
from src.normalization.normalizer import normalize_idealista_listing
from src.storage import listings_repo
from src.storage.listings_repo import get_price_changes
from src.analysis.scoring_engine import compute_score
from src.analysis.openai_analyzer import analyze_listing
from src.notifications.telegram_bot import send_listing_alert

log = get_logger(__name__)


def _days_on_market(listing_db: dict) -> int | None:
    first_seen = listing_db.get("first_seen_at")
    if not first_seen:
        return None
    try:
        first = datetime.fromisoformat(first_seen.replace("Z", "+00:00"))
        return (datetime.now(timezone.utc) - first).days
    except (ValueError, AttributeError):
        return None


def run_ingestion_pipeline() -> None:
    """
    Job principal: se ejecuta cada CHECK_INTERVAL_MINUTES.
    """
    log.info("pipeline_start")
    euribor = listings_repo.get_latest_euribor()

    for municipality in settings.MUNICIPALITIES:
        log.info("processing_municipality", municipality=municipality)
        _process_municipality(municipality, euribor)

    log.info("pipeline_complete")


def _process_municipality(municipality: str, euribor: dict | None) -> None:
    # 1. Obtener anuncios del portal
    raw_listings = search_listings(municipality)
    if not raw_listings:
        log.warning("no_listings_found", municipality=municipality)
        return

    external_ids_seen: list[str] = []
    new_count = 0
    change_count = 0

    for raw in raw_listings:
        normalized = normalize_idealista_listing(raw)
        if not normalized:
            continue

        external_ids_seen.append(normalized["external_id"])
        existing = listings_repo.get_listing_by_external_id(normalized["external_id"], normalized["source"])

        if not existing:
            # --- NUEVO ANUNCIO ---
            db_listing = listings_repo.upsert_listing(normalized)
            listings_repo.insert_listing_history(
                listing_id=db_listing["id"],
                price=normalized["price"],
                price_per_m2=normalized.get("price_per_m2"),
                status="active",
                raw_data=raw,
            )
            new_count += 1
            listings_repo.bump_daily_metric("listings_new")
            _analyze_and_alert(db_listing, euribor, alert_type="new_listing")

        else:
            # --- ANUNCIO EXISTENTE ---
            listings_repo.upsert_listing({
                **normalized,
                "first_seen_at": existing["first_seen_at"],  # preservar fecha original
                "last_seen_at": datetime.now(timezone.utc).isoformat(),
                "last_checked_at": datetime.now(timezone.utc).isoformat(),
            })
            listings_repo.insert_listing_history(
                listing_id=existing["id"],
                price=normalized["price"],
                price_per_m2=normalized.get("price_per_m2"),
                status="active",
                raw_data=raw,
            )

            # Detectar cambio de precio
            if abs(normalized["price"] - existing["price"]) > 100:  # threshold 100€ para ignorar ruido
                listings_repo.insert_price_change(
                    listing_id=existing["id"],
                    price_before=existing["price"],
                    price_after=normalized["price"],
                )
                change_count += 1
                listings_repo.bump_daily_metric("price_changes_detected")

                # Alerta solo si es bajada de precio significativa
                if normalized["price"] < existing["price"] * 0.97:  # bajada > 3%
                    _analyze_and_alert(existing, euribor, alert_type="price_drop")

    # Marcar como removed los que ya no aparecen
    listings_repo.mark_listings_removed(external_ids_seen, "pisos.com", municipality)
    listings_repo.bump_daily_metric("listings_ingested", len(raw_listings))

    log.info(
        "municipality_done",
        municipality=municipality,
        processed=len(raw_listings),
        new=new_count,
        price_changes=change_count,
    )


def _analyze_and_alert(listing: dict, euribor: dict | None, alert_type: str) -> None:
    """Calcula score, analiza con OpenAI si procede y envía alerta."""
    # Datos de mercado
    market_data = listings_repo.get_latest_market_data(listing["municipality"], listing.get("property_type"))
    market_avg = market_data.get("avg_price_per_m2") if market_data else None

    # Comparables
    comparables = listings_repo.get_comparables(listing)

    # Historial de precios
    price_changes = get_price_changes(listing["id"])

    # Cuota hipotecaria estimada
    mortgage_monthly = None
    if euribor and euribor.get("euribor_12m") and listing.get("price"):
        mortgage_monthly = estimate_monthly_mortgage(listing["price"], euribor["euribor_12m"])

    days_on_market = _days_on_market(listing)

    # Scoring determinista
    breakdown = compute_score(
        listing=listing,
        market_avg_price_m2=market_avg,
        comparables=comparables,
        price_changes=price_changes,
        mortgage_monthly=mortgage_monthly,
        days_on_market=days_on_market,
    )

    log.info("score_computed", listing_id=listing["id"], score=breakdown.total, label=breakdown.label)

    # Solo analizar y alertar si supera el umbral
    if breakdown.total < settings.SCORE_ALERT_THRESHOLD:
        log.info("score_below_threshold", listing_id=listing["id"], score=breakdown.total)
        _save_analysis_only(listing, breakdown, market_data, market_avg, euribor, mortgage_monthly)
        return

    # Análisis OpenAI (short, gpt-4o-mini)
    analysis = {}
    if breakdown.total >= settings.MIN_SCORE_FOR_OPENAI:
        analysis = analyze_listing(
            listing=listing,
            score_breakdown={
                "total": breakdown.total,
                "label": breakdown.label,
                "components": {
                    "price_vs_market": breakdown.price_vs_market,
                    "price_vs_comparables": breakdown.price_vs_comparables,
                    "price_history": breakdown.price_history,
                    "affordability": breakdown.affordability,
                    "quality_signals": breakdown.quality_signals,
                },
                "reasons": breakdown.reasons,
            },
            market_data=market_data,
            comparables=comparables,
            euribor=euribor,
            mortgage_monthly=mortgage_monthly,
            news=[],  # noticias en Fase 2
            full=False,
        )

    # Guardar análisis
    analysis_record = {
        "listing_id": listing["id"],
        "score": breakdown.total,
        "score_label": breakdown.label,
        "score_breakdown": {
            "price_vs_market": breakdown.price_vs_market,
            "price_vs_comparables": breakdown.price_vs_comparables,
            "price_history": breakdown.price_history,
            "affordability": breakdown.affordability,
            "quality_signals": breakdown.quality_signals,
            "reasons": breakdown.reasons,
        },
        "market_avg_price_m2": market_avg,
        "euribor_at_analysis": euribor.get("euribor_12m") if euribor else None,
        "mortgage_monthly_est": mortgage_monthly,
        "comparables": [{"price": c.get("price"), "price_per_m2": c.get("price_per_m2"), "size_m2": c.get("size_m2")} for c in comparables[:10]],
        **{k: v for k, v in analysis.items() if k not in ("opportunity_reasons", "risk_reasons")},
        "opportunity_reasons": analysis.get("opportunity_reasons", []),
        "risk_reasons": analysis.get("risk_reasons", []),
    }
    listings_repo.save_analysis(analysis_record)
    listings_repo.bump_daily_metric("analyses_run")

    if analysis.get("openai_cost_usd"):
        listings_repo.bump_daily_metric("openai_tokens_total", analysis.get("openai_tokens_used", 0))

    # Enviar alerta Telegram
    asyncio.run(
        send_listing_alert(
            listing=listing,
            analysis=analysis,
            score=breakdown.total,
            score_label=breakdown.label,
            alert_type=alert_type,
        )
    )
    listings_repo.bump_daily_metric("alerts_sent")


def _save_analysis_only(listing, breakdown, market_data, market_avg, euribor, mortgage_monthly) -> None:
    """Guarda el análisis en DB sin generar alerta ni llamar a OpenAI."""
    listings_repo.save_analysis({
        "listing_id": listing["id"],
        "score": breakdown.total,
        "score_label": breakdown.label,
        "score_breakdown": {
            "price_vs_market": breakdown.price_vs_market,
            "price_vs_comparables": breakdown.price_vs_comparables,
            "price_history": breakdown.price_history,
            "affordability": breakdown.affordability,
            "quality_signals": breakdown.quality_signals,
            "reasons": breakdown.reasons,
        },
        "market_avg_price_m2": market_avg,
        "euribor_at_analysis": euribor.get("euribor_12m") if euribor else None,
        "mortgage_monthly_est": mortgage_monthly,
    })


def run_euribor_refresh() -> None:
    """Job diario: actualiza el Euríbor."""
    log.info("euribor_refresh_start")
    data = fetch_euribor()
    if data:
        save_euribor(data)
        log.info("euribor_refreshed", value=data.get("euribor_12m"))
    else:
        log.warning("euribor_refresh_failed")


def run_remind_check() -> None:
    """Comprueba y re-envía recordatorios pendientes."""
    pendientes = listings_repo.get_pending_reminders()
    if not pendientes:
        return
    log.info("reminders_due", count=len(pendientes))
    euribor = listings_repo.get_latest_euribor()
    for action in pendientes:
        listing = action.get("listings")
        if listing:
            _analyze_and_alert(listing, euribor, alert_type="remind")
            # Marcar como procesado (notes = 'sent')
            __import__("src.storage.supabase_client", fromlist=["get_client"]).get_client().table("user_actions").update({"notes": "sent"}).eq("id", action["id"]).execute()
