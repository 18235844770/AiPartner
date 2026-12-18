import uuid
from datetime import datetime
from decimal import Decimal

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.modules.model_adapter.domain.embedding import EMBEDDING_DIMENSIONS
from app.modules.memory.domain.enums import (
    AttentionOrigin,
    AttentionStatus,
    EmbeddingStatus,
    MemoryChangeType,
    MemoryOrigin,
    MemoryRelationType,
    MemorySourceRole,
    MemorySourceType,
    MemoryStatus,
    MemoryType,
)
from app.shared.database.base import Base
from app.shared.database.mixins import TimestampMixin, UUIDPrimaryKeyMixin
from app.shared.database.types import JSONB, UUID


def _in_list(column: str, values: type) -> str:
    quoted = ", ".join(f"'{item.value}'" for item in values)
    return f"{column} IN ({quoted})"


class Memory(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "memories"
    __table_args__ = (
        ForeignKeyConstraint(
            ["companion_id"],
            ["companions.id"],
            name="fk_memories_companion_id_companions",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["id", "current_version_id"],
            ["memory_versions.memory_id", "memory_versions.id"],
            name="fk_memories_current_version",
            deferrable=True,
            initially="DEFERRED",
        ),
        CheckConstraint(_in_list("memory_type", MemoryType), name="memory_type"),
        CheckConstraint(_in_list("status", MemoryStatus), name="status"),
        CheckConstraint(_in_list("memory_origin", MemoryOrigin), name="memory_origin"),
        CheckConstraint("char_length(memory_category) > 0", name="category_nonempty"),
        CheckConstraint("importance BETWEEN 0 AND 100", name="importance_range"),
        CheckConstraint("confidence BETWEEN 0 AND 1", name="confidence_range"),
        CheckConstraint("stability BETWEEN 0 AND 1", name="stability_range"),
        CheckConstraint("relevance BETWEEN 0 AND 1", name="relevance_range"),
        CheckConstraint("access_count >= 0", name="access_count_nonnegative"),
        CheckConstraint(
            "valid_until IS NULL OR valid_from IS NULL OR valid_until >= valid_from",
            name="valid_range",
        ),
        CheckConstraint(
            "(status = 'archived' AND archived_at IS NOT NULL) OR (status <> 'archived' AND archived_at IS NULL)",
            name="archive_consistency",
        ),
        Index("ix_memories_companion_status", "companion_id", "status"),
        Index("ix_memories_companion_type_status", "companion_id", "memory_type", "status"),
        Index("ix_memories_companion_category", "companion_id", "memory_category"),
        Index("ix_memories_companion_importance", "companion_id", "importance"),
        Index("ix_memories_companion_updated_at", "companion_id", "updated_at"),
        UniqueConstraint("companion_id", "id", name="uq_memories_companion_id"),
    )

    companion_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    current_version_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    memory_type: Mapped[str] = mapped_column(String(16), nullable=False)
    memory_category: Mapped[str] = mapped_column(String(32), nullable=False)
    subject: Mapped[str | None] = mapped_column(String(128), nullable=True)
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=MemoryStatus.CANDIDATE.value,
        server_default=text("'candidate'"),
    )
    importance: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=50, server_default=text("50"))
    confidence: Mapped[Decimal] = mapped_column(
        Numeric(4, 3),
        nullable=False,
        default=Decimal("0.500"),
        server_default=text("0.500"),
    )
    stability: Mapped[Decimal] = mapped_column(
        Numeric(4, 3),
        nullable=False,
        default=Decimal("0.500"),
        server_default=text("0.500"),
    )
    relevance: Mapped[Decimal] = mapped_column(
        Numeric(4, 3),
        nullable=False,
        default=Decimal("0.500"),
        server_default=text("0.500"),
    )
    memory_origin: Mapped[str] = mapped_column(String(16), nullable=False)
    is_inference: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))
    valid_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    valid_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    event_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reference_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_accessed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    access_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class MemoryVersion(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "memory_versions"
    __table_args__ = (
        UniqueConstraint("memory_id", "id", name="uq_memory_versions_memory_id"),
        UniqueConstraint("memory_id", "version_number", name="uq_memory_versions_memory_version"),
        ForeignKeyConstraint(
            ["memory_id"],
            ["memories.id"],
            name="fk_memory_versions_memory_id_memories",
            ondelete="RESTRICT",
        ),
        CheckConstraint(_in_list("change_type", MemoryChangeType), name="change_type"),
        CheckConstraint("version_number >= 1", name="version_number_positive"),
        CheckConstraint("char_length(content) > 0", name="content_nonempty"),
        CheckConstraint("char_length(change_reason) > 0", name="change_reason_nonempty"),
        CheckConstraint("confidence_snapshot BETWEEN 0 AND 1", name="confidence_snapshot_range"),
    )

    memory_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    structured_content: Mapped[dict[str, object]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    change_type: Mapped[str] = mapped_column(String(16), nullable=False)
    change_reason: Mapped[str] = mapped_column(Text, nullable=False)
    confidence_snapshot: Mapped[Decimal] = mapped_column(Numeric(4, 3), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class MemorySource(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "memory_sources"
    __table_args__ = (
        ForeignKeyConstraint(
            ["memory_id"],
            ["memories.id"],
            name="fk_memory_sources_memory_id_memories",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["message_id"],
            ["messages.id"],
            name="fk_memory_sources_message_id_messages",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["source_memory_id"],
            ["memories.id"],
            name="fk_memory_sources_source_memory_id_memories",
            ondelete="RESTRICT",
        ),
        CheckConstraint(_in_list("source_type", MemorySourceType), name="source_type"),
        CheckConstraint(_in_list("source_role", MemorySourceRole), name="source_role"),
        CheckConstraint(
            "("
            "source_type = 'message' AND message_id IS NOT NULL AND source_memory_id IS NULL"
            ") OR ("
            "source_type = 'memory' AND source_memory_id IS NOT NULL AND message_id IS NULL"
            ") OR ("
            "source_type = 'system' AND message_id IS NULL AND source_memory_id IS NULL"
            ")",
            name="source_shape",
        ),
        CheckConstraint(
            "relevance_score IS NULL OR relevance_score BETWEEN 0 AND 1",
            name="relevance_score_range",
        ),
    )

    memory_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    message_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    source_memory_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    source_type: Mapped[str] = mapped_column(String(16), nullable=False)
    source_role: Mapped[str] = mapped_column(String(16), nullable=False)
    relevance_score: Mapped[Decimal | None] = mapped_column(Numeric(4, 3), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class MemoryRelation(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "memory_relations"
    __table_args__ = (
        UniqueConstraint(
            "source_memory_id",
            "target_memory_id",
            "relation_type",
            name="uq_memory_relations_endpoints_type",
        ),
        ForeignKeyConstraint(
            ["source_memory_id"],
            ["memories.id"],
            name="fk_memory_relations_source_memory_id_memories",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["target_memory_id"],
            ["memories.id"],
            name="fk_memory_relations_target_memory_id_memories",
            ondelete="RESTRICT",
        ),
        CheckConstraint(_in_list("relation_type", MemoryRelationType), name="relation_type"),
        CheckConstraint("source_memory_id <> target_memory_id", name="distinct_endpoints"),
        CheckConstraint("strength BETWEEN 0 AND 1", name="strength_range"),
    )

    source_memory_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    target_memory_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    relation_type: Mapped[str] = mapped_column(String(24), nullable=False)
    strength: Mapped[Decimal] = mapped_column(Numeric(4, 3), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)


class MemoryEmbedding(UUIDPrimaryKeyMixin, Base):
    """本地 BGE-M3 向量，维度 1024。不同模型的向量不能混在一起比较。"""

    __tablename__ = "memory_embeddings"
    __table_args__ = (
        UniqueConstraint(
            "memory_version_id",
            "embedding_model",
            name="uq_memory_embeddings_version_model",
        ),
        ForeignKeyConstraint(
            ["memory_version_id"],
            ["memory_versions.id"],
            name="fk_memory_embeddings_memory_version_id_memory_versions",
            ondelete="RESTRICT",
        ),
        CheckConstraint(_in_list("status", EmbeddingStatus), name="status"),
        CheckConstraint("char_length(embedding_model) > 0", name="model_nonempty"),
        CheckConstraint("char_length(content_hash) > 0", name="content_hash_nonempty"),
        CheckConstraint(
            "(status = 'completed' AND embedding IS NOT NULL) OR (status <> 'completed')",
            name="completed_has_embedding",
        ),
    )

    memory_version_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    embedding_model: Mapped[str] = mapped_column(String(64), nullable=False)
    embedding: Mapped[list[float] | None] = mapped_column(Vector(EMBEDDING_DIMENSIONS), nullable=True)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=EmbeddingStatus.PENDING.value,
        server_default=text("'pending'"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class AttentionTopic(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "attention_topics"
    __table_args__ = (
        UniqueConstraint("companion_id", "id", name="uq_attention_topics_companion_id"),
        ForeignKeyConstraint(
            ["companion_id"],
            ["companions.id"],
            name="fk_attention_topics_companion_id_companions",
            ondelete="RESTRICT",
        ),
        CheckConstraint(_in_list("origin_type", AttentionOrigin), name="origin_type"),
        CheckConstraint(_in_list("status", AttentionStatus), name="status"),
        CheckConstraint("char_length(title) > 0", name="title_nonempty"),
        CheckConstraint("interest_score BETWEEN 0 AND 1", name="interest_score_range"),
        Index("ix_attention_topics_companion_status", "companion_id", "status"),
        Index("ix_attention_topics_status_review", "status", "next_review_at"),
    )

    companion_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    title: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    origin_type: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=AttentionStatus.ACTIVE.value,
        server_default=text("'active'"),
    )
    interest_score: Mapped[Decimal] = mapped_column(
        Numeric(4, 3),
        nullable=False,
        default=Decimal("0.500"),
        server_default=text("0.500"),
    )
    last_discussed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    next_review_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class WorkingMemory(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "working_memories"
    __table_args__ = (
        UniqueConstraint("conversation_id", name="uq_working_memories_conversation_id"),
        ForeignKeyConstraint(
            ["companion_id", "conversation_id"],
            ["conversations.companion_id", "conversations.id"],
            name="fk_working_memories_conversation_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["companion_id", "attention_topic_id"],
            ["attention_topics.companion_id", "attention_topics.id"],
            name="fk_working_memories_attention_topic_scope",
            ondelete="RESTRICT",
        ),
        CheckConstraint("version >= 1", name="version_positive"),
        CheckConstraint("jsonb_typeof(open_threads) = 'array'", name="open_threads_array"),
        Index("ix_working_memories_companion_id", "companion_id"),
    )

    companion_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    conversation_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    current_topic: Mapped[str | None] = mapped_column(String(128), nullable=True)
    attention_topic_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    topic_states: Mapped[list[dict[str, object]]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb"),
    )
    open_threads: Mapped[list[dict[str, object]]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=text("'[]'::jsonb"),
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default=text("1"))


class AttentionTopicMemory(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "attention_topic_memories"
    __table_args__ = (
        UniqueConstraint("topic_id", "memory_id", name="uq_attention_topic_memories_topic_memory"),
        ForeignKeyConstraint(
            ["companion_id", "topic_id"],
            ["attention_topics.companion_id", "attention_topics.id"],
            name="fk_attention_topic_memories_topic_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["companion_id", "memory_id"],
            ["memories.companion_id", "memories.id"],
            name="fk_attention_topic_memories_memory_scope",
            ondelete="RESTRICT",
        ),
    )

    companion_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    topic_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    memory_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class MemoryMaintenanceProgress(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "memory_maintenance_progress"
    __table_args__ = (
        UniqueConstraint("conversation_id", name="uq_memory_maintenance_progress_conversation"),
        ForeignKeyConstraint(
            ["user_id", "companion_id", "conversation_id"],
            ["conversations.user_id", "conversations.companion_id", "conversations.id"],
            name="fk_memory_maintenance_progress_conversation_scope",
            ondelete="RESTRICT",
        ),
        CheckConstraint("last_processed_user_sequence >= 0", name="last_processed_user_sequence_nonneg"),
        CheckConstraint("last_summarized_visible_sequence >= 0", name="last_summarized_visible_sequence_nonneg"),
        CheckConstraint("version >= 1", name="version_positive"),
        Index("ix_memory_maintenance_progress_next_run", "next_run_at"),
        Index("ix_memory_maintenance_progress_companion", "companion_id"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    companion_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    conversation_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    last_processed_user_sequence: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    last_summarized_visible_sequence: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    pending_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    pending_last_activity_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_marked_message_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    active_batch_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    active_batch_claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    urgent: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default=text("1"))
