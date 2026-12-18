from datetime import UTC, datetime, timedelta

import uuid

from app.modules.memory.domain.maintenance import (
    BATCH_USER_THRESHOLD,
    MAX_WAIT_SECONDS,
    MaintenanceProgressSnapshot,
    MaintenanceTrigger,
    evaluate_batch_readiness,
    explicit_memory_request,
    maintenance_messages,
)


def _snapshot(**kwargs: object) -> MaintenanceProgressSnapshot:
    base = {
        "last_processed_user_sequence": 0,
        "last_summarized_visible_sequence": 0,
        "pending_user_count": 0,
        "unsummarized_visible_count": 0,
        "pending_started_at": None,
        "pending_last_activity_at": None,
        "urgent": False,
        "active_batch_id": None,
        "active_batch_claimed_at": None,
    }
    base.update(kwargs)
    return MaintenanceProgressSnapshot.model_validate(base)


def test_two_user_messages_still_wait() -> None:
    now = datetime(2026, 12, 18, tzinfo=UTC)
    ready, trigger = evaluate_batch_readiness(
        _snapshot(pending_user_count=2, pending_last_activity_at=now),
        now,
    )
    assert ready is False
    assert trigger is None


def test_third_user_message_triggers_batch() -> None:
    now = datetime(2026, 12, 18, tzinfo=UTC)
    ready, trigger = evaluate_batch_readiness(_snapshot(pending_user_count=BATCH_USER_THRESHOLD), now)
    assert ready is True
    assert trigger == MaintenanceTrigger.USER_THRESHOLD


def test_visible_message_threshold_triggers_batch() -> None:
    now = datetime(2026, 12, 18, tzinfo=UTC)
    ready, trigger = evaluate_batch_readiness(_snapshot(unsummarized_visible_count=8), now)
    assert ready is True
    assert trigger == MaintenanceTrigger.VISIBLE_THRESHOLD


def test_idle_pending_triggers_batch() -> None:
    now = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
    last = now - timedelta(seconds=90)
    ready, trigger = evaluate_batch_readiness(
        _snapshot(pending_user_count=1, pending_last_activity_at=last),
        now,
    )
    assert ready is True
    assert trigger == MaintenanceTrigger.IDLE


def test_idle_unsummarized_companion_message_triggers_batch() -> None:
    now = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
    ready, trigger = evaluate_batch_readiness(
        _snapshot(unsummarized_visible_count=1, pending_last_activity_at=now - timedelta(seconds=90)),
        now,
    )
    assert ready is True
    assert trigger == MaintenanceTrigger.IDLE


def test_maintenance_prompt_specifies_required_output_fields() -> None:
    prompt = maintenance_messages(messages=[], existing_memories=[], working={})[0].content
    assert "memory_type" in prompt and "semantic 或 episodic" in prompt
    assert "category" in prompt and "open_loop" in prompt
    assert "title（事项名称）" in prompt and "status（open 或 closed）" in prompt


def test_max_wait_triggers_batch() -> None:
    now = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
    started = now - timedelta(seconds=MAX_WAIT_SECONDS)
    ready, trigger = evaluate_batch_readiness(
        _snapshot(pending_user_count=1, pending_started_at=started),
        now,
    )
    assert ready is True
    assert trigger == MaintenanceTrigger.MAX_WAIT


def test_explicit_memory_request_triggers_immediately() -> None:
    now = datetime(2026, 12, 18, tzinfo=UTC)
    assert explicit_memory_request("以后记得我喜欢冰美式")
    ready, trigger = evaluate_batch_readiness(_snapshot(pending_user_count=1, urgent=True), now)
    assert ready is True
    assert trigger == MaintenanceTrigger.EXPLICIT


def test_active_batch_lock_prevents_duplicate_schedule() -> None:
    now = datetime(2026, 12, 18, tzinfo=UTC)
    ready, trigger = evaluate_batch_readiness(
        _snapshot(
            pending_user_count=5,
            active_batch_id=uuid.uuid4(),
            active_batch_claimed_at=now - timedelta(minutes=1),
        ),
        now,
    )
    assert ready is False
    assert trigger is None
