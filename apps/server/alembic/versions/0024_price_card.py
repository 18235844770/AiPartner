"""记录计价型号和价格版本，并给已有估算补上对应卡片。"""

from alembic import op

revision = "0024_price_card"
down_revision = "0023_model_call_cost"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE model_call_logs ADD COLUMN pricing_model_name VARCHAR(128)")
    op.execute("ALTER TABLE model_call_logs ADD COLUMN price_version VARCHAR(64)")
    op.execute(
        """
        UPDATE model_call_logs
        SET pricing_model_name = model_name,
            price_version = 'local-zero'
        WHERE provider = 'local'
          AND estimated_cost IS NOT NULL
          AND pricing_model_name IS NULL
        """
    )
    op.execute(
        """
        UPDATE model_call_logs
        SET pricing_model_name = lower(btrim(returned_model_name)),
            price_version = 'deepseek-public-2026-12-01'
        WHERE provider = 'deepseek'
          AND estimated_cost IS NOT NULL
          AND pricing_model_name IS NULL
          AND lower(btrim(returned_model_name)) IN ('deepseek-flash', 'deepseek-v4-pro')
        """
    )
    op.execute(
        """
        UPDATE model_call_logs
        SET pricing_model_name = COALESCE(NULLIF(btrim(returned_model_name), ''), model_name),
            price_version = 'unmapped-historical'
        WHERE estimated_cost IS NOT NULL
          AND pricing_model_name IS NULL
        """
    )
    op.create_check_constraint(
        "ck_model_call_logs_pricing_model_nonempty",
        "model_call_logs",
        "pricing_model_name IS NULL OR char_length(pricing_model_name) > 0",
    )
    op.create_check_constraint(
        "ck_model_call_logs_price_version_nonempty",
        "model_call_logs",
        "price_version IS NULL OR char_length(price_version) > 0",
    )
    op.create_check_constraint(
        "ck_model_call_logs_estimate_has_price_card",
        "model_call_logs",
        "(estimated_cost IS NULL AND pricing_model_name IS NULL AND price_version IS NULL)"
        " OR (estimated_cost IS NOT NULL AND pricing_model_name IS NOT NULL AND price_version IS NOT NULL)",
    )


def downgrade() -> None:
    op.drop_constraint("ck_model_call_logs_estimate_has_price_card", "model_call_logs", type_="check")
    op.drop_constraint("ck_model_call_logs_price_version_nonempty", "model_call_logs", type_="check")
    op.drop_constraint("ck_model_call_logs_pricing_model_nonempty", "model_call_logs", type_="check")
    op.drop_column("model_call_logs", "price_version")
    op.drop_column("model_call_logs", "pricing_model_name")
