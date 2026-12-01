"""Record model-call cost fields without changing existing task categories."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0023_model_call_cost"
down_revision = "0022_account_erasure"
branch_labels = None
depends_on = None

_USAGE_TASKS = (
    "conversation_decision",
    "conversation_response",
    "memory_extraction",
    "memory_evaluation",
    "memory_relation",
    "memory_summary",
    "proactive_decision",
    "proactive_response",
)
_USAGE_SQL = ", ".join(f"'{item}'" for item in _USAGE_TASKS)

_ERASE_WITH_USER = """
CREATE OR REPLACE FUNCTION erase_companion_account(account_id uuid) RETURNS void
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

    DELETE FROM model_call_logs WHERE user_id = account_id OR companion_id = ANY(companion_ids) OR conversation_id = ANY(thread_ids)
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
"""

_ERASE_WITHOUT_USER = """
CREATE OR REPLACE FUNCTION erase_companion_account(account_id uuid) RETURNS void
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
"""


def upgrade() -> None:
    op.add_column("model_call_logs", sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.create_foreign_key(
        "fk_model_call_logs_user_id_users",
        "model_call_logs",
        "users",
        ["user_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.add_column("model_call_logs", sa.Column("usage_task", sa.String(length=32), nullable=True))
    op.add_column("model_call_logs", sa.Column("cache_read_tokens", sa.Integer(), nullable=True))
    op.add_column("model_call_logs", sa.Column("cache_write_tokens", sa.Integer(), nullable=True))
    op.add_column("model_call_logs", sa.Column("reasoning_tokens", sa.Integer(), nullable=True))
    op.add_column("model_call_logs", sa.Column("estimated_cost", sa.Numeric(16, 8), nullable=True))
    op.add_column("model_call_logs", sa.Column("actual_cost", sa.Numeric(16, 8), nullable=True))
    op.add_column("model_call_logs", sa.Column("provider_request_id", sa.String(length=128), nullable=True))
    op.add_column(
        "model_call_logs",
        sa.Column("retry_index", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_check_constraint(
        "ck_model_call_logs_usage_task",
        "model_call_logs",
        f"usage_task IS NULL OR usage_task IN ({_USAGE_SQL})",
    )
    op.create_check_constraint(
        "ck_model_call_logs_cache_read_tokens_nonnegative",
        "model_call_logs",
        "cache_read_tokens IS NULL OR cache_read_tokens >= 0",
    )
    op.create_check_constraint(
        "ck_model_call_logs_cache_write_tokens_nonnegative",
        "model_call_logs",
        "cache_write_tokens IS NULL OR cache_write_tokens >= 0",
    )
    op.create_check_constraint(
        "ck_model_call_logs_reasoning_tokens_nonnegative",
        "model_call_logs",
        "reasoning_tokens IS NULL OR reasoning_tokens >= 0",
    )
    op.create_check_constraint(
        "ck_model_call_logs_estimated_cost_nonnegative",
        "model_call_logs",
        "estimated_cost IS NULL OR estimated_cost >= 0",
    )
    op.create_check_constraint(
        "ck_model_call_logs_actual_cost_nonnegative",
        "model_call_logs",
        "actual_cost IS NULL OR actual_cost >= 0",
    )
    op.create_check_constraint(
        "ck_model_call_logs_retry_index_nonnegative",
        "model_call_logs",
        "retry_index >= 0",
    )
    op.create_index("ix_model_call_logs_usage_created", "model_call_logs", ["usage_task", "created_at"])
    op.create_index("ix_model_call_logs_user_created", "model_call_logs", ["user_id", "created_at"])
    op.execute(_ERASE_WITH_USER)


def downgrade() -> None:
    op.execute(_ERASE_WITHOUT_USER)
    op.drop_index("ix_model_call_logs_user_created", table_name="model_call_logs")
    op.drop_index("ix_model_call_logs_usage_created", table_name="model_call_logs")
    op.drop_constraint("ck_model_call_logs_retry_index_nonnegative", "model_call_logs", type_="check")
    op.drop_constraint("ck_model_call_logs_actual_cost_nonnegative", "model_call_logs", type_="check")
    op.drop_constraint("ck_model_call_logs_estimated_cost_nonnegative", "model_call_logs", type_="check")
    op.drop_constraint("ck_model_call_logs_reasoning_tokens_nonnegative", "model_call_logs", type_="check")
    op.drop_constraint("ck_model_call_logs_cache_write_tokens_nonnegative", "model_call_logs", type_="check")
    op.drop_constraint("ck_model_call_logs_cache_read_tokens_nonnegative", "model_call_logs", type_="check")
    op.drop_constraint("ck_model_call_logs_usage_task", "model_call_logs", type_="check")
    op.drop_constraint("fk_model_call_logs_user_id_users", "model_call_logs", type_="foreignkey")
    op.drop_column("model_call_logs", "retry_index")
    op.drop_column("model_call_logs", "provider_request_id")
    op.drop_column("model_call_logs", "actual_cost")
    op.drop_column("model_call_logs", "estimated_cost")
    op.drop_column("model_call_logs", "reasoning_tokens")
    op.drop_column("model_call_logs", "cache_write_tokens")
    op.drop_column("model_call_logs", "cache_read_tokens")
    op.drop_column("model_call_logs", "usage_task")
    op.drop_column("model_call_logs", "user_id")
