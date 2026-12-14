from datetime import UTC, datetime
from decimal import Decimal

from app.modules.dialogue.domain.decision import DecisionMotivation, DecisionTopic
from app.modules.dialogue.domain.enums import DialogueAction, TopicTransition
from app.modules.dialogue.domain.outreach_hold import end_of_local_day
from app.modules.dialogue.domain.quiet_policy import (
    MAX_CONSECUTIVE_QUIET,
    BoundaryRecognition,
    ContactChange,
    ReplyLimit,
    align_user_closing,
    apply_quiet_gate,
    classify_user_boundary,
    requires_response,
    user_requests_silence,
)
from app.modules.dialogue.domain.suggestion import ModelDecisionSuggestion, SelfMotivation, UserNeed


def _quiet() -> ModelDecisionSuggestion:
    return ModelDecisionSuggestion(
        should_send=False,
        primary_action=DialogueAction.QUIET,
        motivation=DecisionMotivation(primary="想安静"),
        user_need=UserNeed(summary="用户说完了"),
        self_motivation=SelfMotivation(
            interest="没有",
            viewpoint="没有",
            desire_to_express="不说",
        ),
        topic=DecisionTopic(transition=TopicTransition.NONE),
        confidence=Decimal("0.5"),
        reasoning_summary="模型建议 Quiet",
    )


def _react() -> ModelDecisionSuggestion:
    return ModelDecisionSuggestion(
        should_send=True,
        primary_action=DialogueAction.REACT,
        motivation=DecisionMotivation(primary="接住"),
        user_need=UserNeed(summary="用户要睡了"),
        self_motivation=SelfMotivation(
            interest="没有",
            viewpoint="没有",
            desire_to_express="道一句晚安",
        ),
        topic=DecisionTopic(transition=TopicTransition.CONTINUE),
        confidence=Decimal("0.8"),
        reasoning_summary="用反应收尾",
    )


def test_user_closing_is_relabeled_close() -> None:
    updated, meta = align_user_closing(_react(), "今天就这样，我先睡了")
    assert updated.primary_action == DialogueAction.CLOSE
    assert updated.topic.transition == TopicTransition.CLOSE
    assert meta["from_action"] == "react"
    same, empty = align_user_closing(_react(), "我要是这会儿就睡，你会觉得扫兴吗")
    assert same.primary_action == DialogueAction.REACT
    assert empty == {}


def test_questions_and_greetings_require_response() -> None:
    assert requires_response("今天过得怎么样？")
    assert requires_response("你好")
    assert requires_response("我有点难过")
    assert requires_response("帮我听听这件事")
    assert not requires_response("我先安静一会儿")
    assert user_requests_silence("先别回我")


def test_question_cannot_stay_quiet() -> None:
    suggestion, meta = apply_quiet_gate(
        _quiet(),
        user_message="你怎么看这件事？",
        consecutive_quiet=0,
        user_triggered=True,
    )
    assert suggestion.primary_action == DialogueAction.RESPOND
    assert suggestion.should_send is True
    assert meta["quiet_gate"] == "forced_requires_response"


def test_laughter_cannot_stay_quiet() -> None:
    suggestion, meta = apply_quiet_gate(
        _quiet(),
        user_message="哈哈",
        consecutive_quiet=0,
        user_triggered=True,
    )
    assert suggestion.primary_action == DialogueAction.RESPOND
    assert meta["quiet_gate"] == "forced_requires_response"


def test_bare_acknowledgement_cannot_stay_quiet() -> None:
    suggestion, meta = apply_quiet_gate(
        _quiet(),
        user_message="哦",
        consecutive_quiet=0,
        user_triggered=True,
    )
    assert suggestion.primary_action == DialogueAction.RESPOND
    assert suggestion.should_send is True
    assert meta["quiet_gate"] == "forced_requires_response"


def test_consecutive_quiet_is_blocked() -> None:
    suggestion, meta = apply_quiet_gate(
        _quiet(),
        user_message="下雨了",
        consecutive_quiet=MAX_CONSECUTIVE_QUIET,
        user_triggered=True,
    )
    assert suggestion.primary_action == DialogueAction.QUIET
    assert suggestion.should_send is False
    assert meta["quiet_gate"] == "allowed"


def test_explicit_silence_request_allows_quiet() -> None:
    suggestion, meta = apply_quiet_gate(
        _quiet(),
        user_message="我先安静一会儿，先别回",
        consecutive_quiet=3,
        user_triggered=True,
    )
    assert suggestion.primary_action == DialogueAction.QUIET
    assert suggestion.should_send is False
    assert meta["quiet_gate"] == "allowed_silence_request"


def test_substantive_share_cannot_end_as_quiet() -> None:
    suggestion, meta = apply_quiet_gate(
        _quiet(),
        user_message="我觉得这部电影的结局其实在讲自我和解，而不是单纯的反转。",
        consecutive_quiet=0,
        user_triggered=True,
    )
    assert suggestion.primary_action == DialogueAction.RESPOND
    assert meta["quiet_gate"] == "forced_substantive_share"


def test_sending_decision_still_obeys_this_turn_silence() -> None:
    suggestion, meta = apply_quiet_gate(
        _react(),
        user_message="先别回",
        consecutive_quiet=0,
        user_triggered=True,
    )
    assert suggestion.primary_action == DialogueAction.QUIET
    assert suggestion.should_send is False
    assert meta["quiet_gate"] == "allowed_silence_request"
    assert meta["original_action"] == "react"
    assert meta["final_action"] == "quiet"
    assert "先别回" not in str(meta["boundary"])


def test_forced_reply_drops_the_old_focus() -> None:
    quiet = _quiet().model_copy(
        update={"topic": DecisionTopic(topic_id="旧焦点", transition=TopicTransition.CONTINUE)}
    )
    suggestion, meta = apply_quiet_gate(
        quiet,
        user_message="你怎么看这件事？",
        consecutive_quiet=0,
        user_triggered=True,
    )
    assert suggestion.primary_action == DialogueAction.RESPOND
    assert suggestion.topic.topic_id is None
    assert suggestion.resolved_intent is not None
    assert suggestion.resolved_intent.content_focus == "当前用户消息"
    assert suggestion.memory_references == []
    assert meta["quiet_gate"] == "forced_requires_response"


def test_closing_clears_topic_change_and_questions() -> None:
    suggestion = _react().model_copy(
        update={
            "secondary_actions": [DialogueAction.ASK],
            "topic": DecisionTopic(topic_id="旧题", transition=TopicTransition.NEW_TOPIC),
            "proactive_topic_candidate_id": "cand-1",
        }
    )
    updated, meta = apply_quiet_gate(
        suggestion,
        user_message="晚安",
        consecutive_quiet=0,
        user_triggered=True,
    )
    assert updated.primary_action == DialogueAction.CLOSE
    assert updated.secondary_actions == []
    assert updated.topic.transition == TopicTransition.CLOSE
    assert updated.topic.topic_id is None
    assert updated.proactive_topic_candidate_id is None
    assert meta["boundary"]["reply_limit"] == "close"


def test_boundary_kinds_stay_distinct() -> None:
    moment = datetime(2026, 12, 1, 15, 30, tzinfo=UTC)
    silence = classify_user_boundary("这条不用回", now=moment, timezone="Asia/Shanghai")
    assert silence.reply_limit == ReplyLimit.THIS_TURN_QUIET
    assert silence.contact_change == ContactChange.UNCHANGED
    contact = classify_user_boundary("先别联系我", now=moment, timezone="Asia/Shanghai")
    assert contact.contact_change == ContactChange.STOP_CONTACT
    assert contact.reply_limit == ReplyLimit.NONE
    quoted = classify_user_boundary("他说「先别回」", now=moment, timezone="Asia/Shanghai")
    assert quoted.explicit is False
    assert quoted.recognition == BoundaryRecognition.QUOTED
    hypothetical = classify_user_boundary("如果我说先别联系我", now=moment, timezone="Asia/Shanghai")
    assert hypothetical.explicit is False
    assert hypothetical.recognition == BoundaryRecognition.HYPOTHETICAL
    negated = classify_user_boundary("不是让你先别回", now=moment, timezone="Asia/Shanghai")
    assert negated.explicit is False
    assert negated.recognition == BoundaryRecognition.NEGATED
    answer = classify_user_boundary("别问了，直接告诉我", now=moment, timezone="Asia/Shanghai")
    assert answer.answer_without_asking is True
    assert answer.reply_limit == ReplyLimit.NONE
    assert answer.explicit is True
    assert classify_user_boundary("我回来了", now=moment, timezone="Asia/Shanghai").contact_change == ContactChange.UNCHANGED
    assert (
        classify_user_boundary("可以联系我了", now=moment, timezone="Asia/Shanghai").contact_change
        == ContactChange.RESUME
    )
    shanghai = classify_user_boundary("今天别找我", now=moment, timezone="Asia/Shanghai")
    new_york = classify_user_boundary("今天别找我", now=moment, timezone="America/New_York")
    assert shanghai.until == end_of_local_day(moment, "Asia/Shanghai")
    assert shanghai.until != new_york.until
    aside = classify_user_boundary("先这样放着也行，不勉强自己今晚写完。", now=moment, timezone="Asia/Shanghai")
    assert aside.explicit is False
    assert aside.reply_limit == ReplyLimit.NONE


def test_proactive_turns_are_not_forced() -> None:
    suggestion, meta = apply_quiet_gate(
        _quiet(),
        user_message=None,
        consecutive_quiet=5,
        user_triggered=False,
    )
    assert suggestion.primary_action == DialogueAction.QUIET
    assert meta == {}
