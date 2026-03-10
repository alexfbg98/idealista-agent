"""
Bot de Telegram — interfaz principal del agente.

Flujo:
1. El pipeline envía alertas con send_listing_alert()
2. El usuario pulsa botones (Me interesa / Descartar / Ver análisis / Recordar más tarde)
3. Los callbacks gestionan cada acción, siempre pidiendo confirmación antes de actuar
4. Nunca se envía ningún mensaje al anunciante de forma automática
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone, timedelta

from telegram import (
    Bot,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Update,
)
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
)

from src.config.logger import get_logger
from src.config.settings import settings
from src.storage import listings_repo
from src.analysis.openai_analyzer import analyze_listing, generate_contact_message

log = get_logger(__name__)

SCORE_EMOJI = {
    "opportunity": "🟢",
    "interesting": "🟡",
    "fair": "🟠",
    "expensive": "🔴",
}

SCORE_LABEL_ES = {
    "opportunity": "OPORTUNIDAD",
    "interesting": "INTERESANTE",
    "fair": "Precio razonable",
    "expensive": "Probablemente caro",
}


def _build_alert_text(listing: dict, analysis: dict, score: float, score_label: str) -> str:
    emoji = SCORE_EMOJI.get(score_label, "⚪")
    label = SCORE_LABEL_ES.get(score_label, score_label)
    muni = listing.get("municipality", "").replace("_", " ").title()
    price = listing.get("price", 0)
    size = listing.get("size_m2")
    ppm2 = listing.get("price_per_m2")
    beds = listing.get("bedrooms")
    prop = listing.get("property_type", "").title()
    url = listing.get("url", "")

    # Usar telegram_text de OpenAI si está disponible, sino construir texto base
    if analysis.get("telegram_text"):
        return analysis["telegram_text"]

    lines = [
        f"{emoji} <b>{label}</b> — {muni}",
        "",
        f"🏠 {prop}" + (f" · {beds} hab" if beds else "") + (f" · {size:.0f} m²" if size else ""),
        f"💰 <b>{price:,.0f} €</b>" + (f" ({ppm2:,.0f} €/m²)" if ppm2 else ""),
    ]

    short = analysis.get("short_summary")
    if short:
        lines += ["", f"💡 <i>{short}</i>"]

    lines += ["", f"🔗 <a href=\"{url}\">Ver en Idealista</a>"]
    lines += [f"\nScore: {score:.0f}/100"]

    return "\n".join(lines)


def _build_keyboard(listing_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("Me interesa", callback_data=f"interested:{listing_id}"),
            InlineKeyboardButton("Descartar", callback_data=f"discard:{listing_id}"),
        ],
        [
            InlineKeyboardButton("Ver análisis", callback_data=f"analysis:{listing_id}"),
            InlineKeyboardButton("Recordar más tarde", callback_data=f"remind:{listing_id}"),
        ],
    ])


async def send_listing_alert(
    listing: dict,
    analysis: dict,
    score: float,
    score_label: str,
    alert_type: str = "new_listing",
) -> str | None:
    """
    Envía una alerta al usuario. Devuelve el message_id de Telegram.
    """
    bot = Bot(token=settings.TELEGRAM_BOT_TOKEN)
    text = _build_alert_text(listing, analysis, score, score_label)
    keyboard = _build_keyboard(listing["id"])

    try:
        message = await bot.send_message(
            chat_id=settings.TELEGRAM_CHAT_ID,
            text=text,
            parse_mode=ParseMode.HTML,
            reply_markup=keyboard,
            disable_web_page_preview=False,
        )
        listings_repo.save_alert(
            listing_id=listing["id"],
            alert_type=alert_type,
            telegram_message_id=str(message.message_id),
            chat_id=settings.TELEGRAM_CHAT_ID,
        )
        log.info("alert_sent", listing_id=listing["id"], message_id=message.message_id)
        return str(message.message_id)
    except Exception as exc:
        log.error("alert_send_failed", listing_id=listing["id"], error=str(exc))
        return None


# ============================================================
# Handlers de callbacks (botones del bot)
# ============================================================

async def _handle_interested(query, listing_id: str) -> None:
    """Pide confirmación antes de generar mensaje de contacto."""
    await query.answer()
    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("Sí, generar mensaje", callback_data=f"confirm_contact:{listing_id}"),
            InlineKeyboardButton("No, volver", callback_data=f"back:{listing_id}"),
        ]
    ])
    await query.edit_message_reply_markup(reply_markup=keyboard)
    await query.message.reply_text(
        "¿Confirmas que quieres contactar con el anunciante?\n"
        "Generaré un mensaje listo para enviar.",
        reply_markup=keyboard,
    )


async def _handle_confirm_contact(query, listing_id: str) -> None:
    """Genera el mensaje de contacto y lo muestra. El usuario lo envía manualmente."""
    await query.answer("Generando mensaje...")
    listing = listings_repo.get_listing_by_external_id.__func__ if False else None

    # Obtener listing desde DB
    result = (
        __import__("src.storage.supabase_client", fromlist=["get_client"])
        .get_client()
        .table("listings")
        .select("*")
        .eq("id", listing_id)
        .maybe_single()
        .execute()
    )
    listing = result.data if result else None
    if not listing:
        await query.message.reply_text("Error: no se encontró el anuncio.")
        return

    msg = generate_contact_message(listing, {})
    await query.message.reply_text(
        f"Mensaje generado (cópialo y envíalo tú manualmente):\n\n<code>{msg}</code>",
        parse_mode=ParseMode.HTML,
    )
    listings_repo.save_user_action(listing_id=listing_id, action="interested", telegram_message_id=str(query.message.message_id))


async def _handle_discard(query, listing_id: str) -> None:
    await query.answer("Descartado.")
    listings_repo.save_user_action(listing_id=listing_id, action="discarded")
    await query.edit_message_reply_markup(reply_markup=None)
    await query.message.reply_text("Anuncio descartado ✓")


async def _handle_analysis(query, listing_id: str) -> None:
    await query.answer("Cargando análisis completo...")

    # Buscar análisis existente en DB
    existing = (
        __import__("src.storage.supabase_client", fromlist=["get_client"])
        .get_client()
        .table("analysis_outputs")
        .select("full_analysis")
        .eq("listing_id", listing_id)
        .order("analyzed_at", desc=True)
        .limit(1)
        .maybe_single()
        .execute()
    )

    if existing and existing.data and existing.data.get("full_analysis"):
        text = existing.data["full_analysis"]
    else:
        text = "Análisis completo no disponible. Usa /analizar para generarlo."

    # Telegram limita mensajes a 4096 chars
    chunks = [text[i:i+4000] for i in range(0, len(text), 4000)]
    for chunk in chunks:
        await query.message.reply_text(chunk, parse_mode=ParseMode.HTML)


async def _handle_remind(query, listing_id: str) -> None:
    await query.answer()
    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("En 1 hora", callback_data=f"remind_1h:{listing_id}"),
            InlineKeyboardButton("Mañana", callback_data=f"remind_1d:{listing_id}"),
            InlineKeyboardButton("En 3 días", callback_data=f"remind_3d:{listing_id}"),
        ]
    ])
    await query.message.reply_text("¿Cuándo quieres que te recuerde?", reply_markup=keyboard)


async def _handle_remind_schedule(query, listing_id: str, delta: timedelta) -> None:
    remind_at = (datetime.now(timezone.utc) + delta).isoformat()
    listings_repo.save_user_action(
        listing_id=listing_id,
        action="remind_later",
        remind_at=remind_at,
    )
    await query.answer(f"Recordatorio guardado.")
    await query.message.reply_text(f"Te recuerdo este anuncio en {_delta_str(delta)} ✓")


def _delta_str(delta: timedelta) -> str:
    seconds = int(delta.total_seconds())
    if seconds < 7200:
        return "1 hora"
    if seconds < 172800:
        return "1 día"
    return "3 días"


async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    data = query.data

    if ":" not in data:
        return

    action, listing_id = data.split(":", 1)

    if action == "interested":
        await _handle_interested(query, listing_id)
    elif action == "confirm_contact":
        await _handle_confirm_contact(query, listing_id)
    elif action == "discard":
        await _handle_discard(query, listing_id)
    elif action == "analysis":
        await _handle_analysis(query, listing_id)
    elif action == "remind":
        await _handle_remind(query, listing_id)
    elif action == "remind_1h":
        await _handle_remind_schedule(query, listing_id, timedelta(hours=1))
    elif action == "remind_1d":
        await _handle_remind_schedule(query, listing_id, timedelta(days=1))
    elif action == "remind_3d":
        await _handle_remind_schedule(query, listing_id, timedelta(days=3))
    elif action == "back":
        await query.answer()
        keyboard = _build_keyboard(listing_id)
        await query.edit_message_reply_markup(reply_markup=keyboard)


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(
        "Agente inmobiliario activo.\n\n"
        "Comandos disponibles:\n"
        "/resumen — alertas de las últimas 24h\n"
        "/pendientes — anuncios con recordatorio\n"
        "/mercado — estadísticas por municipio\n"
        "/pausa — pausar alertas\n"
    )


async def cmd_resumen(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    from datetime import date
    today = date.today().isoformat()
    metrics = (
        __import__("src.storage.supabase_client", fromlist=["get_client"])
        .get_client()
        .table("system_metrics")
        .select("*")
        .eq("date", today)
        .maybe_single()
        .execute()
        .data
    )
    if not metrics:
        await update.message.reply_text("Sin datos para hoy todavía.")
        return

    text = (
        f"<b>Resumen de hoy ({today})</b>\n\n"
        f"Anuncios procesados: {metrics.get('listings_ingested', 0)}\n"
        f"Nuevos anuncios: {metrics.get('listings_new', 0)}\n"
        f"Cambios de precio: {metrics.get('price_changes_detected', 0)}\n"
        f"Alertas enviadas: {metrics.get('alerts_sent', 0)}\n"
        f"Coste OpenAI: ${metrics.get('openai_cost_usd_total', 0):.4f}\n"
    )
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)


def build_application() -> Application:
    app = Application.builder().token(settings.TELEGRAM_BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("resumen", cmd_resumen))
    app.add_handler(CallbackQueryHandler(callback_handler))
    return app


def run_bot() -> None:
    """Arranca el bot en modo polling (para producción usar webhook si se prefiere)."""
    app = build_application()
    log.info("telegram_bot_starting")
    app.run_polling(drop_pending_updates=True)
