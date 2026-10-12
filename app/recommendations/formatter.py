"""HTML-safe recommendation messages with factual scoring evidence."""

import re
from html import escape

from app.analytics import relative_label_text
from app.recommendations.service import RecommendationCategory
from app.scoring import RecommendationClass
from app.telegram.presentation import (
    compact_market_context_lines,
    condition_label,
    listing_link,
    source_label,
)


def format_recommendation(candidate, translated_title=None):
    listing = candidate.listing
    score = candidate.opportunity
    location = ", ".join(p for p in (listing.district, listing.city) if p)
    best_available = candidate.category is RecommendationCategory.BEST_AVAILABLE
    return _format_compact_recommendation(
        candidate,
        translated_title=translated_title,
        location=location,
        best_available=best_available,
    )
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
            "🔎 Candidate for review"
            if best_available
            else (
                "⭐ Highly recommended"
                if score.score >= 80
                else "👍 Worth reviewing"
            )
        ),
        f"Opportunity score: {score.score}/100",
    ])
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
        f"Source: {escape(source_label(listing.source))}",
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


def _format_compact_recommendation(
    candidate, *, translated_title: str | None, location: str, best_available: bool
) -> str:
    listing = candidate.listing
    score = candidate.opportunity
    assessment = candidate.buyer_assessment
    label = (
        assessment.recommendation_class.value.replace("_", " ")
        if assessment is not None
        else "WORTH REVIEWING"
    )
    lines = [
        f"🏠 {label} · {assessment.ranking_score}/100"
        if assessment is not None
        else f"🏠 {label}",
        f"📍 {escape(location)}",
        f"🇵🇱 {escape(listing.title)}",
        f"💰 {listing.price_pln:,} PLN",
        f"📐 {listing.area_m2:g} m² · {listing.price_per_m2_pln:,.0f} PLN/m² "
        f"· {listing.rooms} rooms",
        _recommendation_facts(listing),
    ]
    translated = translated_title or candidate.translated_title_tr
    if translated:
        lines.insert(3, f"🇹🇷 {escape(translated)}")
    value_reasons = list(assessment.positives if assessment is not None else score.reasons)
    check_reasons = list(assessment.cautions if assessment is not None else [])
    check_reasons.extend(score.cautions)
    if value_reasons:
        lines.extend(["WHY IT FITS", *[f"• {escape(reason)}" for reason in value_reasons[:4]]])
    if check_reasons:
        # Preserve the factual cautions previously visible below the removed rank line.
        check_limit = 3 if best_available else 4
        lines.extend([
            "CHECK", *[f"• {escape(reason)}" for reason in check_reasons[:check_limit]]
        ])
    lines.extend(_compact_market_context(candidate.market_context))
    lines.extend([listing_link(listing.url), f"Source: {escape(source_label(listing.source))}"])
    return "\n\n".join(part for part in lines if part)


def _recommendation_facts(listing) -> str:
    facts: list[str] = []
    if listing.has_parking is True:
        facts.append("🚗 Parking ✅")
    elif listing.has_parking is False:
        facts.append("🚗 Parking ❌")
    if listing.floor is not None:
        facts.append(f"🏢 Floor {listing.floor}")
    if listing.elevator is True:
        facts.append("🛗 Elevator ✅")
    elif listing.elevator is False:
        facts.append("🛗 Elevator ❌")
    if listing.has_garden is True:
        facts.append("🌿 Garden ✅")
    if listing.has_balcony is True:
        facts.append("🌇 Balcony ✅")
    if listing.has_terrace is True:
        facts.append("🏡 Terrace ✅")
    if listing.construction_year is not None:
        facts.append(f"🏗️ Built {listing.construction_year}")
    if listing.condition is not None and listing.condition.value != "unknown":
        facts.append(f"🏗️ {condition_label(listing.condition)}")
    return " · ".join(facts)


def _compact_market_context(context) -> list[str]:
    return compact_market_context_lines(context)


def _listing_link(url):
    if len(url) > 512:
        return "Listing link omitted (long tracking URL)"
    return f'<a href="{escape(url, quote=True)}">🔎 View listing</a>'


def format_top20_candidate(candidate, *, rank, total, similar_offer_ids=()):
    """Bounded V2 inventory card; presentation never changes candidate facts/scores."""
    from app.normalize.parking import assess_parking

    listing = candidate.listing
    assessment = candidate.buyer_assessment
    parking = assess_parking(listing)

    def plain(value, limit=160):
        value = " ".join(str(value).split())
        encoded = value.encode("utf-16-le")
        if len(encoded) > limit * 2:
            value = encoded[:(limit - 1) * 2].decode("utf-16-le", errors="ignore") + "…"
        return escape(value)

    location = ", ".join(p for p in (listing.district, listing.city) if p)
    condition = assessment.detected_condition if assessment else listing.condition
    parking_text = {True: "Yes", False: "No", None: "Unknown — verify"}[parking.available]
    facts = [
        f"Parking: {parking_text}",
        f"Year: {listing.construction_year or 'Unknown'}",
        f"Condition: {condition_label(condition)}",
    ]
    outdoor = [name for field, name in (
        ("has_garden", "Garden"), ("has_terrace", "Terrace"), ("has_balcony", "Balcony")
    ) if getattr(listing, field) is True]
    facts.extend(outdoor)
    cautions = []
    if listing.city.casefold() not in {"kraków", "krakow"}:
        cautions.append(f"Reported locality outside Kraków: {listing.city}; verify distance/value")
    # Existing inventory-audit review bounds; disclosure only, never a score/filter change.
    if listing.price_per_m2_pln < 3000 or listing.price_per_m2_pln > 40000:
        cautions.append("Price/area outlier: verify full price and ownership scope")
    if re.search(r"\budział(?:ów|u|y)?\b|\bTBS\b", listing.title + " " +
                 (listing.description or ""), re.I):
        cautions.append("Ownership scope review: share/TBS wording; verify what is being sold")
    if parking.available is None:
        cautions.append("Parking unknown; verify dedicated parking and its cost")
    if condition is None or condition == "unknown":
        cautions.append("Condition unknown; verify interior finish")
    if condition == "developer_standard":
        cautions.append("Developer standard: interior finishing required")
    if listing.construction_year and listing.construction_year > listing.fetched_at.year:
        cautions.append("Future advertised construction year; verify completion/handover")
    if parking.extra_pln:
        kind = "Mandatory" if parking.mandatory else "Optional" if parking.optional else "Extra"
        cautions.append(
            f"{kind} parking: +{parking.extra_pln:,} PLN; "
            f"total with parking {parking.effective_price(listing):,} PLN"
        )
    cautions.extend(parking.cautions)
    if candidate.possible_duplicate_ids:
        cautions.append(
            "Likely duplicate (not confirmed): DB "
            + ", ".join(map(str, candidate.possible_duplicate_ids))
        )
    if similar_offer_ids:
        cautions.append(
            "Similar offer: DB " + ", ".join(map(str, similar_offer_ids))
            + "; possible same unit — verify (not confirmed)"
        )
    if candidate.confirmed_cluster_size > 1:
        cautions.append(
            f"Confirmed duplicate representative ({candidate.confirmed_cluster_size} sources)"
        )
    if assessment:
        cautions.extend(assessment.cautions)
    cautions.extend(candidate.opportunity.cautions)
    cautions = list(dict.fromkeys(cautions))
    reasons = assessment.positives if assessment else candidate.opportunity.reasons
    tier = assessment.recommendation_class.value.replace("_", " ") if assessment else "REVIEW"
    score = assessment.ranking_score if assessment else candidate.opportunity.score
    lines = [
        f"<b>TOP {total} · #{rank}/{total}</b>",
        f"<b>{tier} · {score}/100</b>",
        f"{listing.property_type.value.title()} · {plain(location, 100)}",
        plain(listing.title, 120),
        f"<b>{listing.price_pln:,} PLN</b> · {listing.area_m2:g} m² · "
        f"{listing.price_per_m2_pln:,.0f} PLN/m² · {listing.rooms} rooms",
        " · ".join(facts),
        "WHY IT FITS\n" + "\n".join(f"• {plain(reason, 120)}" for reason in reasons[:4]),
    ]
    if cautions:
        lines.append("CHECK\n" + "\n".join(f"• {plain(caution, 160)}" for caution in cautions[:10]))
        if len(cautions) > 10:
            lines.append(f"{len(cautions) - 10} further uncertainties; check the full listing.")
    lines.extend([
        f"Seen {candidate.last_seen.date()} · availability unverified",
        listing_link(listing.url),
        f"{plain(source_label(listing.source), 50)} · DB {candidate.database_id}",
    ])
    return "\n\n".join(lines)
