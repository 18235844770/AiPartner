from datetime import UTC, datetime, timedelta
from decimal import Decimal

from app.modules.dialogue.domain.decision import DecisionMotivation, DecisionTopic
from app.modules.audio.domain.expression import UtteranceTone
from app.modules.dialogue.domain.enums import DialogueAction, SelfMotivationKind, TopicTransition
from app.modules.dialogue.domain.exchange_budget import (
    ListeningWindow,
    apply_exchange_budget,
    detect_listening,
)
from app.modules.dialogue.domain.expression_decoration import decorate_reply
from app.modules.dialogue.domain.proactive import ProactiveMessage
from app.modules.dialogue.domain.quiet_policy import apply_quiet_gate
from app.modules.dialogue.domain.send_guard import locked_proactive_quota
from app.modules.dialogue.domain.speech_turn import build_turn_shape, prefer_plain_when_hard
from app.modules.dialogue.domain.suggestion import ModelDecisionSuggestion, ResolvedIntent, SelfMotivation, UserNeed
from app.modules.state.domain.enums import InteractionEnergy

NOW = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)


def _reply(mode: str | None = None, *, action: DialogueAction = DialogueAction.RESPOND) -> ModelDecisionSuggestion:
    return ModelDecisionSuggestion(
        should_send=action != DialogueAction.QUIET,
        primary_action=action,
        motivation=DecisionMotivation(primary="接住"),
        user_need=UserNeed(summary="用户还在说", exchange_mode=mode),
        self_motivation=SelfMotivation(interest="没有", viewpoint="没有", desire_to_express="听着"),
        topic=DecisionTopic(transition=TopicTransition.NEW_TOPIC, topic_id="旧话题"),
        confidence=Decimal("0.6"),
        reasoning_summary="先按用户这句话来",
    )


def test_pause_does_not_override_a_pending_question() -> None:
    paused = _reply("pause", action=DialogueAction.QUIET)
    asked, meta = apply_quiet_gate(
        paused, user_message="你觉得呢？", consecutive_quiet=1, user_triggered=True,
    )
    assert asked.primary_action == DialogueAction.RESPOND
    assert meta["quiet_gate"] == "forced_requires_response"
    final, shape, audit = apply_exchange_budget(
        asked, "你觉得呢？", listening=ListeningWindow(False, False),
    )
    assert final.should_send is True
    assert audit["exchange_mode"] == "normal"
    assert shape.max_questions >= 0

    particle, quiet_meta = apply_quiet_gate(
        paused, user_message="嗯", consecutive_quiet=0, user_triggered=True,
    )
    assert particle.primary_action == DialogueAction.QUIET
    assert quiet_meta["quiet_gate"] == "allowed"
    held, held_shape, _audit = apply_exchange_budget(
        particle, "嗯", listening=ListeningWindow(False, False),
    )
    assert held.should_send is False
    assert held_shape.max_bubbles == 0


def test_listening_allows_one_confirm_then_stays_quiet() -> None:
    cue = [{"sender_type": "user", "content": "先听我说完"}]
    window = detect_listening(cue, NOW)
    assert window.active is True and window.confirm_allowed is True
    confirmed, shape, audit = apply_exchange_budget(_reply(), "先听我说完", listening=window)
    assert confirmed.primary_action == DialogueAction.RESPOND
    assert confirmed.topic.transition == TopicTransition.NONE
    assert confirmed.secondary_actions == []
    assert audit["exchange"] == "listen_confirm"
    assert shape.max_sentences == 1
    assert shape.max_questions == 0
    assert shape.max_bubbles == 1
    assert shape.allow_expansion is False
    assert shape.allow_decoration is False

    later = [
        {"sender_type": "user", "content": "先听我说完"},
        {"sender_type": "companion", "content": "我听着"},
        {"sender_type": "user", "content": "然后他就挂了"},
    ]
    quiet, quiet_shape, quiet_audit = apply_exchange_budget(
        _reply(), "然后他就挂了", listening=detect_listening(later, NOW),
    )
    assert quiet.should_send is False
    assert quiet.resolved_intent is None
    assert quiet_shape.max_bubbles == 0
    assert quiet_audit["exchange"] == "listening"


def test_question_or_yield_or_age_ends_the_listening_window() -> None:
    asked = [
        {"sender_type": "user", "content": "先听我说完"},
        {"sender_type": "user", "content": "你怎么看"},
    ]
    assert detect_listening(asked, NOW).active is False
    yielded = [{"sender_type": "user", "content": "先听我说完，你说吧"}]
    assert detect_listening(yielded, NOW).active is False
    old = [{
        "sender_type": "user",
        "content": "先听我说完",
        "created_at": (NOW - timedelta(minutes=31)).isoformat(),
    }]
    assert detect_listening(old, NOW).active is False
    missing_time = [{"sender_type": "user", "content": "你先听着", "created_at": None}]
    assert detect_listening(missing_time, NOW).active is True


def test_quoted_question_does_not_end_the_listening_window() -> None:
    quoted = [
        {"sender_type": "user", "content": "先听我说完"},
        {"sender_type": "user", "content": "她问我『你为什么迟到？』"},
    ]
    window = detect_listening(quoted, NOW)
    assert window.active is True
    assert window.confirm_allowed is True
    nested = [
        {"sender_type": "user", "content": "先听我说完"},
        {"sender_type": "user", "content": "她说「你说吧」"},
    ]
    assert detect_listening(nested, NOW).active is True
    outside = [
        {"sender_type": "user", "content": "先听我说完"},
        {"sender_type": "user", "content": "她问我『你为什么迟到？』，你怎么看？"},
    ]
    assert detect_listening(outside, NOW).active is False


def test_ordinary_shape_keeps_its_sentence_budget() -> None:
    shape = build_turn_shape("respond", "家里又来电话了，开口就是催")
    assert shape.max_sentences == 2
    assert shape.max_bubbles == 3
    assert shape.allow_expansion is True
    brief = build_turn_shape("respond", "家里又来电话了，开口就是催", exchange_mode="brief")
    assert brief.max_sentences == 1
    assert brief.max_bubbles == 1
    assert brief.allow_expansion is False


def test_first_bubble_quota_sees_a_turn_that_already_finished() -> None:
    recent = [ProactiveMessage(sender_type="companion", created_at=NOW - timedelta(minutes=1))]
    assert locked_proactive_quota(
        recent, NOW, InteractionEnergy.NORMAL,
        other_decision_count=0, daily_budget=3, budget_enabled=False,
    ) == "too_recent"
    assert locked_proactive_quota(
        [], NOW, InteractionEnergy.QUIET,
        other_decision_count=0, daily_budget=3, budget_enabled=False,
    ) == "energy_quiet"
    assert locked_proactive_quota(
        [], NOW, InteractionEnergy.NORMAL,
        other_decision_count=3, daily_budget=3, budget_enabled=True,
    ) == "daily_budget"
    assert locked_proactive_quota(
        [], NOW, InteractionEnergy.NORMAL,
        other_decision_count=2, daily_budget=3, budget_enabled=True,
    ) is None


def test_decoration_drops_when_listening_or_a_hard_check_fails() -> None:
    plain = decorate_reply(
        "我听着",
        mbti_type="INFJ",
        emotion="calm",
        action="respond",
        user_text="先听我说完",
        allow_decoration=False,
    )
    assert plain == "我听着"
    assert prefer_plain_when_hard("我听着", "我听着 😊", ["这一轮不问"]) == "我听着"
    assert prefer_plain_when_hard("我听着", "我听着 😊", ["使用了套话「接住了」"]) == "我听着 😊"
    firm = _reply().model_copy(update={
        "self_motivation": SelfMotivation(
            kind=SelfMotivationKind.EXPRESS_GRIEVANCE,
            interest="这件事",
            viewpoint="这样不对",
            desire_to_express="说清楚",
        ),
        "resolved_intent": ResolvedIntent(
            communicative_goal="把不满说清楚",
            selected_motivation="自己的不满",
            content_focus="刚才那件事",
            utterance_tone=UtteranceTone.FIRM,
        ),
    })
    _kept, firm_shape, _audit = apply_exchange_budget(
        firm, "你刚才那样说很过分", listening=ListeningWindow(False, False),
    )
    assert firm_shape.allow_decoration is False
