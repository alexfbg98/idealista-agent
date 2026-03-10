"""
Motor de scoring determinista.

No usa IA. Solo matemáticas y reglas sobre datos reales.
El score va de 0 a 100. Cuanto mayor, mejor oportunidad.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class ScoreBreakdown:
    price_vs_market: int = 0        # 0-35 pts
    price_vs_comparables: int = 0   # 0-25 pts
    price_history: int = 0          # 0-20 pts
    affordability: int = 0          # 0-10 pts
    quality_signals: int = 0        # 0-10 pts
    total: int = 0
    label: str = ""
    reasons: list[str] = field(default_factory=list)


LABEL_MAP = [
    (75, "opportunity"),
    (55, "interesting"),
    (35, "fair"),
    (0,  "expensive"),
]

LABEL_ES = {
    "opportunity": "Oportunidad",
    "interesting": "Interesante",
    "fair": "Precio razonable",
    "expensive": "Probablemente caro",
}


def _score_price_vs_market(pct_diff: float | None) -> tuple[int, str | None]:
    """pct_diff: % que el listing está sobre (+) o bajo (-) el mercado."""
    if pct_diff is None:
        return 10, None  # sin datos de mercado → puntuación neutra
    if pct_diff > 20:
        return 0, f"Precio un {abs(pct_diff):.0f}% sobre el mercado"
    if pct_diff > 10:
        return 5, f"Precio un {abs(pct_diff):.0f}% sobre el mercado"
    if pct_diff > 0:
        return 15, None
    if pct_diff > -10:
        return 25, f"Precio un {abs(pct_diff):.0f}% bajo el mercado"
    if pct_diff > -20:
        return 30, f"Precio un {abs(pct_diff):.0f}% bajo el mercado"
    return 35, f"Precio un {abs(pct_diff):.0f}% bajo el mercado — muy por debajo"


def _score_price_vs_comparables(pct_diff: float | None) -> tuple[int, str | None]:
    if pct_diff is None:
        return 8, None
    if pct_diff > 15:
        return 0, f"Caro respecto a comparables similares (+{pct_diff:.0f}%)"
    if pct_diff > 5:
        return 5, f"Ligeramente caro vs comparables (+{pct_diff:.0f}%)"
    if pct_diff > -5:
        return 12, None
    if pct_diff > -15:
        return 20, f"Más barato que comparables similares ({pct_diff:.0f}%)"
    return 25, f"Significativamente más barato que comparables ({pct_diff:.0f}%)"


def _score_price_history(price_changes: list[dict], days_on_market: int | None) -> tuple[int, str | None]:
    if not price_changes:
        base = 5
        if days_on_market and days_on_market > 90:
            return base + 3, f"Lleva {days_on_market} días sin venderse (posible margen)"
        return base, None

    total_change_pct = sum(c.get("change_pct", 0) for c in price_changes if c.get("direction") == "down")
    drops = [c for c in price_changes if c.get("direction") == "down"]
    n_drops = len(drops)

    if total_change_pct == 0:
        score = 5
        reason = None
    elif abs(total_change_pct) < 5:
        score = 10
        reason = f"Bajó un {abs(total_change_pct):.1f}% desde publicación"
    elif abs(total_change_pct) < 15:
        score = 15
        reason = f"Bajó un {abs(total_change_pct):.1f}% desde publicación ({n_drops} bajada{'s' if n_drops > 1 else ''})"
    else:
        score = 20
        reason = f"Bajó un {abs(total_change_pct):.1f}% desde publicación — vendedor con urgencia"

    if days_on_market and days_on_market > 90:
        score = min(score + 3, 20)
        extra = f" · {days_on_market} días en mercado"
        reason = (reason or "") + extra

    return score, reason


def _score_affordability(mortgage_monthly: float | None, reference_salary: float = 3500.0) -> tuple[int, str | None]:
    """Compara cuota con salario medio de referencia en zona (Madrid Oeste ~3.500€ neto/mes)."""
    if mortgage_monthly is None:
        return 5, None
    ratio = mortgage_monthly / reference_salary
    if ratio > 0.5:
        return 0, f"Cuota est. {mortgage_monthly:,.0f} €/mes ({ratio*100:.0f}% del salario de referencia)"
    if ratio > 0.4:
        return 3, f"Cuota est. {mortgage_monthly:,.0f} €/mes ({ratio*100:.0f}% del salario de referencia)"
    if ratio > 0.3:
        return 7, f"Cuota est. {mortgage_monthly:,.0f} €/mes"
    return 10, f"Cuota est. {mortgage_monthly:,.0f} €/mes — accesible"


def _score_quality_signals(listing: dict) -> tuple[int, list[str]]:
    score = 0
    bonuses = []
    if listing.get("has_garage"):
        score += 2
        bonuses.append("garaje incluido")
    if listing.get("has_storage"):
        score += 2
        bonuses.append("trastero")
    if listing.get("has_terrace"):
        score += 2
        bonuses.append("terraza")
    floor = listing.get("floor")
    if listing.get("has_elevator") and floor and str(floor).isdigit() and int(floor) > 2:
        score += 2
        bonuses.append("ascensor")
    condition = listing.get("condition")
    if condition in ("new", "good"):
        score += 2
        bonuses.append(f"condición {condition}")
    return min(score, 10), bonuses


def compute_score(
    listing: dict,
    market_avg_price_m2: float | None,
    comparables: list[dict],
    price_changes: list[dict],
    mortgage_monthly: float | None,
    days_on_market: int | None,
) -> ScoreBreakdown:
    breakdown = ScoreBreakdown()
    reasons: list[str] = []

    # 1. Precio vs mercado (0-35)
    price_per_m2 = listing.get("price_per_m2")
    pct_vs_market = None
    if price_per_m2 and market_avg_price_m2:
        pct_vs_market = round((price_per_m2 - market_avg_price_m2) / market_avg_price_m2 * 100, 1)
    pts, reason = _score_price_vs_market(pct_vs_market)
    breakdown.price_vs_market = pts
    if reason:
        reasons.append(reason)

    # 2. Precio vs comparables (0-25)
    pct_vs_comparables = None
    if price_per_m2 and comparables:
        comp_prices = [c["price_per_m2"] for c in comparables if c.get("price_per_m2")]
        if comp_prices:
            comp_avg = sum(comp_prices) / len(comp_prices)
            pct_vs_comparables = round((price_per_m2 - comp_avg) / comp_avg * 100, 1)
    pts, reason = _score_price_vs_comparables(pct_vs_comparables)
    breakdown.price_vs_comparables = pts
    if reason:
        reasons.append(reason)

    # 3. Historial de precio (0-20)
    pts, reason = _score_price_history(price_changes, days_on_market)
    breakdown.price_history = pts
    if reason:
        reasons.append(reason)

    # 4. Accesibilidad financiera (0-10)
    pts, reason = _score_affordability(mortgage_monthly)
    breakdown.affordability = pts
    if reason:
        reasons.append(reason)

    # 5. Señales de calidad (0-10)
    pts, bonuses = _score_quality_signals(listing)
    breakdown.quality_signals = pts
    if bonuses:
        reasons.append("Extras: " + ", ".join(bonuses))

    total = (
        breakdown.price_vs_market
        + breakdown.price_vs_comparables
        + breakdown.price_history
        + breakdown.affordability
        + breakdown.quality_signals
    )
    breakdown.total = total
    breakdown.reasons = reasons

    for threshold, label in LABEL_MAP:
        if total >= threshold:
            breakdown.label = label
            break

    return breakdown
