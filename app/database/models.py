"""SQLAlchemy ORM records for normalized listings and price history."""

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    """Declarative base for application-owned tables."""


class ListingRecord(Base):
    """Latest persisted observation of one source listing."""

    __tablename__ = "listings"
    __table_args__ = (
        UniqueConstraint("source", "source_listing_id", name="uq_listing_source_identity"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source: Mapped[str] = mapped_column(String(100), nullable=False)
    source_listing_id: Mapped[str] = mapped_column(String(255), nullable=False)
    transaction_type: Mapped[str] = mapped_column(String(20), nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    property_type: Mapped[str] = mapped_column(String(30), nullable=False)
    market_type: Mapped[str] = mapped_column(String(30), nullable=False)
    price_pln: Mapped[int] = mapped_column(Integer, nullable=False)
    area_m2: Mapped[float] = mapped_column(Float, nullable=False)
    rooms: Mapped[int] = mapped_column(Integer, nullable=False)

    city: Mapped[str] = mapped_column(String(255), nullable=False)
    district: Mapped[str | None] = mapped_column(String(255))
    neighbourhood: Mapped[str | None] = mapped_column(String(255))
    street: Mapped[str | None] = mapped_column(String(255))
    latitude: Mapped[float | None] = mapped_column(Float)
    longitude: Mapped[float | None] = mapped_column(Float)

    construction_year: Mapped[int | None] = mapped_column(Integer)
    condition: Mapped[str | None] = mapped_column(String(30))
    floor: Mapped[int | None] = mapped_column(Integer)
    total_floors: Mapped[int | None] = mapped_column(Integer)
    elevator: Mapped[bool | None] = mapped_column(Boolean)
    admin_fee_pln_month: Mapped[float | None] = mapped_column(Float)
    tram_meters: Mapped[int | None] = mapped_column(Integer)
    tram_minutes: Mapped[int | None] = mapped_column(Integer)
    rail_meters: Mapped[int | None] = mapped_column(Integer)
    rail_minutes: Mapped[int | None] = mapped_column(Integer)
    bus_meters: Mapped[int | None] = mapped_column(Integer)
    bus_minutes: Mapped[int | None] = mapped_column(Integer)
    ownership_type: Mapped[str | None] = mapped_column(String(40))
    building_condition: Mapped[str | None] = mapped_column(String(30))

    has_parking: Mapped[bool | None] = mapped_column(Boolean)
    parking_description: Mapped[str | None] = mapped_column(Text)
    has_garden: Mapped[bool | None] = mapped_column(Boolean)
    garden_area_m2: Mapped[float | None] = mapped_column(Float)
    has_balcony: Mapped[bool | None] = mapped_column(Boolean)
    has_terrace: Mapped[bool | None] = mapped_column(Boolean)

    description: Mapped[str | None] = mapped_column(Text)
    seller_type: Mapped[str | None] = mapped_column(String(30))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    opportunity_score: Mapped[int | None] = mapped_column(Integer)
    opportunity_tier: Mapped[str | None] = mapped_column(String(30))
    is_shortlisted: Mapped[bool | None] = mapped_column(Boolean)
    scoring_reasons: Mapped[str | None] = mapped_column(Text)
    scoring_cautions: Mapped[str | None] = mapped_column(Text)
    opportunity_scored_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    translated_title_tr: Mapped[str | None] = mapped_column(Text)
    translation_source_title: Mapped[str | None] = mapped_column(Text)
    translation_normalization_version: Mapped[int | None] = mapped_column(Integer)
    inventory_origin: Mapped[str] = mapped_column(String(20), nullable=False, default="MONITORED")

    price_history: Mapped[list[PriceHistoryRecord]] = relationship(
        back_populates="listing",
        cascade="all, delete-orphan",
        order_by="PriceHistoryRecord.changed_at",
    )


class PriceHistoryRecord(Base):
    """One actual price transition for a persisted listing."""

    __tablename__ = "price_history"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    listing_id: Mapped[int] = mapped_column(
        ForeignKey("listings.id", ondelete="CASCADE"), nullable=False, index=True
    )
    previous_price_pln: Mapped[int] = mapped_column(Integer, nullable=False)
    new_price_pln: Mapped[int] = mapped_column(Integer, nullable=False)
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    listing: Mapped[ListingRecord] = relationship(back_populates="price_history")


class BackfillReceipt(Base):
    """Atomic receipt for a successfully processed historical email."""

    __tablename__ = "backfill_receipts"
    message_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class RecommendationRecord(Base):
    """Delivered recommendations, independent of price history."""

    __tablename__ = "recommendations"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    listing_id: Mapped[int] = mapped_column(ForeignKey("listings.id"), index=True)
    recommended_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    score: Mapped[int] = mapped_column(Integer)
    price_pln: Mapped[int] = mapped_column(Integer)
    tier: Mapped[str] = mapped_column(String(30))
    features: Mapped[str] = mapped_column(Text)


class ListingIdentityAlias(Base):
    """Alternate source identity resolving to one canonical listing row."""

    __tablename__ = "listing_identity_aliases"
    __table_args__ = (
        UniqueConstraint("source", "alias_listing_id", name="uq_listing_identity_alias"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    listing_id: Mapped[int] = mapped_column(
        ForeignKey("listings.id", ondelete="CASCADE"), nullable=False, index=True
    )
    source: Mapped[str] = mapped_column(String(100), nullable=False)
    alias_listing_id: Mapped[str] = mapped_column(String(255), nullable=False)


class PropertyCluster(Base):
    """A conservative grouping of source records for one probable property."""

    __tablename__ = "property_clusters"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class PropertyClusterMember(Base):
    """Explainable membership without changing source-listing identity."""

    __tablename__ = "property_cluster_members"
    __table_args__ = (UniqueConstraint("listing_id", name="uq_property_cluster_listing"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    cluster_id: Mapped[int] = mapped_column(
        ForeignKey("property_clusters.id", ondelete="CASCADE"), nullable=False, index=True
    )
    listing_id: Mapped[int] = mapped_column(
        ForeignKey("listings.id", ondelete="CASCADE"), nullable=False, index=True
    )
    match_type: Mapped[str] = mapped_column(String(20), nullable=False)
    match_score: Mapped[int] = mapped_column(Integer, nullable=False)
    evidence_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class BuyerPropertyFollowup(Base):
    """Shared progress for one listing or confirmed physical-property cluster."""

    __tablename__ = "buyer_property_followups"
    __table_args__ = (
        UniqueConstraint("listing_id", name="uq_buyer_followup_listing"),
        UniqueConstraint("cluster_id", name="uq_buyer_followup_cluster"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # This is the representative when a confirmed cluster is present.
    listing_id: Mapped[int] = mapped_column(
        ForeignKey("listings.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # Cluster membership is derived and can be rebuilt; retain this context without
    # cascading away buyer history when a derived cluster is replaced.
    cluster_id: Mapped[int | None] = mapped_column(Integer, index=True)
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="NEW")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    contacted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    viewing_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    viewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    rejected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    favorite_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class BuyerPropertyNote(Base):
    """Append-only buyer-authored note; never translated or machine-processed."""

    __tablename__ = "buyer_property_notes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    followup_id: Mapped[int] = mapped_column(
        ForeignKey("buyer_property_followups.id", ondelete="CASCADE"), nullable=False, index=True
    )
    note: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class BuyerDecisionRecord(Base):
    """One personal choice per stable property follow-up and Telegram buyer."""

    __tablename__ = "buyer_decisions"
    __table_args__ = (
        UniqueConstraint("followup_id", "telegram_user_id", name="uq_buyer_decision_identity"),
        CheckConstraint("telegram_user_id > 0", name="ck_buyer_decision_user"),
        CheckConstraint(
            "decision IN ('INTERESTED', 'REJECTED', 'NEEDS_INFO')",
            name="ck_buyer_decision_value",
        ),
        Index("ix_buyer_decision_user_choice", "telegram_user_id", "decision", "followup_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    followup_id: Mapped[int] = mapped_column(
        ForeignKey("buyer_property_followups.id", ondelete="CASCADE"), nullable=False
    )
    telegram_user_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    decision: Mapped[str] = mapped_column(String(20), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class SharedBuyerMigration(Base):
    """Atomic receipt preventing legacy choices being assigned twice or reassigned."""

    __tablename__ = "shared_buyer_migration"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    primary_buyer_id: Mapped[int | None] = mapped_column(BigInteger)
    migrated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ManualListingEnrichment(Base):
    """Buyer-verified facts, kept separate from portal-imported listing facts."""

    __tablename__ = "manual_listing_enrichments"
    __table_args__ = (UniqueConstraint("listing_id", name="uq_manual_enrichment_listing"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    listing_id: Mapped[int] = mapped_column(
        ForeignKey("listings.id", ondelete="CASCADE"), nullable=False, index=True
    )
    parking_status: Mapped[str | None] = mapped_column(String(30))
    address: Mapped[str | None] = mapped_column(String(255))
    construction_year: Mapped[int | None] = mapped_column(Integer)
    condition: Mapped[str | None] = mapped_column(String(30))
    floor: Mapped[int | None] = mapped_column(Integer)
    elevator: Mapped[bool | None] = mapped_column(Boolean)
    balcony: Mapped[bool | None] = mapped_column(Boolean)
    terrace: Mapped[bool | None] = mapped_column(Boolean)
    garden: Mapped[bool | None] = mapped_column(Boolean)
    garden_legal_status: Mapped[str | None] = mapped_column(String(30))
    admin_fee_pln_month: Mapped[float | None] = mapped_column(Float)
    tram_meters: Mapped[int | None] = mapped_column(Integer)
    tram_minutes: Mapped[int | None] = mapped_column(Integer)
    rail_meters: Mapped[int | None] = mapped_column(Integer)
    rail_minutes: Mapped[int | None] = mapped_column(Integer)
    bus_meters: Mapped[int | None] = mapped_column(Integer)
    bus_minutes: Mapped[int | None] = mapped_column(Integer)
    ownership_type: Mapped[str | None] = mapped_column(String(40))
    building_condition: Mapped[str | None] = mapped_column(String(30))
    total_floors: Mapped[int | None] = mapped_column(Integer)
    notes: Mapped[str | None] = mapped_column(Text)
    verified_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class BuyerViewingEvaluation(Base):
    """Buyer-owned, structured impressions from an in-person viewing.

    This deliberately points at the existing physical follow-up identity rather
    than a source listing, so confirmed duplicate records share one evaluation.
    """

    __tablename__ = "buyer_viewing_evaluations"
    __table_args__ = (UniqueConstraint("followup_id", name="uq_buyer_viewing_followup"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    followup_id: Mapped[int] = mapped_column(
        ForeignKey("buyer_property_followups.id", ondelete="CASCADE"), nullable=False, index=True
    )
    overall_impression: Mapped[str | None] = mapped_column(String(20))
    condition_impression: Mapped[str | None] = mapped_column(String(20))
    location_impression: Mapped[str | None] = mapped_column(String(20))
    noise_level: Mapped[str | None] = mapped_column(String(20))
    natural_light: Mapped[str | None] = mapped_column(String(20))
    layout_quality: Mapped[str | None] = mapped_column(String(20))
    renovation_concern: Mapped[str | None] = mapped_column(String(20))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class NotificationOutboxRecord(Base):
    """Durable Telegram intent retained until confirmed delivery."""

    __tablename__ = "notification_outbox"
    __table_args__ = (UniqueConstraint("event_key", name="uq_notification_outbox_event_key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    listing_id: Mapped[int] = mapped_column(
        ForeignKey("listings.id", ondelete="CASCADE"), nullable=False, index=True
    )
    event_key: Mapped[str] = mapped_column(String(64), nullable=False)
    event_type: Mapped[str] = mapped_column(String(30), nullable=False)
    rendered_message: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="PENDING")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class TelegramControlState(Base):
    """Local checkpoint for the single Telegram long-polling control worker."""

    __tablename__ = "telegram_control_state"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    last_update_id: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
