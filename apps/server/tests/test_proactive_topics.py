"""主动交流话题候选与选择的单元回归；接入 turn_service 前后的行为约束。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from app.modules.dialogue.domain.enums import DialogueAction, TopicTransition
from app.modules.dialogue.domain.proactive import ProactiveMessage, frequency_block

# --- 待实现模块（RED 入口） ---
from app.modules.dialogue.domain.proactive_topics import (
    ExpressionIntent,
    ProactiveContextMode,
    ProactiveTopicCandidate,
    ProactiveTopicSource,
    ProactiveTopicSelectionInput,
    ProactiveTopicSelectionResult,
)
from app.modules.dialogue.services.proactive_topic_selection import (
    build_proactive_context_mode,
    generate_topic_candidates,
    map_selection_to_decision_hints,
    proactive_followup_block,
    proactive_repeat_block,
    select_proactive_topic,
)

_NOW = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


def _msg(sender: str, hours_ago: float, text: str = "") -> dict[str, str]:
    return {
        "sender_type": sender,
        "content": text,
        "created_at": (_NOW - timedelta(hours=hours_ago)).isoformat(),
    }


def _proactive_log(*, source: ProactiveTopicSource, topic: str, hours_ago: float) -> dict[str, object]:
    return {
        "created_at": (_NOW - timedelta(hours=hours_ago)).isoformat(),
        "selected_source": source.value,
        "expression_intent": ExpressionIntent.TOPIC_CONTINUATION.value,
        "topic_label": topic,
        "primary_action": DialogueAction.SHARE.value,
    }


def _base_input(**overrides: object) -> ProactiveTopicSelectionInput:
    defaults: dict[str, object] = {
        "now": _NOW,
        "mbti_type": "INFJ",
        "persona_interests": ["泡茶", "旧书"],
        "emotion_primary": "calm",
        "relationship_closeness_desire": 0.55,
        "recent_messages": [
            _msg("user", 25, "今天就这样，晚安。"),
            _msg("companion", 25, "晚安，睡吧。"),
        ],
        "working_memory": {
            "current_topic": "道别",
            "summary": "昨晚互道晚安后结束交流",
            "open_threads": [],
        },
        "attention_topics": [],
        "memories": [],
        "recent_proactive_outreach": [],
        "proactive_message_history": [],
    }
    defaults.update(overrides)
    return ProactiveTopicSelectionInput.model_validate(defaults)


# 1. 一天前的晚安，第二天应允许独立新话题
def test_stale_goodnight_allows_fresh_topic_not_close_continuation() -> None:
    inp = _base_input()
    candidates = generate_topic_candidates(inp)
    result = select_proactive_topic(inp, candidates, rng=None)

    assert result.episode_closed is True
    assert result.previous_topic_rejected is False
    assert result.selected_source in {
        ProactiveTopicSource.SPONTANEOUS,
        ProactiveTopicSource.SOCIAL_PING,
        ProactiveTopicSource.PERSONA_INTEREST,
        ProactiveTopicSource.ATTENTION_TOPICS,
        ProactiveTopicSource.MEMORY_RECALL,
    }
    assert result.expression_intent in {
        ExpressionIntent.NEW_TOPIC,
        ExpressionIntent.CASUAL_GREETING,
        ExpressionIntent.CASUAL_CHECKIN,
        ExpressionIntent.SPONTANEOUS_SHARING,
    }
    assert result.topic_transition != TopicTransition.CLOSE
    hints = map_selection_to_decision_hints(result)
    assert hints.get("topic", {}).get("transition") != TopicTransition.CLOSE.value


# 2. 两小时前的晚安，不强制延续旧话题
def test_recent_goodnight_only_allows_new_shares_or_greetings() -> None:
    inp = _base_input(
        recent_messages=[
            _msg("user", 2, "先睡了，晚安。"),
            _msg("companion", 2, "晚安。"),
        ],
        working_memory={
            "current_topic": "道别",
            "summary": "刚互道晚安",
            "open_threads": [],
        },
    )
    candidates = generate_topic_candidates(inp)
    sources = {item.source for item in candidates}
    assert ProactiveTopicSource.PREVIOUS_CONTEXT not in sources
    assert ProactiveTopicSource.SPONTANEOUS in sources or ProactiveTopicSource.SOCIAL_PING in sources

    result = select_proactive_topic(inp, candidates, rng=None)
    assert result.episode_closed
    assert result.previous_topic_rejected is False
    assert result.selected_source != ProactiveTopicSource.PREVIOUS_CONTEXT
    assert result.recommended_primary_action == DialogueAction.SHARE
    assert result.expression_intent != ExpressionIntent.CASUAL_CHECKIN


# 3. 存在未完成的重要事件，可自然回顾
def test_open_thread_can_drive_memory_recall() -> None:
    inp = _base_input(
        recent_messages=[_msg("user", 6, "明天面试，有点紧张。")],
        working_memory={
            "current_topic": "面试",
            "summary": "用户说明天面试",
            "open_threads": [{"title": "明天的面试", "status": "open"}],
        },
    )
    candidates = generate_topic_candidates(inp)
    recall = [c for c in candidates if c.source == ProactiveTopicSource.MEMORY_RECALL]
    assert recall, "应有 memory_recall 候选"
    assert any(c.conversational_value >= 0.6 for c in recall)

    result = select_proactive_topic(inp, candidates, rng=None)
    assert result.selected_source == ProactiveTopicSource.MEMORY_RECALL
    assert result.expression_intent in {
        ExpressionIntent.TOPIC_CONTINUATION,
        ExpressionIntent.CASUAL_CHECKIN,
    }


# 4. 没有值得延续的话题时，可以只发表情/颜文字类反应
def test_empty_topic_allows_react_social_ping() -> None:
    inp = _base_input(
        recent_messages=[],
        working_memory=None,
        persona_interests=[],
        attention_topics=[],
        memories=[],
    )
    candidates = generate_topic_candidates(inp)
    social = [c for c in candidates if c.source == ProactiveTopicSource.SOCIAL_PING]
    assert social
    assert any(c.topic in (None, "") for c in social)

    result = select_proactive_topic(inp, candidates, rng=None)
    assert result.selected_source == ProactiveTopicSource.SOCIAL_PING
    assert result.recommended_primary_action == DialogueAction.REACT
    assert result.expression_intent == ExpressionIntent.PLAYFUL_INTERACTION


# 5. 可以只发一句简单问候
def test_social_ping_can_be_casual_greeting() -> None:
    inp = _base_input(recent_messages=[], working_memory=None)
    candidates = generate_topic_candidates(inp)
    result = select_proactive_topic(
        inp,
        [c for c in candidates if c.source == ProactiveTopicSource.SOCIAL_PING],
        rng=None,
    )
    assert result.expression_intent == ExpressionIntent.CASUAL_GREETING
    assert result.recommended_primary_action in {DialogueAction.ASK, DialogueAction.SHARE, DialogueAction.REACT}
    assert result.topic in (None, "", "你好", "早上好", "下午好", "晚上好")


# 6. 人格兴趣可独立产生新话题（不依赖历史消息）
def test_persona_interest_generates_independent_candidate() -> None:
    inp = _base_input(
        recent_messages=[],
        working_memory=None,
        persona_interests=["攀岩", "黑胶唱片"],
        attention_topics=[],
        memories=[],
    )
    candidates = generate_topic_candidates(inp)
    persona = [c for c in candidates if c.source == ProactiveTopicSource.PERSONA_INTEREST]
    assert persona
    assert all(c.personality_fit >= 0.5 for c in persona)
    assert all("攀岩" in (c.topic or "") or "黑胶" in (c.topic or "") for c in persona)

    result = select_proactive_topic(inp, candidates, rng=None)
    assert result.selected_source == ProactiveTopicSource.PERSONA_INTEREST
    assert result.expression_intent == ExpressionIntent.SPONTANEOUS_SHARING
    assert result.topic_transition == TopicTransition.NEW_TOPIC


# 7. 连续三次主动联系不应机械围绕同一主题
def test_three_proactive_outreaches_trigger_repeat_penalty() -> None:
    topic = "昨晚的晚安"
    history = [
        _proactive_log(source=ProactiveTopicSource.PREVIOUS_CONTEXT, topic=topic, hours_ago=5),
        _proactive_log(source=ProactiveTopicSource.PREVIOUS_CONTEXT, topic=topic, hours_ago=3),
    ]
    inp = _base_input(recent_proactive_outreach=history)
    blocked = proactive_repeat_block(inp, topic=topic, source=ProactiveTopicSource.PREVIOUS_CONTEXT)
    assert blocked is not None

    candidates = generate_topic_candidates(inp)
    for item in candidates:
        if item.source == ProactiveTopicSource.PREVIOUS_CONTEXT and (item.topic or "") == topic:
            assert item.repetition_penalty >= 0.7

    third_history = history + [
        _proactive_log(source=ProactiveTopicSource.PREVIOUS_CONTEXT, topic=topic, hours_ago=1),
    ]
    inp_repeat = _base_input(recent_proactive_outreach=third_history)
    result = select_proactive_topic(inp_repeat, generate_topic_candidates(inp_repeat), rng=None)
    assert result.selected_source != ProactiveTopicSource.PREVIOUS_CONTEXT or result.topic != topic


# 8. 用户没有回应时，不应持续追问
def test_unanswered_proactive_blocks_checkin_chase() -> None:
    now = _NOW
    bursts = [
        ProactiveMessage("companion", now - timedelta(hours=2)),
        ProactiveMessage("companion", now - timedelta(hours=2) + timedelta(seconds=30)),
    ]
    assert frequency_block(bursts, now) is None
    inp = _base_input(
        proactive_message_history=bursts,
        recent_proactive_outreach=[
            {
                "created_at": (now - timedelta(hours=2)).isoformat(),
                "expression_intent": ExpressionIntent.CASUAL_CHECKIN.value,
                "primary_action": DialogueAction.ASK.value,
                "topic_label": "在干嘛",
            }
        ],
    )
    block = proactive_followup_block(inp)
    assert block is not None

    candidates = generate_topic_candidates(inp)
    result = select_proactive_topic(inp, candidates, rng=None)
    assert result.expression_intent != ExpressionIntent.CASUAL_CHECKIN
    assert DialogueAction.ASK not in {result.recommended_primary_action, *result.recommended_secondary_actions}


# 9. 可主动表达情绪而不附带问题
def test_emotional_expression_without_question() -> None:
    inp = _base_input(
        emotion_primary="tender",
        relationship_closeness_desire=0.82,
        recent_messages=[_msg("user", 30, "这周都在加班。")],
        working_memory=None,
    )
    candidates = generate_topic_candidates(inp)
    result = select_proactive_topic(inp, candidates, rng=None)
    assert result.expression_intent == ExpressionIntent.EMOTIONAL_EXPRESSION
    assert result.recommended_primary_action in {DialogueAction.SHARE, DialogueAction.REACT}
    assert DialogueAction.ASK not in result.recommended_secondary_actions


# 10. 人格 traits 应影响候选分数，而非强制任意场景选择不同
def test_persona_traits_shift_personality_fit_scores() -> None:
    attention = [{"title": "泡茶", "id": "1", "review_due": True}]
    reflective = _base_input(
        mbti_type="INFJ",
        persona_interests=[],
        core_traits={
            "interest_tendency": ["泡茶", "旧书静读"],
            "attention": ["安静相处", "倾听情绪细节"],
            "natural_behavior": ["先想清楚再开口"],
        },
        attention_topics=attention,
        recent_messages=[],
        working_memory=None,
    )
    outgoing = _base_input(
        mbti_type="ENFP",
        persona_interests=[],
        core_traits={
            "interest_tendency": ["即兴出游", "新鲜体验"],
            "natural_behavior": ["即兴分享突发念头", "轻松探索新鲜事物"],
            "communication_tendency": ["热情外向", "爱分享"],
        },
        attention_topics=attention,
        recent_messages=[],
        working_memory=None,
    )

    reflective_candidates = generate_topic_candidates(reflective)
    outgoing_candidates = generate_topic_candidates(outgoing)

    def top_fit(candidates: list[ProactiveTopicCandidate], source: ProactiveTopicSource) -> float:
        rows = [item.personality_fit for item in candidates if item.source == source]
        return max(rows) if rows else 0.0

    assert top_fit(reflective_candidates, ProactiveTopicSource.ATTENTION_TOPICS) > top_fit(
        outgoing_candidates, ProactiveTopicSource.ATTENTION_TOPICS
    )
    assert top_fit(outgoing_candidates, ProactiveTopicSource.SPONTANEOUS) > top_fit(
        reflective_candidates, ProactiveTopicSource.SPONTANEOUS
    )


# 候选结构完整性
def test_topic_candidate_has_required_scoring_fields() -> None:
    inp = _base_input()
    for item in generate_topic_candidates(inp):
        assert isinstance(item, ProactiveTopicCandidate)
        assert item.source in ProactiveTopicSource
        assert 0 <= item.relevance <= 1
        assert 0 <= item.freshness <= 1
        assert 0 <= item.personality_fit <= 1
        assert 0 <= item.emotional_fit <= 1
        assert 0 <= item.conversational_value <= 1
        assert 0 <= item.repetition_penalty <= 1
        assert item.created_at is not None


# 上下文模式：独立模式不强制突出上一轮话题
def test_independent_context_mode_after_closed_episode() -> None:
    inp = _base_input()
    mode = build_proactive_context_mode(inp)
    assert mode == ProactiveContextMode.INDEPENDENT

    continuation_inp = _base_input(
        working_memory={
            "current_topic": "面试准备",
            "summary": "用户刚说完还在改简历",
            "open_threads": [{"title": "简历", "status": "open"}],
        },
        recent_messages=[_msg("user", 0.5, "简历还差一段项目介绍。")],
    )
    assert build_proactive_context_mode(continuation_inp) == ProactiveContextMode.CONTINUATION


def test_cross_midnight_under_twenty_four_hours_is_a_new_local_day() -> None:
    zone = ZoneInfo("Asia/Shanghai")
    spoken = datetime(2026, 12, 11, 23, 30, tzinfo=zone)
    memory = {
        "current_topic": "面试准备",
        "summary": "还在改简历",
        "open_threads": [{"title": "简历", "status": "open"}],
    }
    crossed = _base_input(
        now=datetime(2026, 12, 12, 0, 10, tzinfo=zone),
        working_memory=memory,
        recent_messages=[{
            "sender_type": "user",
            "content": "简历还差一段项目介绍。",
            "created_at": spoken.isoformat(),
        }],
    )
    assert build_proactive_context_mode(crossed) == ProactiveContextMode.INDEPENDENT
    recall = [
        item for item in generate_topic_candidates(crossed)
        if item.source == ProactiveTopicSource.MEMORY_RECALL and item.topic == "简历"
    ]
    assert recall and recall[0].relevance == 0.78

    same_evening = _base_input(
        now=datetime(2026, 12, 11, 23, 50, tzinfo=zone),
        working_memory=memory,
        recent_messages=[{
            "sender_type": "user",
            "content": "简历还差一段项目介绍。",
            "created_at": datetime(2026, 12, 11, 23, 20, tzinfo=zone).isoformat(),
        }],
    )
    assert build_proactive_context_mode(same_evening) == ProactiveContextMode.CONTINUATION


def test_reconcile_blocks_stale_close_from_model() -> None:
    from app.modules.dialogue.domain.decision import DecisionMotivation, DecisionTopic
    from app.modules.dialogue.domain.suggestion import ModelDecisionSuggestion, SelfMotivation, UserNeed
    from app.modules.dialogue.services.proactive_topic_reconcile import reconcile_proactive_decision
    from decimal import Decimal

    inp = _base_input()
    candidates = generate_topic_candidates(inp)
    selection = select_proactive_topic(inp, candidates, rng=None)
    suggestion = ModelDecisionSuggestion(
        should_send=True,
        primary_action=DialogueAction.CLOSE,
        secondary_actions=[],
        motivation=DecisionMotivation(primary="收束"),
        user_need=UserNeed(summary="没有新的用户输入"),
        self_motivation=SelfMotivation(interest="没有", viewpoint="已道别", desire_to_express="晚安"),
        topic=DecisionTopic(transition=TopicTransition.CLOSE),
        confidence=Decimal("0.9"),
        reasoning_summary="继续晚安",
    )
    fixed, resolved, patches = reconcile_proactive_decision(suggestion, selection, candidates, inp)
    assert resolved.selected_source == selection.selected_source
    assert fixed.primary_action != DialogueAction.CLOSE
    assert patches.get("blocked_stale_close") or patches.get("corrected_historical_close")


def test_model_quiet_is_not_forced_to_speak() -> None:
    from app.modules.dialogue.domain.decision import DecisionMotivation, DecisionTopic
    from app.modules.dialogue.domain.suggestion import ModelDecisionSuggestion, SelfMotivation, UserNeed
    from app.modules.dialogue.domain.proactive import speak_when_user_is_absent
    from decimal import Decimal as D

    quiet = ModelDecisionSuggestion(
        should_send=False,
        primary_action=DialogueAction.QUIET,
        secondary_actions=[],
        motivation=DecisionMotivation(primary="这一轮不说话"),
        user_need=UserNeed(summary="没有新的用户输入"),
        self_motivation=SelfMotivation(
            interest="没有",
            viewpoint="没有必要开口",
            desire_to_express="保持安静",
        ),
        topic=DecisionTopic(transition=TopicTransition.NONE),
        confidence=D("0.900"),
        reasoning_summary="当前不适合主动打扰",
    )
    kept, gate = speak_when_user_is_absent(quiet)
    assert kept.primary_action == DialogueAction.QUIET
    assert kept.should_send is False
    assert gate["proactive_gate"] == "model_quiet"


def test_legacy_react_without_candidate_id_aligns_social_ping() -> None:
    from app.modules.dialogue.domain.decision import DecisionMotivation, DecisionTopic
    from app.modules.dialogue.domain.suggestion import ModelDecisionSuggestion, SelfMotivation, UserNeed
    from app.modules.dialogue.services.proactive_topic_reconcile import reconcile_proactive_decision
    from decimal import Decimal

    inp = _base_input(
        recent_messages=[],
        working_memory=None,
        persona_interests=["攀岩"],
        attention_topics=[],
        memories=[],
    )
    candidates = generate_topic_candidates(inp)
    rule = select_proactive_topic(inp, candidates, rng=None)
    suggestion = ModelDecisionSuggestion(
        should_send=True,
        primary_action=DialogueAction.REACT,
        secondary_actions=[],
        motivation=DecisionMotivation(primary="轻量触达"),
        user_need=UserNeed(summary="没有新的用户输入"),
        self_motivation=SelfMotivation(
            interest="没有",
            viewpoint="发个表情",
            desire_to_express="冒个泡",
        ),
        topic=DecisionTopic(transition=TopicTransition.NONE),
        confidence=Decimal("0.6"),
        reasoning_summary="无主题表情",
    )
    _fixed, resolved, patches = reconcile_proactive_decision(suggestion, rule, candidates, inp)
    assert resolved.selected_source == ProactiveTopicSource.SOCIAL_PING
    assert resolved.expression_intent == ExpressionIntent.PLAYFUL_INTERACTION
    if rule.selected_source != ProactiveTopicSource.SOCIAL_PING:
        assert patches.get("inferred_from_action") is True


def test_candidate_id_resolves_model_selection() -> None:
    from app.modules.dialogue.domain.decision import DecisionMotivation, DecisionTopic
    from app.modules.dialogue.domain.suggestion import ModelDecisionSuggestion, SelfMotivation, UserNeed
    from app.modules.dialogue.services.proactive_topic_reconcile import resolve_proactive_topic_selection
    from decimal import Decimal

    inp = _base_input(
        recent_messages=[],
        working_memory=None,
        persona_interests=["攀岩"],
        attention_topics=[],
        memories=[],
    )
    candidates = generate_topic_candidates(inp)
    rule = select_proactive_topic(inp, candidates, rng=None)
    model_pick = next(item for item in candidates if item.source == ProactiveTopicSource.PERSONA_INTEREST)
    suggestion = ModelDecisionSuggestion(
        should_send=True,
        primary_action=model_pick.suggested_primary_action or DialogueAction.SHARE,
        secondary_actions=[],
        motivation=DecisionMotivation(primary="分享"),
        user_need=UserNeed(summary="没有新的用户输入"),
        self_motivation=SelfMotivation(
            interest=model_pick.topic or "兴趣",
            viewpoint="想主动说",
            desire_to_express="分享兴趣",
        ),
        topic=DecisionTopic(transition=TopicTransition.NEW_TOPIC),
        proactive_topic_candidate_id=model_pick.candidate_id,
        confidence=Decimal("0.8"),
        reasoning_summary="选中候选",
    )
    resolved = resolve_proactive_topic_selection(suggestion, rule, candidates, inp)
    assert resolved.selected_source == model_pick.source
    assert resolved.expression_intent == model_pick.expression_intent


def test_selection_result_carries_audit_fields_for_dialogue_decisions() -> None:
    inp = _base_input()
    result: ProactiveTopicSelectionResult = select_proactive_topic(
        inp,
        generate_topic_candidates(inp),
        rng=None,
    )
    assert result.candidate_sources
    assert result.selected_source is not None
    assert result.selection_reason.strip()
    payload = result.model_dump(mode="json")
    for key in (
        "candidate_sources",
        "selected_source",
        "selected_topic_id",
        "expression_intent",
        "topic_transition",
        "selection_reason",
        "previous_topic_rejected",
    ):
        assert key in payload

def test_unanswered_question_in_actual_message_blocks_another_question() -> None:
    inp = _base_input(
        recent_messages=[
            _msg("user", 3, "这本小说才刚看到一半。"),
            _msg("companion", 2, "你喜欢里面哪个角色？"),
            _msg("companion", 1, "我刚泡了杯茶。"),
        ],
        recent_proactive_outreach=[],
        working_memory=None,
    )
    assert proactive_followup_block(inp) == "unanswered_checkin"
    assert proactive_followup_block(
        inp.model_copy(update={"recent_messages": [*inp.recent_messages, _msg("user", 0, "喜欢主角。")]})
    ) is None


def test_proactive_quiet_hours_end_at_eight_in_the_users_timezone() -> None:
    from app.modules.dialogue.domain.proactive import proactive_time_block

    before_midnight = datetime(2026, 12, 1, 15, 59, tzinfo=UTC)
    midnight = before_midnight + timedelta(minutes=1)
    zone = "Asia/Singapore"
    assert proactive_time_block(before_midnight, zone, "calm") is None
    assert proactive_time_block(midnight, zone, "calm") == "late_night"
    assert proactive_time_block(midnight, zone, "hurt") == "late_night"
    assert proactive_time_block(midnight, zone, "sadness") is None
    assert proactive_time_block(midnight + timedelta(hours=7, minutes=59), zone, "calm") == "late_night"
    assert proactive_time_block(midnight + timedelta(hours=7, minutes=59), zone, "sadness") is None
    assert proactive_time_block(midnight + timedelta(hours=8), zone, "calm") is None


def test_explicit_topic_end_excludes_matching_new_share() -> None:
    inp = _base_input(
        recent_messages=[_msg("user", 1, "面试的事就聊到这。")],
        working_memory={"current_topic": "面试", "open_threads": []},
        attention_topics=[{"title": "面试准备"}],
    )
    candidates = generate_topic_candidates(inp)
    result = select_proactive_topic(inp, candidates)
    assert result.episode_closed
    assert result.previous_topic_rejected is False
    assert all("面试" not in (item.topic or "") for item in candidates)
    assert result.recommended_primary_action == DialogueAction.SHARE


def test_proactive_good_morning_greeting_starts_at_eight() -> None:
    from zoneinfo import ZoneInfo

    morning = datetime(2026, 12, 1, 8, tzinfo=ZoneInfo("Asia/Singapore"))
    for now, expected in ((morning - timedelta(minutes=1), "你好"), (morning, "早上好")):
        candidates = generate_topic_candidates(_base_input(now=now))
        greeting = next(item for item in candidates if item.expression_intent == ExpressionIntent.CASUAL_GREETING)
        assert greeting.topic == expected
