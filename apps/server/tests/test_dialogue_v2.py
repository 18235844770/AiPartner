import json

import pytest
from pydantic import ValidationError

from app.modules.dialogue.domain.context_builder import realization_messages
from app.modules.dialogue.domain.suggestion import ModelDecisionSuggestion, user_fallback


def decision_data():
    return user_fallback().model_dump(mode="json")


def test_expression_only_receives_arbitrated_motives():
    data = decision_data()
    data["self_motivation"]["viewpoint"] = "未选中的观点"
    data["resolved_intent"] = {
        "communicative_goal": "保持交流的轻松",
        "selected_motivation": "回应这次分享",
        "content_focus": "当下的观察",
        "deferred_motivations": ["未选中的观点"],
    }
    decision = ModelDecisionSuggestion.model_validate(data)
    brief = json.loads(realization_messages(decision, [])[-1].content)
    assert brief["decision"]["content_focus"] == "当下的观察"
    assert "未选中的观点" not in json.dumps(brief, ensure_ascii=False)


def test_arbitration_cannot_select_and_defer_the_same_motive():
    data = decision_data()
    data["resolved_intent"] = {
        "communicative_goal": "保持交流的轻松",
        "selected_motivation": "回应分享",
        "content_focus": "当下的观察",
        "deferred_motivations": [" 回应分享 "],
    }
    with pytest.raises(ValidationError):
        ModelDecisionSuggestion.model_validate(data)


def test_lifecycle_keeps_old_topic_dormant_and_allows_user_reopening():
    from datetime import UTC, datetime
    from app.modules.memory.domain.topic_lifecycle import transition_topics

    now = datetime.now(UTC)
    topics = transition_topics([], "游泳安排", "语音反馈", "new_topic", now, user_spoke=True)
    assert [row["status"] for row in topics] == ["dormant", "active"]
    topics = transition_topics(topics, "语音反馈", "游泳安排", "new_topic", now, user_spoke=True)
    assert {row["summary"]: row["status"] for row in topics} == {"语音反馈": "dormant", "游泳安排": "active"}


def test_outreach_waits_for_user_without_a_timeout():
    from datetime import UTC, datetime, timedelta
    from app.modules.dialogue.domain.proactive import ProactiveMessage, unanswered_outreach_state

    now = datetime.now(UTC)
    first, second = now - timedelta(days=2), now - timedelta(hours=1)
    assert unanswered_outreach_state([], []).value == "idle"
    assert unanswered_outreach_state([], [first]).value == "awaiting_reply"
    assert unanswered_outreach_state([ProactiveMessage("user", first)], [second]).value == "awaiting_reply"
    assert unanswered_outreach_state([ProactiveMessage("user", now)], [first, second]).value == "idle"


def test_user_topic_rejection_overrides_planned_continuation_and_reworded_outreach():
    from datetime import UTC, datetime

    from app.modules.dialogue.domain.proactive_topics import ProactiveTopicSelectionInput
    from app.modules.dialogue.domain.quiet_policy import align_user_closing
    from app.modules.dialogue.services.proactive_topic_selection import (
        mentions_rejected_topic, rejected_topic_labels, shortlist_candidates,
    )
    from app.modules.dialogue.services.turn_service import _align_resolved_intent
    from app.modules.memory.domain.topic_lifecycle import transition_topics

    rejection = "以后也不要在提起了"
    planned = user_fallback()
    executed, _ = align_user_closing(planned, rejection)
    resolved, _ = _align_resolved_intent(planned, executed)
    assert resolved.primary_action.value == "close"
    assert resolved.topic.transition.value == "close"
    assert resolved.topic.rejected
    assert resolved.resolved_intent.content_focus == "到此为止，不复述旧话题，不追问"

    now = datetime.now(UTC)
    states = transition_topics([], "长期方向", None, "close", now, user_spoke=True, rejected=True)
    inp = ProactiveTopicSelectionInput(
        now=now, mbti_type="INTJ",
        recent_messages=[{"sender_type": "user", "content": rejection}],
        working_memory={
            "topic_states": states,
            "open_threads": [{"title": "长期方向最小验证点", "status": "open"}],
        },
    )
    assert states[0]["status"] == "rejected"
    assert all(c.topic != "长期方向最小验证点" for c in shortlist_candidates(inp))
    labels = rejected_topic_labels(inp)
    assert mentions_rejected_topic("我觉得长期方向不必提前定下来。", labels)
    assert not mentions_rejected_topic("想你了。", labels)


def test_shortlist_is_bounded_and_deduplicated():
    from datetime import UTC, datetime
    from app.modules.dialogue.domain.proactive_topics import ProactiveTopicSelectionInput
    from app.modules.dialogue.services.proactive_topic_selection import shortlist_candidates

    inp = ProactiveTopicSelectionInput(
        now=datetime.now(UTC), mbti_type="INTJ",
        working_memory={"open_threads": [
            {"title": f"计划事项 {i}", "status": "open"} for i in range(220)
        ] + [{"title": "计划事项 1！", "status": "open"}]},
    )
    candidates = shortlist_candidates(inp)
    assert 0 < len(candidates) <= 12
    assert len({c.topic for c in candidates if c.topic}) == len([c for c in candidates if c.topic])


def test_sentence_tone_overrides_long_term_emotion_and_adapts_to_providers():
    from app.modules.audio.domain.expression import AudioExpressionInput, build_audio_expression
    from app.modules.audio.domain.preset_voices import load_preset_catalog, render_preset_instruction

    state = AudioExpressionInput(primary="comfort", levels={"comfort": 85}, utterance_tone="curious")
    curious = build_audio_expression(state)
    neutral = build_audio_expression(state.model_copy(update={"utterance_tone": "neutral"}))
    assert curious.primary_emotion == "curious"
    assert curious.background_emotion == "comfort"
    assert neutral.primary_emotion == "calm"
    for provider in {"fish", "volcengine", "dashscope"}:
        preset = next(row for row in load_preset_catalog().voices if row.provider == provider)
        instruction = render_preset_instruction(preset, curious)
        if provider == "volcengine":
            assert "好奇" in instruction
        elif provider == "fish":
            assert "inquisitive" in instruction
        else:
            assert "neutral" in instruction
    assert curious.pitch > neutral.pitch


def test_resolved_expression_gets_only_selected_historical_evidence():
    from app.modules.dialogue.domain.suggestion import ResolvedIntent

    plan = user_fallback().model_copy(update={
        "resolved_intent": ResolvedIntent(
            selected_motivation="回应", content_focus="近况", communicative_goal="交流",
        ),
        "memory_references": ["keep"],
    })
    evidence = [
        {"memory_id": "keep", "fact": "有关事实", "status": "valid"},
        {"memory_id": "drop", "fact": "其余历史", "status": "valid"},
    ]
    brief = json.loads(realization_messages(plan, [], memory_evidence=evidence)[-1].content)
    assert [item["memory_id"] for item in brief["memory_evidence"]] == ["keep"]


def test_summary_closes_same_open_thread_after_rewording():
    from app.modules.memory.api.context_schemas import OpenThreadInput
    from app.modules.memory.services.context_service import _merge_threads

    previous = [{"title": "健身计划还有后续", "semantic_key": "training-plan", "status": "open"}]
    updated = _merge_threads(previous, [
        OpenThreadInput(title="决定不再练习这项运动", semantic_key="training-plan", status="closed"),
    ])
    assert len(updated) == 1
    assert updated[0]["status"] == "closed"


def test_candidate_metadata_alignment_preserves_a_valid_expression_intent():
    from app.modules.dialogue.domain.decision import DecisionTopic
    from app.modules.dialogue.domain.suggestion import ResolvedIntent
    from app.modules.dialogue.services.turn_service import _align_resolved_intent

    planned = user_fallback().model_copy(update={
        "resolved_intent": ResolvedIntent(
            communicative_goal="聊近况", selected_motivation="交流",
            content_focus="对方的近况", utterance_tone="curious",
        ),
    })
    executed = planned.model_copy(update={"topic": DecisionTopic(topic_id="recent", transition="new_topic")})
    normalized, audit = _align_resolved_intent(planned, executed, accepted_candidate=True)
    assert normalized.resolved_intent == planned.resolved_intent
    assert audit["intent_consistency"] == "validated"

def test_rejected_topic_survives_rotation_and_incidental_reuse():
    from datetime import UTC, datetime
    from app.modules.dialogue.services.proactive_topic_selection import mentions_rejected_topic, stored_rejections
    from app.modules.memory.domain.topic_lifecycle import transition_topics

    now = datetime.now(UTC)
    rows = transition_topics([], "考研", None, "close", now, rejected=True)
    rows = transition_topics(rows, None, None, "close", now, rejected=True, permanent=True)
    for i in range(40):
        rows = transition_topics(rows, None, f"日常{i}", "new_topic", now, user_spoke=True)
    rows = transition_topics(rows, None, "考研", "new_topic", now, user_spoke=True)
    rows = transition_topics(rows, "考研", "新游戏", "new_topic", now)
    labels = stored_rejections({"topic_states": rows})
    assert mentions_rejected_topic("上次的考研计划怎么样？", labels)
    assert not mentions_rejected_topic("最近玩什么游戏？", labels)


def test_reply_checks_preserve_invited_affection_and_require_intent():
    from app.modules.dialogue.domain.speech_turn import align_opening, intent_issues

    assert align_opening("想你了。这是只长毛猫", "这是什么猫", "识别品种") == "这是只长毛猫"
    assert align_opening("想你了。", "想我了吗", "回答") == "想你了。"
    assert align_opening("想你了。", "有多想", "表达想念") == "想你了。"
    assert intent_issues("毛很长", "无法确定品种", require_question=False)
    assert not intent_issues("看不出品种", "无法确定品种", require_question=False)
    assert intent_issues("我在", "询问近况", require_question=True)
