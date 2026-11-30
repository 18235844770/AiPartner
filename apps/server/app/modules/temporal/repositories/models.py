import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.shared.database.base import Base
from app.shared.database.mixins import TimestampMixin, UUIDPrimaryKeyMixin
from app.shared.database.types import JSONB, UUID


class PersonaRoutine(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "persona_routines"
    __table_args__ = (
        ForeignKeyConstraint(
            ["companion_id"],
            ["companions.id"],
            name="fk_persona_routines_companion_id_companions",
            ondelete="CASCADE",
        ),
        UniqueConstraint("companion_id", name="uq_persona_routines_companion_id"),
        CheckConstraint("confidence >= 0 AND confidence <= 1", name="confidence_range"),
        CheckConstraint("version >= 1", name="version_positive"),
        CheckConstraint("char_length(timezone) > 0", name="timezone_nonempty"),
        Index("ix_persona_routines_companion", "companion_id"),
    )

    companion_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    timezone: Mapped[str] = mapped_column(String(64), nullable=False)
    baseline_profile: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    adapted_profile: Mapped[dict[str, object] | None] = mapped_column(JSONB, nullable=True)
    confidence: Mapped[Decimal] = mapped_column(Numeric(4, 3), nullable=False, default=Decimal("0.000"))
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default=text("1"))


class RoutineObservation(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "routine_observations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["companion_id"],
            ["companions.id"],
            name="fk_routine_observations_companion_id_companions",
            ondelete="CASCADE",
        ),
        UniqueConstraint("companion_id", "idempotency_key", name="uq_routine_observations_idempotent"),
        CheckConstraint("confidence >= 0 AND confidence <= 1", name="confidence_range"),
        CheckConstraint("char_length(time_segment) > 0", name="time_segment_nonempty"),
        CheckConstraint("char_length(event_type) > 0", name="event_type_nonempty"),
        CheckConstraint("char_length(source) > 0", name="source_nonempty"),
        CheckConstraint("char_length(idempotency_key) > 0", name="idempotency_key_nonempty"),
        Index("ix_routine_observations_companion_observed", "companion_id", "observed_at"),
    )

    companion_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    time_segment: Mapped[str] = mapped_column(String(32), nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    signal_weight: Mapped[Decimal] = mapped_column(Numeric(4, 3), nullable=False)
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    confidence: Mapped[Decimal] = mapped_column(Numeric(4, 3), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)


class RoutineAdaptation(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "routine_adaptations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["companion_id"],
            ["companions.id"],
            name="fk_routine_adaptations_companion_id_companions",
            ondelete="CASCADE",
        ),
        CheckConstraint("char_length(segment) > 0", name="segment_nonempty"),
        CheckConstraint("sample_count >= 0", name="sample_count_nonnegative"),
        Index("ix_routine_adaptations_companion_created", "companion_id", "created_at"),
    )

    companion_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    segment: Mapped[str] = mapped_column(String(32), nullable=False)
    previous_value: Mapped[Decimal] = mapped_column(Numeric(4, 3), nullable=False)
    new_value: Mapped[Decimal] = mapped_column(Numeric(4, 3), nullable=False)
    adaptation_reason: Mapped[str] = mapped_column(Text, nullable=False)
    sample_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())