"""Add account devices, notifications, deliveries and preferences."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0028_notifications"
down_revision = "0027_chat_images"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'user_devices',
        sa.Column('user_id', sa.Uuid(), nullable=False),
        sa.Column('device_id', sa.String(length=128), nullable=False),
        sa.Column('platform', sa.String(length=20), nullable=False),
        sa.Column('device_name', sa.String(length=128), nullable=True),
        sa.Column('push_provider', sa.String(length=20), nullable=True),
        sa.Column('push_token', sa.Text(), nullable=True),
        sa.Column('push_endpoint', sa.Text(), nullable=True),
        sa.Column('push_p256dh', sa.Text(), nullable=True),
        sa.Column('push_auth', sa.Text(), nullable=True),
        sa.Column('notification_permission', sa.String(length=20), server_default='default', nullable=False),
        sa.Column('push_enabled', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.Column('app_version', sa.String(length=32), nullable=True),
        sa.Column('last_active_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('revoked_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('id', sa.UUID(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint(
            "(push_provider IS NULL AND push_token IS NULL AND push_endpoint IS NULL "
            "AND push_p256dh IS NULL AND push_auth IS NULL) OR "
            "(push_provider IS NOT NULL AND ((push_provider = 'web_push' AND push_token IS NULL "
            "AND push_endpoint IS NOT NULL AND push_p256dh IS NOT NULL AND push_auth IS NOT NULL) OR "
            "(push_provider IN ('fcm', 'apns') AND push_token IS NOT NULL AND push_endpoint IS NULL "
            "AND push_p256dh IS NULL AND push_auth IS NULL)))",
            name=op.f('ck_user_devices_credential'),
        ),
        sa.CheckConstraint(
            "NOT push_enabled OR (revoked_at IS NULL AND push_provider IS NOT NULL AND notification_permission = 'granted')",
            name=op.f('ck_user_devices_push_enabled'),
        ),
        sa.CheckConstraint(
            "notification_permission IN ('granted', 'denied', 'default')",
            name=op.f('ck_user_devices_permission'),
        ),
        sa.CheckConstraint("platform IN ('web', 'android', 'ios', 'electron')", name=op.f('ck_user_devices_platform')),
        sa.ForeignKeyConstraint(
            ['user_id'], ['users.id'],
            name=op.f('fk_user_devices_user_id_users'), ondelete='CASCADE',
        ),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_user_devices')),
        sa.UniqueConstraint('user_id', 'device_id', name='uq_user_device'),
    )
    op.create_index(
        'idx_user_devices_push', 'user_devices', ['user_id', 'push_enabled'],
        postgresql_where=sa.text('revoked_at IS NULL'),
    )
    op.create_index(
        'idx_user_devices_user', 'user_devices', ['user_id'],
        postgresql_where=sa.text('revoked_at IS NULL'),
    )
    op.create_index(
        'uq_user_devices_push_endpoint', 'user_devices', ['push_endpoint'], unique=True,
        postgresql_where=sa.text('push_endpoint IS NOT NULL AND revoked_at IS NULL'),
    )
    op.create_index(
        'uq_user_devices_push_token', 'user_devices', ['push_provider', 'push_token'], unique=True,
        postgresql_where=sa.text('push_token IS NOT NULL AND revoked_at IS NULL'),
    )
    op.create_table(
        'notifications',
        sa.Column('user_id', sa.Uuid(), nullable=False),
        sa.Column('companion_id', sa.Uuid(), nullable=True),
        sa.Column('message_id', sa.Uuid(), nullable=True),
        sa.Column('notification_type', sa.String(length=40), nullable=False),
        sa.Column('title', sa.String(length=200), nullable=False),
        sa.Column('body', sa.Text(), nullable=False),
        sa.Column('payload', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column('deep_link', sa.Text(), nullable=True),
        sa.Column('dedupe_key', sa.String(length=200), nullable=True),
        sa.Column('status', sa.String(length=20), server_default='pending', nullable=False),
        sa.Column('is_read', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.Column('read_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('id', sa.UUID(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint(
            "notification_type IN ('companion_message', 'system', 'account', 'interaction')",
            name=op.f('ck_notifications_type'),
        ),
        sa.CheckConstraint("status IN ('pending', 'sent', 'failed')", name=op.f('ck_notifications_status')),
        sa.CheckConstraint('is_read = (read_at IS NOT NULL)', name=op.f('ck_notifications_read_state')),
        sa.ForeignKeyConstraint(
            ['message_id'], ['messages.id'],
            name=op.f('fk_notifications_message_id_messages'), ondelete='CASCADE',
        ),
        sa.ForeignKeyConstraint(
            ['user_id', 'companion_id'], ['companions.owner_user_id', 'companions.id'],
            name=op.f('fk_notifications_user_id_companions'), ondelete='CASCADE',
        ),
        sa.ForeignKeyConstraint(
            ['user_id'], ['users.id'],
            name=op.f('fk_notifications_user_id_users'), ondelete='CASCADE',
        ),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_notifications')),
    )
    op.create_index('idx_notifications_user_recent', 'notifications', ['user_id', sa.literal_column('created_at DESC'), sa.literal_column('id DESC')], unique=False)
    op.create_index(
        'idx_notifications_user_unread', 'notifications', ['user_id', sa.literal_column('created_at DESC'), sa.literal_column('id DESC')],
        postgresql_where=sa.text('NOT is_read'),
    )
    op.create_index(
        'uq_notification_dedupe', 'notifications', ['user_id', 'dedupe_key'], unique=True,
        postgresql_where=sa.text('dedupe_key IS NOT NULL'),
    )
    op.create_table(
        'notification_preferences',
        sa.Column('user_id', sa.Uuid(), nullable=False),
        sa.Column('push_enabled', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.Column('companion_message_enabled', sa.Boolean(), server_default=sa.text('true'), nullable=False),
        sa.Column('system_enabled', sa.Boolean(), server_default=sa.text('true'), nullable=False),
        sa.Column('quiet_hours_enabled', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.Column('quiet_start', sa.Time(), nullable=True),
        sa.Column('quiet_end', sa.Time(), nullable=True),
        sa.Column('timezone', sa.String(length=64), nullable=False),
        sa.Column('id', sa.UUID(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint(
            'NOT quiet_hours_enabled OR (quiet_start IS NOT NULL AND quiet_end IS NOT NULL AND quiet_start <> quiet_end)',
            name=op.f('ck_notification_preferences_quiet_hours'),
        ),
        sa.ForeignKeyConstraint(
            ['user_id'], ['users.id'],
            name=op.f('fk_notification_preferences_user_id_users'), ondelete='CASCADE',
        ),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_notification_preferences')),
        sa.UniqueConstraint('user_id', name=op.f('uq_notification_preferences_user_id')),
    )
    op.create_table(
        'notification_deliveries',
        sa.Column('notification_id', sa.UUID(), nullable=False),
        sa.Column('device_id', sa.UUID(), nullable=False),
        sa.Column('provider', sa.String(length=20), nullable=False),
        sa.Column('status', sa.String(length=20), server_default='pending', nullable=False),
        sa.Column('attempt_count', sa.Integer(), server_default=sa.text('0'), nullable=False),
        sa.Column('provider_message_id', sa.String(length=255), nullable=True),
        sa.Column('error_code', sa.String(length=100), nullable=True),
        sa.Column('error_message', sa.Text(), nullable=True),
        sa.Column('next_retry_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('sent_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('id', sa.UUID(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint(
            "provider IN ('web_push', 'fcm', 'apns')",
            name=op.f('ck_notification_deliveries_provider'),
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'processing', 'sent', 'failed')",
            name=op.f('ck_notification_deliveries_status'),
        ),
        sa.CheckConstraint('attempt_count >= 0', name=op.f('ck_notification_deliveries_attempt_count')),
        sa.ForeignKeyConstraint(
            ['device_id'], ['user_devices.id'],
            name=op.f('fk_notification_deliveries_device_id_user_devices'), ondelete='CASCADE',
        ),
        sa.ForeignKeyConstraint(
            ['notification_id'], ['notifications.id'],
            name=op.f('fk_notification_deliveries_notification_id_notifications'), ondelete='CASCADE',
        ),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_notification_deliveries')),
        sa.UniqueConstraint('notification_id', 'device_id', name='uq_notification_delivery_device'),
    )
    op.create_index('idx_notification_deliveries_device', 'notification_deliveries', ['device_id'], unique=False)
    op.create_index(
        'idx_notification_deliveries_due', 'notification_deliveries', ['next_retry_at', 'created_at'],
        postgresql_where=sa.text("status = 'pending' OR (status = 'failed' AND next_retry_at IS NOT NULL)"),
    )


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM user_devices)
            OR EXISTS (SELECT 1 FROM notifications)
            OR EXISTS (SELECT 1 FROM notification_preferences)
        THEN
            RAISE EXCEPTION 'Cannot downgrade while notification data exists';
        END IF;
    END $$""")
    op.drop_table("notification_deliveries")
    op.drop_table("notification_preferences")
    op.drop_table("notifications")
    op.drop_table("user_devices")
