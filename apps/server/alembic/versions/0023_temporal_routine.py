"""Temporal routine tables, memory anchors, and account erasure cascade."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0023_temporal_routine"
down_revision = "0022_account_erasure"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "persona_routines",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("companion_id", sa.UUID(), nullable=False),
        sa.Column("timezone", sa.String(length=64), nullable=False),
        sa.Column("baseline_profile", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("adapted_profile", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("confidence", sa.Numeric(precision=4, scale=3), nullable=False, server_default="0.000"),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("confidence >= 0 AND confidence <= 1", name="confidence_range"),
        sa.CheckConstraint("version >= 1", name="version_positive"),
        sa.CheckConstraint("char_length(timezone) > 0", name="timezone_nonempty"),
        sa.ForeignKeyConstraint(
            ["companion_id"],
            ["companions.id"],
            name="fk_persona_routines_companion_id_companions",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("companion_id", name="uq_persona_routines_companion_id"),
    )
    op.create_index("ix_persona_routines_companion", "persona_routines", ["companion_id"])

    op.create_table(
        "routine_observations",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("companion_id", sa.UUID(), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("time_segment", sa.String(length=32), nullable=False),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("signal_weight", sa.Numeric(precision=4, scale=3), nullable=False),
        sa.Column("source", sa.String(length=32), nullable=False),
        sa.Column("confidence", sa.Numeric(precision=4, scale=3), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.CheckConstraint("confidence >= 0 AND confidence <= 1", name="confidence_range"),
        sa.CheckConstraint("char_length(time_segment) > 0", name="time_segment_nonempty"),
        sa.CheckConstraint("char_length(event_type) > 0", name="event_type_nonempty"),
        sa.CheckConstraint("char_length(source) > 0", name="source_nonempty"),
        sa.CheckConstraint("char_length(idempotency_key) > 0", name="idempotency_key_nonempty"),
        sa.ForeignKeyConstraint(
            ["companion_id"],
            ["companions.id"],
            name="fk_routine_observations_companion_id_companions",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("companion_id", "idempotency_key", name="uq_routine_observations_idempotent"),
    )
    op.create_index("ix_routine_observations_companion_observed", "routine_observations", ["companion_id", "observed_at"])

    op.create_table(
        "routine_adaptations",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("companion_id", sa.UUID(), nullable=False),
        sa.Column("segment", sa.String(length=32), nullable=False),
        sa.Column("previous_value", sa.Numeric(precision=4, scale=3), nullable=False),
        sa.Column("new_value", sa.Numeric(precision=4, scale=3), nullable=False),
        sa.Column("adaptation_reason", sa.Text(), nullable=False),
        sa.Column("sample_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("char_length(segment) > 0", name="segment_nonempty"),
        sa.CheckConstraint("sample_count >= 0", name="sample_count_nonnegative"),
        sa.ForeignKeyConstraint(
            ["companion_id"],
            ["companions.id"],
            name="fk_routine_adaptations_companion_id_companions",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_routine_adaptations_companion_created", "routine_adaptations", ["companion_id", "created_at"])

    op.add_column("memories", sa.Column("event_time", sa.DateTime(timezone=True), nullable=True))
    op.add_column("memories", sa.Column("reference_time", sa.DateTime(timezone=True), nullable=True))

    op.execute("DROP FUNCTION IF EXISTS erase_companion_account(uuid)")
    op.execute("""
        CREATE FUNCTION erase_companion_account(account_id uuid) RETURNS void
        LANGUAGE plpgsql AS $$
        DECLARE
            companion_ids uuid[];
            thread_ids uuid[];
            memory_ids uuid[];
        BEGIN
            PERFORM id FROM users WHERE id = account_id AND status = 'deleting' FOR UPDATE;
            IF NOT FOUND THEN
                RETURN;
            END IF;

            SELECT ARRAY(SELECT id FROM companions WHERE owner_user_id = account_id) INTO companion_ids;
            SELECT ARRAY(SELECT id FROM conversations WHERE user_id = account_id) INTO thread_ids;
            SELECT ARRAY(SELECT id FROM memories WHERE companion_id = ANY(companion_ids)) INTO memory_ids;

            DELETE FROM model_call_logs WHERE companion_id = ANY(companion_ids) OR conversation_id = ANY(thread_ids)
                OR background_task_id IN (SELECT id FROM background_tasks WHERE companion_id = ANY(companion_ids))
                OR dialogue_decision_id IN (SELECT id FROM dialogue_decisions WHERE companion_id = ANY(companion_ids));
            DELETE FROM background_tasks WHERE companion_id = ANY(companion_ids);
            DELETE FROM audio_assets WHERE companion_id = ANY(companion_ids);
            DELETE FROM audio_tasks WHERE companion_id = ANY(companion_ids);
            DELETE FROM companion_voice_presets WHERE companion_id = ANY(companion_ids);
            DELETE FROM companion_voice_profiles WHERE companion_id = ANY(companion_ids);
            DELETE FROM routine_observations WHERE companion_id = ANY(companion_ids);
            DELETE FROM routine_adaptations WHERE companion_id = ANY(companion_ids);
            DELETE FROM persona_routines WHERE companion_id = ANY(companion_ids);
            DELETE FROM state_events WHERE companion_id = ANY(companion_ids);
            DELETE FROM companion_states WHERE companion_id = ANY(companion_ids);
            DELETE FROM attention_topic_memories WHERE companion_id = ANY(companion_ids);
            DELETE FROM working_memories WHERE companion_id = ANY(companion_ids);
            DELETE FROM attention_topics WHERE companion_id = ANY(companion_ids);
            DELETE FROM memory_sources WHERE memory_id = ANY(memory_ids) OR source_memory_id = ANY(memory_ids)
                OR message_id IN (SELECT id FROM messages WHERE conversation_id = ANY(thread_ids));
            DELETE FROM memory_relations WHERE source_memory_id = ANY(memory_ids) OR target_memory_id = ANY(memory_ids);
            DELETE FROM memory_embeddings WHERE memory_version_id IN (
                SELECT id FROM memory_versions WHERE memory_id = ANY(memory_ids)
            );
            DELETE FROM memory_versions WHERE memory_id = ANY(memory_ids);
            DELETE FROM memories WHERE id = ANY(memory_ids);
            DELETE FROM persona_versions WHERE persona_profile_id IN (
                SELECT id FROM persona_profiles WHERE companion_id = ANY(companion_ids)
            );
            DELETE FROM persona_profiles WHERE companion_id = ANY(companion_ids);
            DELETE FROM dialogue_decisions WHERE companion_id = ANY(companion_ids);
            DELETE FROM messages WHERE conversation_id = ANY(thread_ids);
            DELETE FROM conversations WHERE id = ANY(thread_ids);
            DELETE FROM companions WHERE id = ANY(companion_ids);
            DELETE FROM users WHERE id = account_id;
        END;
        $$;
    """)


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS erase_companion_account(uuid)")
    op.execute("""
        CREATE FUNCTION erase_companion_account(account_id uuid) RETURNS void
        LANGUAGE plpgsql AS $$
        DECLARE
            companion_ids uuid[];
            thread_ids uuid[];
            memory_ids uuid[];
        BEGIN
            PERFORM id FROM users WHERE id = account_id AND status = 'deleting' FOR UPDATE;
            IF NOT FOUND THEN
                RETURN;
            END IF;

            SELECT ARRAY(SELECT id FROM companions WHERE owner_user_id = account_id) INTO companion_ids;
            SELECT ARRAY(SELECT id FROM conversations WHERE user_id = account_id) INTO thread_ids;
            SELECT ARRAY(SELECT id FROM memories WHERE companion_id = ANY(companion_ids)) INTO memory_ids;

            DELETE FROM model_call_logs WHERE companion_id = ANY(companion_ids) OR conversation_id = ANY(thread_ids)
                OR background_task_id IN (SELECT id FROM background_tasks WHERE companion_id = ANY(companion_ids))
                OR dialogue_decision_id IN (SELECT id FROM dialogue_decisions WHERE companion_id = ANY(companion_ids));
            DELETE FROM background_tasks WHERE companion_id = ANY(companion_ids);
            DELETE FROM audio_assets WHERE companion_id = ANY(companion_ids);
            DELETE FROM audio_tasks WHERE companion_id = ANY(companion_ids);
            DELETE FROM companion_voice_presets WHERE companion_id = ANY(companion_ids);
            DELETE FROM companion_voice_profiles WHERE companion_id = ANY(companion_ids);
            DELETE FROM state_events WHERE companion_id = ANY(companion_ids);
            DELETE FROM companion_states WHERE companion_id = ANY(companion_ids);
            DELETE FROM attention_topic_memories WHERE companion_id = ANY(companion_ids);
            DELETE FROM working_memories WHERE companion_id = ANY(companion_ids);
            DELETE FROM attention_topics WHERE companion_id = ANY(companion_ids);
            DELETE FROM memory_sources WHERE memory_id = ANY(memory_ids) OR source_memory_id = ANY(memory_ids)
                OR message_id IN (SELECT id FROM messages WHERE conversation_id = ANY(thread_ids));
            DELETE FROM memory_relations WHERE source_memory_id = ANY(memory_ids) OR target_memory_id = ANY(memory_ids);
            DELETE FROM memory_embeddings WHERE memory_version_id IN (
                SELECT id FROM memory_versions WHERE memory_id = ANY(memory_ids)
            );
            DELETE FROM memory_versions WHERE memory_id = ANY(memory_ids);
            DELETE FROM memories WHERE id = ANY(memory_ids);
            DELETE FROM persona_versions WHERE persona_profile_id IN (
                SELECT id FROM persona_profiles WHERE companion_id = ANY(companion_ids)
            );
            DELETE FROM persona_profiles WHERE companion_id = ANY(companion_ids);
            DELETE FROM dialogue_decisions WHERE companion_id = ANY(companion_ids);
            DELETE FROM messages WHERE conversation_id = ANY(thread_ids);
            DELETE FROM conversations WHERE id = ANY(thread_ids);
            DELETE FROM companions WHERE id = ANY(companion_ids);
            DELETE FROM users WHERE id = account_id;
        END;
        $$;
    """)
    op.drop_column("memories", "reference_time")
    op.drop_column("memories", "event_time")
    op.drop_index("ix_routine_adaptations_companion_created", table_name="routine_adaptations")
    op.drop_table("routine_adaptations")
    op.drop_index("ix_routine_observations_companion_observed", table_name="routine_observations")
    op.drop_table("routine_observations")
    op.drop_index("ix_persona_routines_companion", table_name="persona_routines")
    op.drop_table("persona_routines")