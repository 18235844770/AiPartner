from datetime import UTC, datetime, timedelta

from app.modules.dialogue.domain.context_builder import _decision_working_context
from app.modules.memory.api.context_schemas import OpenThreadInput
from app.modules.memory.domain.enums import OpenThreadStatus
from app.modules.memory.domain.topic_lifecycle import (
    apply_topic_command,
    classify_topic_command,
    note_user_mention,
    topic_admission,
    transition_topics,
)
from app.modules.memory.services.context_service import _merge_threads


def test_waiting_for_the_user_is_not_a_natural_pause() -> None:
    now = datetime(2026, 12, 12, tzinfo=UTC)
    command = classify_topic_command("这个等我再说", current_topic="面试")
    states = apply_topic_command([], command, now)
    assert command.kind == "user_only"
    assert states[0]["resume_policy"] == "user_only"
    assert states[0]["status"] == "dormant"
    assert topic_admission(states, "面试").allowed is False

    companion = transition_topics(states, None, "面试", "new_topic", now, user_spoke=False)
    paused = next(item for item in companion if item["summary"] == "面试")
    assert paused["status"] == "dormant"
    assert paused["resume_policy"] == "user_only"

    spoken = transition_topics(states, None, "面试", "new_topic", now, user_spoke=True)
    resumed = next(item for item in spoken if item["summary"] == "面试")
    assert resumed["status"] == "active"
    assert resumed["resume_policy"] == "natural"
    assert note_user_mention(states, "面试", now)[0]["status"] == "active"


def test_a_normal_close_waits_for_the_user_and_archive_keeps_that_rule() -> None:
    now = datetime(2026, 12, 12, tzinfo=UTC)
    closed = apply_topic_command([], classify_topic_command("不聊这个了", current_topic="面试"), now)
    assert closed[0]["resume_policy"] == "user_reopen"
    assert topic_admission(closed, "面试").reason == "closed"
    aged = [{**closed[0], "last_transition_at": (now - timedelta(days=31)).isoformat()}]
    archived = transition_topics(aged, None, "天气", "new_topic", now)
    kept = next(item for item in archived if item["summary"] == "面试")
    assert kept["status"] == "archived"
    assert kept["resume_policy"] == "user_reopen"
    assert topic_admission(archived, "面试").allowed is False

    natural = transition_topics([], None, "天气", "new_topic", now - timedelta(days=31))
    natural[0]["status"] = "dormant"
    natural[0]["last_transition_at"] = (now - timedelta(days=31)).isoformat()
    archived_natural = transition_topics(natural, None, "别的", "new_topic", now)
    weather = next(item for item in archived_natural if item["summary"] == "天气")
    assert weather["status"] == "archived"
    assert weather["resume_policy"] == "natural"
    assert topic_admission(archived_natural, "天气").allowed is True


def test_a_summary_cannot_reopen_a_closed_or_paused_thread() -> None:
    now = datetime(2026, 12, 12, tzinfo=UTC)
    states = apply_topic_command([], classify_topic_command("等我再说", current_topic="面试"), now)
    merged = _merge_threads(
        [{"title": "面试", "semantic_key": "面试", "status": "closed"}],
        [OpenThreadInput(title="面试准备", semantic_key="面试", status=OpenThreadStatus.OPEN)],
        states,
    )
    assert merged[0]["status"] == "closed"
    added = _merge_threads([], [OpenThreadInput(title="面试", status=OpenThreadStatus.OPEN)], states)
    assert added == []


def test_a_previous_day_is_only_a_time_hint() -> None:
    memory = {
        "summary": "昨天还在谈面试",
        "current_topic": "面试",
        "topic_states": [{
            "summary": "面试",
            "semantic_key": "面试",
            "status": "active",
            "resume_policy": "natural",
            "last_user_engagement_at": "2026-12-10T02:00:00+00:00",
        }],
        "open_threads": [{"title": "简历修改", "status": "open"}],
    }
    shown = _decision_working_context(
        memory, "今天先聊天气", "user", current_local_time="2026-12-12T09:00:00+08:00",
    )
    assert shown is not None
    assert shown["time_hint"] == "previous_day"
    assert "open_threads" not in shown


def test_midnight_under_twenty_four_hours_is_still_a_previous_local_day() -> None:
    memory = {
        "summary": "刚才还在谈面试",
        "current_topic": "面试",
        "topic_states": [{
            "summary": "面试",
            "semantic_key": "面试",
            "status": "active",
            "resume_policy": "natural",
            "last_user_engagement_at": "2026-12-11T23:30:00+08:00",
        }],
        "open_threads": [{"title": "简历修改", "status": "open"}],
    }
    shown = _decision_working_context(
        memory, "还没睡", "user", current_local_time="2026-12-12T00:10:00+08:00",
    )
    assert shown is not None
    assert shown["time_hint"] == "previous_day"
    assert "open_threads" not in shown
