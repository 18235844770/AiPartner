"""Allow ChatAnywhere model configuration and call logs."""

from alembic import op

revision = "0026_chatanywhere_decisions"
down_revision = "0025_temporal_routine"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for table in ("model_configs", "model_call_logs"):
        # Revision 0009 applied the naming convention to an already prefixed name.
        op.drop_constraint(op.f(f"ck_{table}_ck_{table}_provider"), table, type_="check")
        op.create_check_constraint(op.f(f"ck_{table}_provider"), table, "provider IN ('deepseek', 'local', 'chatanywhere')")


def downgrade() -> None:
    # PostgreSQL rejects the downgrade if it would invalidate model history.
    for table in ("model_configs", "model_call_logs"):
        op.drop_constraint(op.f(f"ck_{table}_provider"), table, type_="check")
        op.create_check_constraint(op.f(f"ck_{table}_ck_{table}_provider"), table, "provider IN ('deepseek', 'local')")
