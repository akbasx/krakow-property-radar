"""HTML-safe recommendation messages with factual scoring evidence."""

from html import escape

from app.analytics import relative_label_text
from app.recommendations.service import RecommendationCategory
from app.scoring import RecommendationClass
from app.telegram.presentation import listing_link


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
    assessment = candidate.buyer_assessment
    if assessment is not None:
        lines.extend(_personal_fit_lines(assessment))
    lines.extend(["", "Why it stands out"])
    lines.extend(f"• {escape(reason)}" for reason in score.reasons[:3])
    cautions = list(assessment.cautions if assessment is not None else score.cautions)
    if any("Outside Kraków" in caution for caution in cautions):
        cautions.insert(0, "Outside Kraków — distance/value verification required")
    if cautions:
        lines.extend(["", "Cautions"])
        lines.extend(f"• {escape(caution)}" for caution in cautions[:3])
    lines.extend(_market_context_lines(candidate.market_context))
    lines.extend([
        "", f"Recently seen: {candidate.last_seen.date()} (availability unverified)",
        listing_link(listing.url),
        f"Source: {escape(listing.source.title())}",
    ])
    return "\n".join(lines)


def _personal_fit_lines(assessment):
    if assessment.recommendation_class is RecommendationClass.LOW_PRIORITY:
        return []
    match = {
        RecommendationClass.STRONG_CANDIDATE: "Strong",
        RecommendationClass.WORTH_REVIEWING: "Worth reviewing",
    }[assessment.recommendation_class]
    lines = [
        "",
        "🎯 Personal fit",
        f"• Match: {match}",
        f"• Confidence: {assessment.confidence.value.title()}",
    ]
    if assessment.positives:
        lines.append(f"• Key positives: {escape('; '.join(assessment.positives[:2]))}")
    if assessment.cautions:
        lines.append(f"• Main tradeoffs: {escape('; '.join(assessment.cautions[:2]))}")
    return lines


def _market_context_lines(context):
    if context is None:
        return ["", "Market context: unavailable (insufficient known inventory)"]
    lines = [
        "",
        "📊 Market context",
        f"• Listing: {context.listing_price_per_m2:,.0f} PLN/m²",
        f"• Known median: {context.benchmark_median_price_per_m2:,.0f} PLN/m² "
        f"({escape(context.benchmark_scope_label)}, n={context.benchmark_sample_size})",
        f"• Difference: {context.delta_percent:+.1f}%",
        f"• Position: {relative_label_text(context.relative_label)}",
        f"• Evidence: {context.evidence_quality.value} (coverage strength)",
    ]
    if context.sensitivity_material:
        lines.append(
            "• Sensitivity median: "
            f"{context.duplicate_sensitivity_median:,.0f} PLN/m² "
            f"(n={context.duplicate_sensitivity_sample_size})"
        )
    lines.append(context.caveat)
    return lines


def _listing_link(url):
    if len(url) > 512:
        return "Listing link omitted (long tracking URL)"
    return f'<a href="{escape(url, quote=True)}">🔎 View listing</a>'
