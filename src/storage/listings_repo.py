from __future__ import annotations

from datetime import datetime, timezone, timedelta, date

from src.config.logger import get_logger
from src.storage.supabase_client import get_client

log = get_logger(__name__)


def _first(result) -> dict | None:
    """Devuelve el primer elemento de un resultado de Supabase, o None si está vacío."""
    data = result.data if result else []
    return data[0] if data else None


def get_listing_by_external_id(external_id: str, source: str) -> dict | None:
    result = (
        get_client()
        .table("listings")
        .select("*")
        .eq("external_id", external_id)
        .eq("source", source)
        .limit(1)
        .execute()
    )
    return _first(result)


def upsert_listing(data: dict) -> dict:
    result = (
        get_client()
        .table("listings")
        .upsert(data, on_conflict="external_id,source")
        .execute()
    )
    return result.data[0]


def insert_listing_history(listing_id: str, price: float, price_per_m2: float | None, status: str, raw_data: dict) -> None:
    get_client().table("listing_history").insert({
        "listing_id": listing_id,
        "price": price,
        "price_per_m2": price_per_m2,
        "status": status,
        "raw_data": raw_data,
    }).execute()


def insert_price_change(listing_id: str, price_before: float, price_after: float) -> None:
    get_client().table("price_changes").insert({
        "listing_id": listing_id,
        "price_before": price_before,
        "price_after": price_after,
    }).execute()
    log.info("price_change_recorded", listing_id=listing_id, before=price_before, after=price_after)


def get_active_listings(municipality: str | None = None) -> list[dict]:
    query = get_client().table("listings").select("*").eq("status", "active")
    if municipality:
        query = query.eq("municipality", municipality)
    return query.execute().data or []


def get_comparables(listing: dict, window_days: int = 90) -> list[dict]:
    size = listing.get("size_m2")
    if not size:
        return []

    cutoff = (datetime.now(timezone.utc) - timedelta(days=window_days)).isoformat()

    result = (
        get_client()
        .table("listings")
        .select("id, price, price_per_m2, size_m2, bedrooms, url")
        .eq("municipality", listing["municipality"])
        .eq("property_type", listing.get("property_type", "apartment"))
        .gte("size_m2", size * 0.75)
        .lte("size_m2", size * 1.25)
        .gte("last_seen_at", cutoff)
        .neq("id", listing["id"])
        .limit(20)
        .execute()
    )
    return result.data or []


def mark_listings_removed(external_ids_seen: list[str], source: str, municipality: str) -> int:
    active = (
        get_client()
        .table("listings")
        .select("id, external_id")
        .eq("source", source)
        .eq("municipality", municipality)
        .eq("status", "active")
        .execute()
        .data or []
    )
    to_remove = [r["id"] for r in active if r["external_id"] not in external_ids_seen]
    if to_remove:
        get_client().table("listings").update({"status": "removed"}).in_("id", to_remove).execute()
        log.info("listings_marked_removed", count=len(to_remove), source=source)
    return len(to_remove)


def save_analysis(data: dict) -> dict:
    result = get_client().table("analysis_outputs").insert(data).execute()
    return result.data[0]


def save_alert(listing_id: str, alert_type: str, telegram_message_id: str | None, chat_id: str) -> None:
    get_client().table("alerts").insert({
        "listing_id": listing_id,
        "alert_type": alert_type,
        "telegram_message_id": telegram_message_id,
        "telegram_chat_id": chat_id,
        "delivered": True,
    }).execute()


def save_user_action(listing_id: str, action: str, telegram_message_id: str | None = None, remind_at: str | None = None) -> None:
    get_client().table("user_actions").insert({
        "listing_id": listing_id,
        "action": action,
        "telegram_message_id": telegram_message_id,
        "remind_at": remind_at,
    }).execute()


def get_pending_reminders() -> list[dict]:
    now = datetime.now(timezone.utc).isoformat()
    return (
        get_client()
        .table("user_actions")
        .select("*, listings(*)")
        .eq("action", "remind_later")
        .lte("remind_at", now)
        .is_("notes", "null")
        .execute()
        .data or []
    )


def get_latest_market_data(municipality: str, property_type: str | None = None) -> dict | None:
    query = (
        get_client()
        .table("market_data")
        .select("*")
        .eq("municipality", municipality)
        .order("period_start", desc=True)
        .limit(1)
    )
    if property_type:
        query = query.eq("property_type", property_type)
    return _first(query.execute())


def get_latest_euribor() -> dict | None:
    result = (
        get_client()
        .table("interest_rates")
        .select("*")
        .order("date", desc=True)
        .limit(1)
        .execute()
    )
    return _first(result)


def get_price_changes(listing_id: str) -> list[dict]:
    result = (
        get_client()
        .table("price_changes")
        .select("*")
        .eq("listing_id", listing_id)
        .order("changed_at", desc=True)
        .execute()
    )
    return result.data or []


def bump_daily_metric(field: str, amount: int = 1) -> None:
    today = date.today().isoformat()
    client = get_client()
    existing = _first(client.table("system_metrics").select("*").eq("date", today).limit(1).execute())
    if existing:
        client.table("system_metrics").update({
            field: (existing.get(field) or 0) + amount,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }).eq("date", today).execute()
    else:
        client.table("system_metrics").insert({"date": today, field: amount}).execute()
