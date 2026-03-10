"""
Scraper de pisos.com — fuente principal de datos.

pisos.com no usa DataDome y es scrappeable con httpx normal.
Los anuncios están en div.ad-preview con todos los datos clave.

La interfaz es idéntica a la que esperaría el cliente oficial de Idealista:
search_listings(municipality) -> list[dict] con campos normalizables.
"""
from __future__ import annotations

import random
import re
import time

import httpx
from bs4 import BeautifulSoup
from tenacity import retry, stop_after_attempt, wait_exponential

from src.config.logger import get_logger
from src.config.settings import settings

log = get_logger(__name__)

BASE_URL = "https://www.pisos.com"

MUNICIPALITY_PATHS = {
    "majadahonda": "/venta/chalets-majadahonda/",
    "pozuelo":     "/venta/chalets-pozuelo_de_alarcon/",
    "las_rozas":   "/venta/chalets-las_rozas_de_madrid/",
}

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "es-ES,es;q=0.9",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}


def _sleep() -> None:
    delay = random.uniform(4, 8)
    log.debug("rate_limit_sleep", seconds=round(delay, 1))
    time.sleep(delay)


@retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=2, min=10, max=60))
def _fetch(url: str, client: httpx.Client) -> str:
    response = client.get(url, headers=HEADERS, follow_redirects=True, timeout=20)
    response.raise_for_status()
    return response.text


def _parse_price(text: str) -> float | None:
    match = re.search(r"([\d\.]+)\s*€", text.replace("\xa0", ""))
    if not match:
        return None
    try:
        return float(match.group(1).replace(".", ""))
    except ValueError:
        return None


def _parse_size(text: str) -> float | None:
    match = re.search(r"([\d,]+)\s*m²", text)
    if not match:
        return None
    try:
        return float(match.group(1).replace(",", "."))
    except ValueError:
        return None


def _parse_int(text: str) -> int | None:
    match = re.search(r"(\d+)", text)
    return int(match.group(1)) if match else None


def _parse_card(card, municipality: str) -> dict | None:
    try:
        text = card.get_text(separator=" | ", strip=True)

        # URL e ID del anuncio
        link = card.select_one("a[href*='/comprar/']") or card.select_one("a[href]")
        if not link:
            return None
        href = link.get("href", "")
        if not href:
            return None
        url = BASE_URL + href if href.startswith("/") else href

        # Extraer ID de la URL (último segmento numérico)
        id_match = re.search(r"(\d{8,})", href)
        external_id = id_match.group(1) if id_match else href.strip("/").split("/")[-1]

        # Precio
        price = _parse_price(text)
        if not price or price > settings.MAX_PRICE:
            return None

        # Tamaño
        size_m2 = _parse_size(text)

        # Habitaciones y baños
        rooms = None
        baths = None
        for part in text.split(" | "):
            p = part.lower()
            if "hab" in p:
                rooms = _parse_int(p)
            elif "baño" in p or "bano" in p:
                baths = _parse_int(p)

        # Título / descripción
        title_tag = card.select_one(".ad-preview__title, h2, h3")
        title = title_tag.get_text(strip=True) if title_tag else ""

        desc_tag = card.select_one(".ad-preview__description, .description")
        description = desc_tag.get_text(strip=True) if desc_tag else ""

        # Tipo de inmueble a partir de URL/título
        property_type = _guess_type(href + " " + title)

        # Planta
        floor_match = re.search(r"\b(bajo|[1-9]º|planta\s+\d+)\b", text, re.I)
        floor = floor_match.group(0).lower() if floor_match else None

        text_lower = text.lower()
        has_pool = any(w in text_lower for w in ("piscina", "pool"))
        has_garden = any(w in text_lower for w in ("jardín", "jardin", "garden", "parcela", "terreno"))
        has_garage = any(w in text_lower for w in ("garaje", "garage", "parking"))

        return {
            "propertyCode": external_id,
            "url": url,
            "suggestedTexts": {"title": title or f"Anuncio {external_id}"},
            "description": description,
            "price": price,
            "size": size_m2,
            "rooms": rooms,
            "bathrooms": baths,
            "municipality": municipality,
            "propertyType": property_type,
            "floor": floor,
            "latitude": None,
            "longitude": None,
            "hasLift": None,
            "hasTerrace": has_garden,
            "hasBoxRoom": None,
            "hasPool": has_pool,
            "hasGarage": has_garage,
            "parkingSpace": {"hasParkingSpace": has_garage},
        }
    except Exception as exc:
        log.warning("parse_card_error", error=str(exc))
        return None


def _guess_type(text: str) -> str:
    t = text.lower()
    if any(w in t for w in ("chalet", "casa ", "villa", "adosado", "unifamiliar", "single")):
        return "house"
    if any(w in t for w in ("ático", "atico", "penthouse")):
        return "penthouse"
    if any(w in t for w in ("dúplex", "duplex")):
        return "duplex"
    if "estudio" in t:
        return "studio"
    return "apartment"


def search_listings(municipality: str, max_pages: int = 5) -> list[dict]:
    path = MUNICIPALITY_PATHS.get(municipality)
    if not path:
        log.error("unknown_municipality", municipality=municipality)
        return []

    all_results: list[dict] = []

    with httpx.Client(headers=HEADERS, timeout=20) as client:
        for page_num in range(1, max_pages + 1):
            if page_num == 1:
                url = BASE_URL + path
            else:
                url = BASE_URL + path + str(page_num) + "/"

            log.info("fetching_page", municipality=municipality, page=page_num, url=url)

            try:
                html = _fetch(url, client)
            except Exception as exc:
                log.error("fetch_failed", url=url, error=str(exc))
                break

            soup = BeautifulSoup(html, "lxml")
            cards = soup.select("div.ad-preview")

            if not cards:
                log.info("no_more_cards", municipality=municipality, page=page_num)
                break

            page_results = []
            for card in cards:
                listing = _parse_card(card, municipality)
                if listing:
                    page_results.append(listing)

            log.info("page_scraped", municipality=municipality, page=page_num,
                     cards=len(cards), valid=len(page_results))

            all_results.extend(page_results)

            if len(cards) < 20:  # última página si hay menos de 20 anuncios
                break

            if page_num < max_pages:
                _sleep()

    log.info("scrape_complete", municipality=municipality, total=len(all_results))
    return all_results
