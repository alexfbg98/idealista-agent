"""
Módulo de análisis con OpenAI.

Principios:
- Solo interpreta datos ya calculados por el sistema.
- Nunca inventa datos.
- Separa hechos / inferencias / opinión del modelo.
- Prompts versionados para poder reanalizar histórico.
- Control de costes: solo se llama si score >= MIN_SCORE_FOR_OPENAI.
"""
from __future__ import annotations

import json
from typing import Any

from openai import OpenAI
from tenacity import retry, stop_after_attempt, wait_exponential

from src.config.logger import get_logger
from src.config.settings import settings

log = get_logger(__name__)

PROMPT_VERSION = "v1.0"

# Coste aproximado por token (USD) — actualizar si OpenAI cambia precios
COST_PER_TOKEN = {
    "gpt-4o-mini": {"input": 0.00000015, "output": 0.0000006},
    "gpt-4o":      {"input": 0.000005,   "output": 0.000015},
}

SYSTEM_PROMPT = """Eres un analista inmobiliario experto en el mercado residencial de Madrid (España).

Tu misión es analizar un inmueble y generar un informe claro y accionable.

REGLAS ESTRICTAS:
1. Solo usa los datos que se te proporcionen. No inventes datos.
2. Si un dato no está disponible, indícalo explícitamente con "dato no disponible".
3. Separa claramente: HECHOS (datos del sistema) / INFERENCIAS (conclusiones razonadas) / OPINIÓN (valoración subjetiva del modelo).
4. Sé conciso y directo. El usuario es un inversor particular sofisticado.
5. No uses frases vacías como "es importante considerar" o "hay que tener en cuenta".
6. Responde SIEMPRE en JSON con las claves exactas especificadas.
7. El telegram_text debe usar HTML de Telegram Bot (negrita: <b>, cursiva: <i>, enlaces: <a href="...">).
"""


def _build_user_prompt(
    listing: dict,
    score_breakdown: dict,
    market_data: dict | None,
    comparables: list[dict],
    euribor: dict | None,
    mortgage_monthly: float | None,
    news: list[dict],
) -> str:
    price_per_m2 = listing.get("price_per_m2")
    market_avg = market_data.get("avg_price_per_m2") if market_data else None
    pct_vs_market = None
    if price_per_m2 and market_avg:
        pct_vs_market = round((price_per_m2 - market_avg) / market_avg * 100, 1)

    comp_summary = []
    for c in comparables[:5]:
        comp_summary.append({
            "price": c.get("price"),
            "price_per_m2": c.get("price_per_m2"),
            "size_m2": c.get("size_m2"),
            "bedrooms": c.get("bedrooms"),
        })

    news_summary = [
        {
            "title": n.get("title"),
            "summary": n.get("summary"),
            "sentiment": n.get("sentiment"),
            "published_at": str(n.get("published_at", ""))[:10],
        }
        for n in news[:5]
    ]

    data = {
        "inmueble": {
            "municipio": listing.get("municipality"),
            "tipologia": listing.get("property_type"),
            "habitaciones": listing.get("bedrooms"),
            "banos": listing.get("bathrooms"),
            "m2": listing.get("size_m2"),
            "precio": listing.get("price"),
            "precio_por_m2": price_per_m2,
            "planta": listing.get("floor"),
            "tiene_garaje": listing.get("has_garage"),
            "tiene_terraza": listing.get("has_terrace"),
            "tiene_ascensor": listing.get("has_elevator"),
            "condicion": listing.get("condition"),
            "url": listing.get("url"),
            "titulo": listing.get("title"),
            "descripcion": (listing.get("description") or "")[:500],
        },
        "comparacion_mercado": {
            "precio_medio_zona_m2": market_avg,
            "pct_sobre_bajo_mercado": pct_vs_market,
            "muestra_mercado": market_data.get("sample_size") if market_data else None,
            "fuente_mercado": market_data.get("source") if market_data else None,
            "comparables_recientes": comp_summary,
        },
        "contexto_financiero": {
            "euribor_12m_pct": euribor.get("euribor_12m") if euribor else None,
            "cuota_mensual_estimada_eur": mortgage_monthly,
            "supuestos": "80% financiacion, 30 anos, Euribor + 1.5% diferencial",
        },
        "noticias_relevantes": news_summary,
        "scoring": score_breakdown,
    }

    return f"""Analiza el siguiente inmueble y genera el informe.

DATOS DEL SISTEMA:
{json.dumps(data, ensure_ascii=False, indent=2)}

GENERA una respuesta JSON con exactamente estas claves:
{{
  "short_summary": "máximo 150 caracteres, directo al grano",
  "opportunity_reasons": ["razón 1", "razón 2", "razón 3"],   // máx 3, solo si hay razones reales
  "risk_reasons": ["riesgo 1", "riesgo 2"],                    // máx 3, solo si hay riesgos reales
  "full_analysis": "análisis completo en markdown, ~300-400 palabras, con secciones: ## Resumen, ## Datos clave, ## Comparación mercado, ## Contexto financiero, ## Noticias relevantes, ## Conclusión",
  "telegram_text": "mensaje HTML para Telegram Bot API, máx 800 caracteres, con emojis y formato"
}}"""


@retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=2, min=5, max=30))
def _call_openai(model: str, messages: list[dict]) -> tuple[str, int]:
    client = OpenAI(api_key=settings.OPENAI_API_KEY)
    response = client.chat.completions.create(
        model=model,
        messages=messages,
        response_format={"type": "json_object"},
        temperature=0.3,
        max_tokens=1500,
    )
    content = response.choices[0].message.content
    tokens = response.usage.total_tokens
    return content, tokens


def _estimate_cost(model: str, tokens: int) -> float:
    rates = COST_PER_TOKEN.get(model, COST_PER_TOKEN["gpt-4o-mini"])
    # Aproximación: 70% input, 30% output
    return round(tokens * 0.7 * rates["input"] + tokens * 0.3 * rates["output"], 6)


def analyze_listing(
    listing: dict,
    score_breakdown: dict,
    market_data: dict | None,
    comparables: list[dict],
    euribor: dict | None,
    mortgage_monthly: float | None,
    news: list[dict],
    full: bool = False,
) -> dict:
    """
    Genera análisis con OpenAI.

    Args:
        full: si True usa gpt-4o (análisis completo), si False usa gpt-4o-mini (short)

    Returns:
        dict con campos del análisis + metadata de coste
    """
    model = settings.OPENAI_FULL_MODEL if full else settings.OPENAI_SHORT_MODEL

    user_prompt = _build_user_prompt(
        listing=listing,
        score_breakdown=score_breakdown,
        market_data=market_data,
        comparables=comparables,
        euribor=euribor,
        mortgage_monthly=mortgage_monthly,
        news=news,
    )

    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user_prompt},
    ]

    try:
        raw_content, tokens = _call_openai(model, messages)
        result = json.loads(raw_content)
    except Exception as exc:
        log.error("openai_analysis_failed", listing_id=listing.get("id"), error=str(exc))
        return {
            "short_summary": "Análisis no disponible temporalmente.",
            "opportunity_reasons": [],
            "risk_reasons": [],
            "full_analysis": "",
            "telegram_text": "",
            "openai_model": model,
            "prompt_version": PROMPT_VERSION,
            "openai_tokens_used": 0,
            "openai_cost_usd": 0.0,
        }

    cost = _estimate_cost(model, tokens)
    log.info("openai_analysis_done", model=model, tokens=tokens, cost_usd=cost, listing_id=listing.get("id"))

    return {
        "short_summary": result.get("short_summary", ""),
        "opportunity_reasons": result.get("opportunity_reasons", []),
        "risk_reasons": result.get("risk_reasons", []),
        "full_analysis": result.get("full_analysis", ""),
        "telegram_text": result.get("telegram_text", ""),
        "openai_model": model,
        "prompt_version": PROMPT_VERSION,
        "openai_tokens_used": tokens,
        "openai_cost_usd": cost,
    }


def generate_contact_message(listing: dict, analysis: dict) -> str:
    """Genera un mensaje listo para enviar al anunciante. Requiere confirmación del usuario antes de mostrar."""
    model = settings.OPENAI_FULL_MODEL
    prompt = f"""Genera un mensaje breve y profesional para contactar con el anunciante de este inmueble.

El mensaje debe:
- Ser natural y no parecer generado por IA
- Mostrar interés genuino pero sin exceso de entusiasmo
- Pedir una visita o más información
- Ser conciso (máx 100 palabras)
- Estar en español

Inmueble:
- Tipo: {listing.get('property_type')}
- Municipio: {listing.get('municipality')}
- Precio: {listing.get('price'):,} €
- m²: {listing.get('size_m2')}
- URL: {listing.get('url')}

Responde solo con el texto del mensaje, sin explicaciones adicionales."""

    try:
        client = OpenAI(api_key=settings.OPENAI_API_KEY)
        response = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            temperature=0.7,
            max_tokens=200,
        )
        return response.choices[0].message.content.strip()
    except Exception as exc:
        log.error("contact_message_failed", error=str(exc))
        return "No se pudo generar el mensaje. Por favor, contacta manualmente."
