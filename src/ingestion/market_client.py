"""
Cliente para datos de mercado — fuentes gratuitas y oficiales.

Fuentes:
- MITMA: precio medio €/m² por municipio (datos de tasación)
- Banco de España / euribor-rates.eu: Euríbor 12 meses
"""
from __future__ import annotations

import httpx
from datetime import date, datetime, timezone
from tenacity import retry, stop_after_attempt, wait_exponential

from src.config.logger import get_logger
from src.storage.supabase_client import get_client

log = get_logger(__name__)

# Euríbor — Banco de España estadísticas (serie BE) publicada mensualmente
# URL de la serie histórica en formato JSON
EURIBOR_URL = "https://www.bde.es/webbde/es/estadis/infoest/si_1_1.csv"

# Mapeo municipio interno → código INE
MUNICIPALITY_INE_CODE = {
    "majadahonda": "28080",
    "pozuelo": "28115",
    "las_rozas": "28127",
}


@retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=2, min=10, max=60))
def fetch_euribor() -> dict | None:
    """
    Obtiene el Euríbor 12m más reciente.
    Fuente alternativa: euribor-rates.eu (HTML simple, parseable).
    """
    try:
        url = "https://www.euribor-rates.eu/es/tipos-de-interes-euribor-actuales.asp"
        with httpx.Client(timeout=15) as client:
            response = client.get(url, headers={"User-Agent": "Mozilla/5.0"})
            response.raise_for_status()

        from bs4 import BeautifulSoup
        soup = BeautifulSoup(response.text, "lxml")

        # La tabla principal muestra los tipos actuales
        rows = soup.select("table tr")
        euribor_12m = None
        for row in rows:
            cells = row.select("td")
            if len(cells) >= 2:
                label = cells[0].get_text(strip=True).lower()
                if "12" in label and "mes" in label:
                    value_text = cells[1].get_text(strip=True).replace(",", ".").replace("%", "").strip()
                    try:
                        euribor_12m = float(value_text)
                    except ValueError:
                        pass

        if euribor_12m is not None:
            log.info("euribor_fetched", value=euribor_12m)
            return {
                "date": date.today().isoformat(),
                "euribor_12m": euribor_12m,
                "source": "euribor-rates.eu",
            }
    except Exception as exc:
        log.error("euribor_fetch_error", error=str(exc))
    return None


def save_euribor(data: dict) -> None:
    get_client().table("interest_rates").upsert(data, on_conflict="date").execute()
    log.info("euribor_saved", date=data["date"])


def estimate_monthly_mortgage(price: float, euribor_12m: float, ltv: float = 0.80, years: int = 30, spread: float = 1.5) -> float:
    """
    Calcula la cuota hipotecaria mensual estimada.

    Args:
        price: precio del inmueble en euros
        euribor_12m: Euríbor 12m en % anual (ej: 3.5)
        ltv: loan-to-value ratio (por defecto 80%)
        years: plazo en años (por defecto 30)
        spread: diferencial sobre Euríbor en % (por defecto 1.5%)

    Returns:
        Cuota mensual estimada en euros
    """
    principal = price * ltv
    annual_rate = (euribor_12m + spread) / 100
    monthly_rate = annual_rate / 12
    n_payments = years * 12

    if monthly_rate == 0:
        return principal / n_payments

    cuota = principal * (monthly_rate * (1 + monthly_rate) ** n_payments) / ((1 + monthly_rate) ** n_payments - 1)
    return round(cuota, 2)
