"""Compact, HTML-safe Telegram property alert formatting."""

from decimal import Decimal
from html import escape

from app.analytics import relative_label_text
from app.events.models import ListingEventType
from app.filters.hard_filter import FilterDecision
from app.models.property_listing import PropertyListing
from app.monitoring.service import MonitoringResult
from app.normalize import useful_layout_details
from app.scoring import BuyerAssessmentService, OpportunityTier
from app.telegram.presentation import listing_link

PARKING_UNKNOWN_REASON = "Parking is required but its availability is unknown."
OUTSIDE_CITY_REASON_PREFIX = "Listing is outside the preferred city;"


class TelegramMessageFormatter:
    """Render supported monitoring events as safe Telegram HTML."""

    def format(self, result: MonitoringResult) -> str:
        event = result.listing_event
        if event is None:
            raise ValueError("Cannot format a notification without a listing event.")

        status = result.filter_result.decision.value
        if event.event_type is ListingEventType.NEW:
            heading = f"🏠 NEW • {status}"
            price_section = f"💰 {event.current_price_pln:,} PLN"
        elif event.event_type is ListingEventType.PRICE_DROP:
            if (
                event.previous_price_pln is None
                or event.absolute_price_difference_pln is None
                or event.percentage_price_difference is None
            ):
                raise ValueError("PRICE_DROP event is missing price difference data.")
            heading = f"📉 PRICE DROP • {status}"
            price_section = "\n".join(
                [
                    f"📉 {event.previous_price_pln:,} → {event.current_price_pln:,} PLN",
                    f"↓ {event.absolute_price_difference_pln:,} PLN "
                    f"({_format_percentage(event.percentage_price_difference)}%)",
                ]
            )
        else:
            raise ValueError(f"Unsupported notification event: {event.event_type.value}")

        return self._format_sections(result, heading, price_section)

    def format_current_listing(self, result: MonitoringResult, *, heading: str) -> str:
        """Render current listing facts without inventing a notification event."""

        listing = result.listing
        assessment = _assessment(result)
        if assessment is not None:
            heading = f"{heading}\n{_presentation_heading(result, assessment)}"
        return self._format_sections(
            result,
            heading,
            f"💰 {listing.price_pln:,} PLN",
        )

    def _format_sections(
        self, result: MonitoringResult, heading: str, price_section: str
    ) -> str:
        listing = result.listing
        assessment = _assessment(result)
        if result.listing_event is not None:
            heading = _presentation_heading(result, assessment)
        sections = [
            heading,
            f"📍 {escape(self._location(listing))}\n{self._title_section(result)}",
            price_section,
            self._core_metrics(listing),
        ]
        fact_strip = self._fact_strip(listing, result)
        if fact_strip:
            sections.append(fact_strip)
        details = useful_layout_details(listing.description)
        if details:
            sections.append(
                "Useful details\n" + "\n".join(f"• {detail}" for detail in details[:4])
            )
        buyer_section = self._buyer_fit_section(result, assessment)
        if buyer_section:
            sections.append(buyer_section)
        market_section = self._market_context_section(result)
        if market_section:
            sections.append(market_section)
        sections.append(
            f"{listing_link(listing.url)}\n"
            f"Source: {escape(_source_name(listing.source))}"
        )
        return "\n\n".join(sections)

    @staticmethod
    def _market_context_section(result: MonitoringResult) -> str:
        context = result.market_context
        if context is None:
            return ""
        return _compact_market_context(context)
        lines = [
            "📊 Market context",
            f"• Listing: {context.listing_price_per_m2:,.0f} PLN/m²",
            f"• Known median: {context.benchmark_median_price_per_m2:,.0f} PLN/m² "
            f"({escape(context.benchmark_scope_label)}, "
            f"n={context.benchmark_sample_size})",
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
        return "\n".join(lines)

    @staticmethod
    def _buyer_fit_section(result: MonitoringResult, assessment=None) -> str:
        opportunity = result.opportunity_score
        if opportunity is None and assessment is None:
            return _decision_sections(result, None)
        if assessment is None:
            assessment = BuyerAssessmentService().assess(
                result.listing,
                result.filter_result,
                opportunity,
                result.market_context,
            )
        return _decision_sections(result, assessment)
        lines = [
            f"🎯 Buyer fit: {assessment.recommendation_class.value}",
            f"Confidence: {assessment.confidence.value}",
        ]
        if assessment.positives:
            lines.extend(["", "Why:"])
            lines.extend(
                f"• {escape(reason)}" for reason in assessment.positives[:4]
            )
        if assessment.cautions:
            lines.extend(["", "Tradeoffs:"])
            cautions = sorted(
                assessment.cautions,
                key=lambda caution: (
                    not caution.startswith("Major renovation/completion"),
                    caution,
                ),
            )
            lines.extend(
                f"• {escape(caution)}" for caution in cautions[:4]
            )
        return "\n".join(lines)

    @staticmethod
    def _title_section(result: MonitoringResult) -> str:
        lines = [f"🇵🇱 {escape(_clean_text(result.listing.title))}"]
        if result.translated_title_tr:
            lines.append(f"🇹🇷 {escape(_clean_text(result.translated_title_tr))}")
        return "\n".join(lines)

    @staticmethod
    def _shortlist_section(result: MonitoringResult) -> str:
        opportunity = result.opportunity_score
        if opportunity is None or not opportunity.shortlisted:
            return ""
        if opportunity.tier is OpportunityTier.HIGHLY_RECOMMENDED:
            badge = "⭐ Highly recommended"
        else:
            badge = "👍 Worth reviewing"
        lines = [badge, f"Opportunity score: {opportunity.score}/100"]
        if opportunity.reasons:
            lines.extend(["", "Why it stands out"])
            lines.extend(f"• {escape(reason)}" for reason in opportunity.reasons[:3])
        return "\n".join(lines)

    @staticmethod
    def _location(listing: PropertyListing) -> str:
        if listing.district:
            return f"{_clean_text(listing.district)}, {_clean_text(listing.city)}"
        return _clean_text(listing.city)

    @staticmethod
    def _core_metrics(listing: PropertyListing) -> str:
        area = _format_decimal(listing.area_m2)
        return "\n".join(
            [
                f"📐 {area} m² • {listing.price_per_m2_pln:,.0f} PLN/m²",
                f"🛏 {listing.rooms} rooms",
            ]
        )

    @staticmethod
    def _optional_features(listing: PropertyListing) -> str:
        features: list[str] = []
        if listing.has_parking is True:
            features.append("🚗 Parking")
        if listing.has_garden is True:
            features.append("🌿 Garden")
        if listing.has_balcony is True:
            features.append("Balcony")
        if listing.has_terrace is True:
            features.append("Terrace")
        if listing.construction_year is not None:
            features.append(f"Built {listing.construction_year}")
        return " • ".join(features)

    @staticmethod
    def _fact_strip(listing: PropertyListing, result: MonitoringResult) -> str:
        """Show verified listing facts; show unknown parking only for a review."""

        facts: list[str] = []
        if listing.has_parking is True:
            facts.append("🚗 Parking ✅")
        elif listing.has_parking is False:
            facts.append("🚗 Parking ❌")
        elif result.filter_result.decision is FilterDecision.REVIEW:
            facts.append("🚗 Parking ❔")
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
            facts.append(f"🏗️ {_condition_label(listing.condition.value)}")
        return "\n".join(
            " · ".join(facts[index : index + 2])
            for index in range(0, len(facts), 2)
        )
        return " · ".join(facts)

    @staticmethod
    def _review_section(result: MonitoringResult) -> str:
        if result.filter_result.decision is not FilterDecision.REVIEW:
            return ""
        reasons = [_present_review_reason(reason) for reason in result.filter_result.reasons]
        reasons = [reason for reason in reasons if reason]
        if not reasons:
            return ""
        bullets = "\n".join(f"• {escape(reason)}" for reason in reasons)
        return f"⚠️ Review reasons\n{bullets}"


def _present_review_reason(reason: str) -> str:
    if reason == PARKING_UNKNOWN_REASON:
        return "Parking information unknown"
    if reason.startswith(OUTSIDE_CITY_REASON_PREFIX):
        return "Outside Kraków — distance/value verification required"
    return reason.rstrip(".")


def _format_decimal(value: float) -> str:
    return f"{value:.2f}".rstrip("0").rstrip(".")


def _format_percentage(value: Decimal) -> str:
    return f"{value:.2f}".rstrip("0").rstrip(".")


def _clean_text(value: str) -> str:
    return " ".join(value.split())


def _source_name(source: str) -> str:
    return source.replace("_", " ").title()


def _assessment(result: MonitoringResult):
    if result.opportunity_score is None:
        return None
    return BuyerAssessmentService().assess(
        result.listing, result.filter_result, result.opportunity_score, result.market_context
    )


def _presentation_heading(result: MonitoringResult, assessment) -> str:
    label = "WORTH REVIEWING"
    if assessment is not None:
        label = assessment.recommendation_class.value.replace("_", " ")
    score = "" if assessment is None else f" · {assessment.ranking_score}/100"
    is_new = result.listing_event and result.listing_event.event_type is ListingEventType.NEW
    prefix = "NEW · " if is_new else ""
    return f"🏠 {prefix}{label}{score}"


def _decision_sections(result: MonitoringResult, assessment) -> str:
    """Render one buyer-facing explanation for both match and review messages."""

    positives = _unique_reasons(assessment.positives if assessment is not None else [])
    cautions = list(assessment.cautions if assessment is not None else [])
    if result.filter_result.decision is FilterDecision.REVIEW:
        cautions.extend(
            _present_review_reason(reason) for reason in result.filter_result.reasons
        )
    cautions = _unique_reasons(cautions)
    sections: list[str] = []
    if positives:
        bullets = "\n".join(f"• {escape(reason)}" for reason in positives[:4])
        sections.append("WHY IT FITS\n" + bullets)
    if cautions:
        sections.append(
            "CHECK\n"
            + "\n".join(f"• {escape(_present_caution(reason))}" for reason in cautions[:4])
        )
    return "\n\n".join(sections)


def _unique_reasons(reasons) -> list[str]:
    unique: list[str] = []
    seen: set[str] = set()
    for reason in reasons:
        if not reason:
            continue
        display = reason.rstrip(".")
        normalized = display.casefold()
        if "outside krak" in normalized:
            normalized = "outside krakow"
        elif "parking" in normalized and "unknown" in normalized:
            normalized = "parking unknown"
        if normalized not in seen:
            seen.add(normalized)
            unique.append(display)
    return unique


def _present_caution(reason: str) -> str:
    if reason.startswith("Developer standard"):
        return "Interior finishing required"
    return reason


def _compact_market_context(context) -> str:
    """Keep comparison evidence readable without presenting it as valuation."""

    relation = "below" if context.delta_percent < 0 else "above"
    return "\n".join(
        [
            "📊 MARKET",
            f"{context.listing_price_per_m2:,.0f} PLN/m²",
            f"Area median: {context.benchmark_median_price_per_m2:,.0f} PLN/m²",
            f"≈ {abs(context.delta_percent):.1f}% {relation} known inventory",
            f"Evidence: {context.evidence_quality.value.title()}",
            context.caveat,
        ]
    )
    direction = "below" if context.delta_percent < 0 else "above"
    lines = [
        "MARKET",
        f"{context.listing_price_per_m2:,.0f} PLN/m² vs "
        f"{context.benchmark_median_price_per_m2:,.0f} PLN/m² median "
        f"({context.delta_percent:+.1f}%, {direction})",
        f"{escape(context.benchmark_scope_label)} · n={context.benchmark_sample_size} · "
        f"evidence {context.evidence_quality.value.lower()}",
        context.caveat,
    ]
    return "\n".join(lines)


def _condition_label(value: str) -> str:
    return {
        "developer_standard": "Developer standard",
        "fully_renovated": "Fully renovated",
        "needs_renovation": "Needs renovation",
    }.get(value, value.replace("_", " ").title())


def _listing_link(url: str) -> str:
    if len(url) > 512:
        return "Listing link omitted (long tracking URL)"
    return f'<a href="{escape(url, quote=True)}">🔎 View listing</a>'
