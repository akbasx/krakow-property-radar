"""HTML-safe recommendation messages with factual scoring evidence."""

from html import escape

from app.recommendations.service import RecommendationCategory


def format_recommendation(candidate, translated_title=None):
    listing = candidate.listing
    score = candidate.opportunity
    location = ", ".join(p for p in (listing.district, listing.city) if p)
    best_available = candidate.category is RecommendationCategory.BEST_AVAILABLE
    lines = [
        "🔎 CHECK THIS PROPERTY" if best_available else "⭐ CHECK THIS PROPERTY",
        "",
        f"📍 {escape(location)}",
        "",
        f"🇵🇱 {escape(listing.title)}",
    ]
    translated_title = translated_title or candidate.translated_title_tr
    if translated_title:
        lines.append(f"🇹🇷 {escape(translated_title)}")
    lines.extend([
        "", f"💰 {listing.price_pln:,} PLN",
        f"📐 {listing.area_m2:g} m² • {listing.price_per_m2_pln:,.0f} PLN/m²",
        f"🛏 {listing.rooms} rooms", "",
        (
            "🔎 Best available candidate"
            if best_available
            else (
                "⭐ Highly recommended"
                if score.score >= 80
                else "👍 Worth reviewing"
            )
        ),
        f"Opportunity score: {score.score}/100",
    ])
    if best_available:
        lines.append(
            f"Ranked #{candidate.inventory_rank} of {candidate.inventory_total} "
            "recently seen listings"
        )
    lines.extend(["", "Why it stands out"])
    lines.extend(f"• {escape(reason)}" for reason in score.reasons[:3])
    cautions = list(score.cautions)
    if any("Outside Kraków" in caution for caution in cautions):
        cautions.insert(0, "Outside Kraków — distance/value verification required")
    if cautions:
        lines.extend(["", "Cautions"])
        lines.extend(f"• {escape(caution)}" for caution in cautions[:3])
    lines.extend([
        "", f"Recently seen: {candidate.last_seen.date()} (availability unverified)",
        f'<a href="{escape(listing.url, quote=True)}">🔎 View listing</a>',
        f"Source: {escape(listing.source.title())}",
    ])
    return "\n".join(lines)
