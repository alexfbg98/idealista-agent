from __future__ import annotations

import hashlib
from typing import Any

from src.config.settings import settings

# Mapeo de municipios: variantes que puede devolver el scraper → clave interna
MUNICIPALITY_MAP = {
    "majadahonda": "majadahonda",
    "pozuelo de alarcón": "pozuelo",
    "pozuelo de alarcon": "pozuelo",
    "pozuelo": "pozuelo",
    "las rozas": "las_rozas",
    "las rozas de madrid": "las_rozas",
    # claves internas ya normalizadas (cuando el scraper las manda directamente)
    "las_rozas": "las_rozas",
}

PROPERTY_TYPE_MAP = {
    "flat": "apartment",
    "apartment": "apartment",
    "piso": "apartment",
    "chalet": "house",
    "house": "house",
    "penthouse": "penthouse",
    "atico": "penthouse",
    "ático": "penthouse",
    "duplex": "duplex",
    "dúplex": "duplex",
    "studio": "studio",
    "estudio": "studio",
}


def normalize_municipality(raw: str) -> str | None:
    return MUNICIPALITY_MAP.get(raw.lower().strip())


def normalize_property_type(raw: str) -> str:
    return PROPERTY_TYPE_MAP.get(raw.lower().strip(), raw.lower().strip())


def compute_content_hash(price: float, size_m2: float | None, address: str | None, property_type: str | None) -> str:
    raw = f"{price}|{size_m2}|{address}|{property_type}"
    return hashlib.md5(raw.encode()).hexdigest()


def normalize_idealista_listing(raw: dict) -> dict | None:
    """
    Convierte un anuncio crudo de Idealista al schema interno.
    Devuelve None si el anuncio no cumple los filtros básicos.
    """
    price = raw.get("price")
    if not price or price > settings.MAX_PRICE:
        return None

    municipality_raw = raw.get("municipality") or raw.get("city") or ""
    municipality = normalize_municipality(municipality_raw)
    if not municipality:
        return None

    size_m2 = raw.get("size")
    price_per_m2 = round(price / size_m2, 2) if size_m2 else None

    property_type_raw = raw.get("propertyType") or raw.get("typology") or ""
    property_type = normalize_property_type(property_type_raw)

    address = raw.get("address") or raw.get("suggestedTexts", {}).get("address")

    content_hash = compute_content_hash(price, size_m2, address, property_type)

    return {
        "external_id": str(raw.get("propertyCode") or raw.get("id")),
        "source": "pisos.com",
        "url": raw.get("url") or f"https://www.pisos.com/comprar/{raw.get('propertyCode')}/",
        "title": raw.get("suggestedTexts", {}).get("title") or raw.get("description", "")[:120],
        "description": raw.get("description"),
        "municipality": municipality,
        "district": raw.get("district"),
        "neighborhood": raw.get("neighborhood"),
        "address": address,
        "latitude": raw.get("latitude"),
        "longitude": raw.get("longitude"),
        "property_type": property_type,
        "bedrooms": raw.get("rooms"),
        "bathrooms": raw.get("bathrooms"),
        "size_m2": size_m2,
        "plot_size_m2": raw.get("plotSize"),
        "floor": str(raw.get("floor")) if raw.get("floor") is not None else None,
        "has_elevator": raw.get("hasLift"),
        "has_garage": raw.get("hasGarage") or (raw.get("parkingSpace", {}).get("hasParkingSpace") if isinstance(raw.get("parkingSpace"), dict) else None),
        "has_storage": raw.get("hasBoxRoom"),
        "has_terrace": raw.get("hasTerrace"),
        "condition": _map_condition(raw.get("status")),
        "construction_year": raw.get("constructedYear"),
        "price": price,
        "price_per_m2": price_per_m2,
        "status": "active",
        "content_hash": content_hash,
    }


def _map_condition(status: str | None) -> str | None:
    if not status:
        return None
    mapping = {
        "newdevelopment": "new",
        "good": "good",
        "renew": "needs_renovation",
        "renewal": "needs_renovation",
    }
    return mapping.get(status.lower(), status.lower())
