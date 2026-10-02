"""Transient notification families; never property identity or cluster state."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select

from app.database.conversion import ensure_utc, listing_to_record, record_to_listing
from app.database.models import ListingRecord, NotificationOutboxRecord, PropertyClusterMember
from app.deduplication import POSSIBLE_DUPLICATE_GUARD_SCORE, MatchType, compare_listings
from app.deduplication.cross_source import completeness_score, normalize_text
from app.events import ListingEventType, detect_listing_event
from app.filters import FilterDecision, HardFilterEngine
from app.location_classification import BuyerLocationClass
from app.manual_enrichment import effective_listing
from app.models.property_listing import PropertyListing
from app.monitoring.market_benchmark import build_market_context_service
from app.monitoring.service import MonitoringResult
from app.scoring import BuyerAssessment, BuyerAssessmentService, OpportunityScorer
from app.telegram.policy import PRICE_DROP_MIN_PERCENT, PRICE_DROP_MIN_PLN, NotificationPolicyResult

FAMILY_WINDOW = timedelta(hours=24)
# Matches the existing 10-point recommendation resend convention (on a 0–100 scale).
FAMILY_SCORE_IMPROVEMENT = 10
FAMILY_SUPPRESSION_REASON = "suppressed_same_project_family"
_GENERIC_WORDS = {
    "apartament", "mieszkanie", "pokoje", "pokoj", "przestronne", "jasne",
    "nowoczesne", "nowe", "sprzedaz", "oferta", "krakow", "idealne",
    "rodziny", "blisko", "centrum", "duze", "komfortowe", "sloneczne",
    "garaz", "garazem", "garazowa", "balkon", "balkony", "taras", "ogrod",
    "ogrodek", "parking", "postojowe", "miejsce", "sypialnie", "sypialnia",
    "sypialniami", "pokojowe", "dom", "domy", "mieszkania", "apartamenty",
    "winda", "deweloperski", "nowoczesny", "spokojnej", "okolicy",
}
_TIER = {"STRONG_CANDIDATE": 2, "WORTH_REVIEWING": 1, "LOW_PRIORITY": 0}
_CONFIDENCE = {"HIGH": 2, "MEDIUM": 1, "LOW": 0}
_LOCATION = {
    BuyerLocationClass.KRAKOW: 3, BuyerLocationClass.NEAR_KRAKOW: 2,
    BuyerLocationClass.UNKNOWN: 1, BuyerLocationClass.OUTSIDE_TARGET_AREA: 0,
}


@dataclass(frozen=True)
class FamilyMember:
    database_id: int
    listing: PropertyListing
    assessment: BuyerAssessment | None
    cluster_id: int | None = None


def same_notification_family(a: FamilyMember, b: FamilyMember) -> bool:
    """Require the existing strongest same-source POSSIBLE evidence plus safeguards."""

    first, second = a.listing, b.listing
    if (
        a.database_id == b.database_id
        or first.source != second.source
        or (a.cluster_id is not None and a.cluster_id == b.cluster_id)
        or first.transaction_type != second.transaction_type
        or first.market_type != second.market_type
    ):
        return False
    # Generic titles or city-only location lines do not establish project context.
    tokens = {
        token for token in normalize_text(first.title).split()
        if len(token) >= 4 and not token.isdigit() and token not in _GENERIC_WORDS
    }
    location = (first.description or "").split("\n", 1)[0]
    components = [normalize_text(part) for part in location.split(",") if part.strip()]
    city = normalize_text(first.city)
    city_position = components.index(city) if city in components else 0
    if (
        len(tokens) < 3 or len(set(components)) < 3
        or not any(component != city for component in components[:city_position])
    ):
        return False
    for field in ("elevator", "condition", "neighbourhood", "garden_legal_status"):
        one, two = getattr(first, field), getattr(second, field)
        if one not in (None, "unknown") and two not in (None, "unknown") and one != two:
            return False
    # Different known garden sizes are distinct buyer choices, not redundant units.
    if (
        first.garden_area_m2 is not None and second.garden_area_m2 is not None
        and first.garden_area_m2 != second.garden_area_m2
    ):
        return False
    match = compare_listings(first, second)
    return match.match_type is MatchType.POSSIBLE and match.score >= POSSIBLE_DUPLICATE_GUARD_SCORE


def notification_families(members: list[FamilyMember]) -> list[list[FamilyMember]]:
    """Deterministic complete-link groups: a bridge never joins incompatible units."""

    buckets = defaultdict(list)
    for member in members:
        buckets[(member.listing.source, normalize_text(member.listing.title))].append(member)
    groups = []
    for bucket in buckets.values():
        local = []
        for member in sorted(bucket, key=lambda item: item.database_id):
            matches = [group for group in local if all(
                same_notification_family(member, peer) for peer in group
            )]
            if len(matches) == 1:
                matches[0].append(member)
            else:
                local.append([member])
        groups.extend(group for group in local if len(group) > 1)
    return sorted(groups, key=lambda group: group[0].database_id)


def representative_key(member: FamilyMember) -> tuple:
    """Delivery ordering only; no changes to either score system."""

    assessment, listing = member.assessment, member.listing
    return (
        -_TIER[assessment.recommendation_class] if assessment else 1,
        -assessment.ranking_score if assessment else 0,
        -_CONFIDENCE[assessment.confidence] if assessment else 0,
        -completeness_score(listing),
        -(listing.has_parking is True),
        -_LOCATION[assessment.location_class] if assessment else 0,
        -sum(getattr(listing, field) is True for field in (
            "has_garden", "has_terrace", "has_balcony"
        )),
        listing.price_per_m2_pln, listing.price_pln,
        member.database_id, listing.source_listing_id,
    )


def materially_better(candidate: FamilyMember, previous: FamilyMember) -> bool:
    """Compare current effective inventory usefulness, not guessed delivery-time scores."""

    current, prior = candidate.assessment, previous.assessment
    if current is None:
        return False
    if prior is None:
        return True  # A previously useful listing now rejected cannot hide a valid one.
    if _TIER[current.recommendation_class] > _TIER[prior.recommendation_class]:
        return True
    if _TIER[current.recommendation_class] < _TIER[prior.recommendation_class]:
        return False
    supported = (
        current.ranking_score >= prior.ranking_score
        and _CONFIDENCE[current.confidence] >= _CONFIDENCE[prior.confidence]
    )
    if not supported:
        return False
    if current.ranking_score >= prior.ranking_score + FAMILY_SCORE_IMPROVEMENT:
        return True
    listing, peer = candidate.listing, previous.listing
    if listing.has_parking is True and peer.has_parking is None:
        return True
    if any(getattr(listing, field) is True and getattr(peer, field) is None for field in (
        "has_garden", "has_balcony", "has_terrace", "elevator"
    )):
        return True
    required = max(PRICE_DROP_MIN_PLN, Decimal(peer.price_pln) * PRICE_DROP_MIN_PERCENT)
    return (
        Decimal(peer.price_pln - listing.price_pln) >= required
        and Decimal(listing.price_pln) * Decimal(str(peer.area_m2))
        < Decimal(peer.price_pln) * Decimal(str(listing.area_m2))
    )


class NotificationFamilyService:
    """SELECT-only inventory/delivery access plus ephemeral successful batch deliveries."""

    def __init__(self, repository, profile, *, now: datetime | None = None, incoming=()):
        self.repository = repository
        self.now = ensure_utc(now or datetime.now(UTC))
        self.members = {}
        self.results = {}
        self.seen_at = {}
        filters = HardFilterEngine(profile)
        scorer = OpportunityScorer(profile)
        assessor = BuyerAssessmentService(profile)
        market = build_market_context_service(repository, now=self.now)
        with repository.session_factory() as session:
            records = session.scalars(select(ListingRecord).order_by(ListingRecord.id)).all()
            memberships = dict(session.execute(select(
                PropertyClusterMember.listing_id, PropertyClusterMember.cluster_id
            )).all())
            sources = defaultdict(set)
            for record in records:
                if record.id in memberships:
                    sources[memberships[record.id]].add(record.source)
            for record in records:
                self.seen_at[record.id] = ensure_utc(record.last_seen_at)
                listing = effective_listing(session, record, record_to_listing(record))
                filtered = filters.evaluate(listing)
                assessment = None
                opportunity = context = None
                if filtered.decision is not FilterDecision.REJECT:
                    opportunity = scorer.score(listing, filtered)
                    context = market.evaluate(listing, listing_id=record.id)
                    assessment = assessor.assess(listing, filtered, opportunity, context)
                self.members[record.id] = FamilyMember(
                    record.id, listing, assessment, memberships.get(record.id)
                )
                self.results[record.id] = MonitoringResult(
                    listing, filtered, detect_listing_event(listing), False, None,
                    opportunity, cross_source_duplicate=len(
                        sources.get(memberships.get(record.id), set())
                    ) > 1, market_context=context,
                )
            self.identity_ids = {
                (member.listing.source, member.listing.source_listing_id): member.database_id
                for member in self.members.values()
            }
            for result in sorted(incoming, key=lambda item: (
                item.listing.source, item.listing.source_listing_id
            )):
                # Model the same persisted fields as production, then overlay manual facts.
                # Otherwise source facts not stored in ListingRecord can look like new
                # improvements solely because a prior delivery lost them in conversion.
                listing = record_to_listing(listing_to_record(
                    result.listing, first_seen_at=self.now, last_seen_at=self.now
                ))
                record = repository._find_record(session, listing.source, listing.source_listing_id)
                database_id = record.id if record else -len(self.identity_ids) - 1
                if record:
                    listing = effective_listing(session, record, listing)
                filtered = filters.evaluate(listing)
                assessment = None
                if filtered.decision is not FilterDecision.REJECT:
                    opportunity = scorer.score(listing, filtered)
                    assessment = assessor.assess(
                        listing, filtered, opportunity,
                        result.market_context or market.evaluate(listing, listing_id=database_id),
                    )
                self.members[database_id] = FamilyMember(
                    database_id, listing, assessment, memberships.get(database_id)
                )
                identity = (result.listing.source, result.listing.source_listing_id)
                self.identity_ids[identity] = database_id
            deliveries = session.execute(select(
                NotificationOutboxRecord.listing_id, NotificationOutboxRecord.delivered_at
            ).where(
                NotificationOutboxRecord.status == "DELIVERED",
                NotificationOutboxRecord.event_type.in_([
                    ListingEventType.NEW.value, ListingEventType.PRICE_DROP.value
                ]),
                NotificationOutboxRecord.delivered_at > self.now - FAMILY_WINDOW,
                NotificationOutboxRecord.delivered_at <= self.now,
            )).all()
        self.families = notification_families(list(self.members.values()))
        self.family_by_id = {
            member.database_id: family for family in self.families for member in family
        }
        self.recent = {listing_id for listing_id, _ in deliveries}

    def member_for_result(self, result: MonitoringResult) -> FamilyMember:
        identity = (result.listing.source, result.listing.source_listing_id)
        database_id = self.identity_ids.get(identity)
        if database_id is None:
            with self.repository.session_factory() as session:
                record = self.repository._find_record(session, *identity)
                if record is None:
                    raise LookupError("Notification family requires a persisted identity.")
                database_id = record.id
        return self.members[database_id]

    def evaluate(self, member: FamilyMember) -> NotificationPolicyResult:
        family = self.family_by_id.get(member.database_id, [])
        recent = sorted((peer for peer in family if (
            peer.database_id != member.database_id and peer.database_id in self.recent
        )), key=representative_key)
        for peer in recent:
            if not materially_better(member, peer):
                identity = (
                    f"DB{peer.database_id}" if peer.database_id > 0
                    else f"{peer.listing.source}:{peer.listing.source_listing_id} (simulated)"
                )
                return NotificationPolicyResult(False, (
                    f"{FAMILY_SUPPRESSION_REASON}; recent_family_representative={identity}; "
                    f"family_size={len(family)}; window_hours=24"
                ))
        return NotificationPolicyResult(True, None)

    def record_success(self, member: FamilyMember) -> None:
        """Call only after durable delivery success; never records a failed send."""

        self.recent.add(member.database_id)
