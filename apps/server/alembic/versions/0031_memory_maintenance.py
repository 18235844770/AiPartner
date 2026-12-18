"""Add memory maintenance progress and batch task enums."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0031_memory_maintenance"
down_revision = "0030_working_topic_states"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "memory_maintenance_progress",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("companion_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("conversation_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("last_processed_user_sequence", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
        sa.Column("last_summarized_visible_sequence", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
        sa.Column("pending_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("pending_last_activity_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_marked_message_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("active_batch_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("active_batch_claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("urgent", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id", "companion_id", "conversation_id"],
            ["conversations.user_id", "conversations.companion_id", "conversations.id"],
            name="fk_memory_maintenance_progress_conversation_scope",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_memory_maintenance_progress"),
        sa.UniqueConstraint("conversation_id", name="uq_memory_maintenance_progress_conversation"),
        sa.CheckConstraint("last_processed_user_sequence >= 0", name="ck_memory_maintenance_progress_last_processed_user_sequence_nonneg"),
        sa.CheckConstraint("last_summarized_visible_sequence >= 0", name="ck_memory_maintenance_progress_last_summarized_visible_sequence_nonneg"),
        sa.CheckConstraint("version >= 1", name="ck_memory_maintenance_progress_version_positive"),
    )
    op.create_index(
        "ix_memory_maintenance_progress_next_run",
        "memory_maintenance_progress",
        ["next_run_at"],
    )
    op.create_index(
        "ix_memory_maintenance_progress_companion",
        "memory_maintenance_progress",
        ["companion_id"],
    )

    op.drop_constraint("ck_background_tasks_task_type", "background_tasks", type_="check")
    op.create_check_constraint(
        "ck_background_tasks_task_type",
        "background_tasks",
        "task_type IN ('memory_extract', 'memory_evaluate', 'memory_embedding', 'memory_relation', "
        "'memory_summarize', 'memory_maintenance', 'state_maintenance', 'proactive_check')",
    )
    op.drop_constraint("ck_model_call_logs_usage_task", "model_call_logs", type_="check")
    op.create_check_constraint(
        "ck_model_call_logs_usage_task",
        "model_call_logs",
        "usage_task IS NULL OR usage_task IN ("
        "'conversation_decision', 'conversation_response', 'memory_extraction', 'memory_evaluation', "
        "'memory_relation', 'memory_summary', 'memory_maintenance', 'proactive_decision', 'proactive_response')",
    )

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
            DELETE FROM memory_maintenance_progress WHERE conversation_id = ANY(thread_ids);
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
    op.drop_index("ix_memory_maintenance_progress_companion", table_name="memory_maintenance_progress")
    op.drop_index("ix_memory_maintenance_progress_next_run", table_name="memory_maintenance_progress")
    op.drop_table("memory_maintenance_progress")
    op.drop_constraint("ck_model_call_logs_usage_task", "model_call_logs", type_="check")
    op.create_check_constraint(
        "ck_model_call_logs_usage_task",
        "model_call_logs",
        "usage_task IS NULL OR usage_task IN ("
        "'conversation_decision', 'conversation_response', 'memory_extraction', 'memory_evaluation', "
        "'memory_relation', 'memory_summary', 'proactive_decision', 'proactive_response')",
    )
    op.drop_constraint("ck_background_tasks_task_type", "background_tasks", type_="check")
    op.create_check_constraint(
        "ck_background_tasks_task_type",
        "background_tasks",
        "task_type IN ('memory_extract', 'memory_evaluate', 'memory_embedding', 'memory_relation', "
        "'memory_summarize', 'state_maintenance', 'proactive_check')",
    )
