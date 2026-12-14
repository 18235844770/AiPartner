from datetime import UTC, datetime

from app.modules.dialogue.domain.decision import DecisionMotivation, DecisionTopic
from app.modules.dialogue.domain.enums import DialogueAction, TopicTransition
from app.modules.dialogue.domain.suggestion import ModelDecisionSuggestion, SelfMotivation, UserNeed
from app.modules.dialogue.domain.topic_gate import apply_topic_constraint
from app.modules.memory.domain.placement import next_topic_label
from app.modules.memory.domain.topic_lifecycle import (
    TopicAuthorization,
    apply_topic_command,
    classify_topic_command,
    evidence_blocked,
    explicit_topic_block,
    note_user_mention,
    topic_admission,
    topic_expressed,
    transition_topics,
)


def test_named_refusal_is_kept_when_there_is_no_previous_label() -> None:
    now = datetime(2026, 12, 12, tzinfo=UTC)
    command = classify_topic_command("别再提面试", current_topic=None)
    states = apply_topic_command([], command, now)
    assert command.kind == "reject"
    assert states[0]["summary"] == "面试"
    assert states[0]["status"] == "rejected"
    assert states[0]["restriction"] == "until_resume"
    assert "别再提" not in str(states)


def test_casual_reply_does_not_reopen_a_refusal() -> None:
    now = datetime(2026, 12, 12, tzinfo=UTC)
    refused = apply_topic_command([], classify_topic_command("别再提面试", current_topic=None), now)
    reopened = transition_topics(refused, "别的事", "面试", "new_topic", now, user_spoke=True)
    row = next(item for item in reopened if item["summary"] == "面试")
    assert row["status"] == "rejected"
    assert topic_admission(reopened, "面试").allowed is False
    resumed = apply_topic_command(reopened, classify_topic_command("可以再聊面试", current_topic=None), now)
    assert topic_admission(resumed, "面试", authorization=TopicAuthorization.NONE).allowed is True


def test_fuzzy_overlap_blocks_a_candidate_but_does_not_lift_the_refusal() -> None:
    now = datetime(2026, 12, 12, tzinfo=UTC)
    states = apply_topic_command([], classify_topic_command("以后别提面试", current_topic=None), now)
    blocked = topic_admission(states, "面试准备")
    assert blocked.allowed is False
    assert blocked.fuzzy is True
    assert blocked.matched_key is None
    casual = classify_topic_command("随便", current_topic="别的事")
    assert casual.kind == "none"
    assert topic_admission(states, "面试", authorization=casual.authorization).reason == "refused"


def test_one_answer_does_not_clear_the_refusal() -> None:
    now = datetime(2026, 12, 12, tzinfo=UTC)
    command = classify_topic_command("就这一次，别再提面试", current_topic=None)
    states = apply_topic_command([], command, now)
    assert command.authorization == TopicAuthorization.THIS_TURN_ANSWER
    assert states[0]["status"] == "rejected"
    assert topic_admission(states, "面试", authorization=command.authorization).reason == "answer_once"
    assert topic_admission(states, "面试").reason == "refused"


def test_quotes_hypotheses_and_negation_are_not_commands() -> None:
    assert classify_topic_command("他说「别再提面试」", current_topic=None).kind == "none"
    assert classify_topic_command("如果我说别再提面试", current_topic=None).kind == "none"
    assert classify_topic_command("不是让你别再提面试", current_topic=None).kind == "none"


def test_close_and_shelve_stay_distinct_from_refusal() -> None:
    now = datetime(2026, 12, 12, tzinfo=UTC)
    closed = apply_topic_command([], classify_topic_command("不聊这个了", current_topic="面试"), now)
    shelved = apply_topic_command([], classify_topic_command("这个先放一放", current_topic="旅行"), now)
    assert closed[0]["status"] == "closed"
    assert closed[0]["restriction"] is None
    assert shelved[0]["restriction"] == "shelved"
    assert topic_admission(closed, "面试").reason == "closed"
    assert topic_admission(shelved, "旅行").reason == "shelved"
    mentioned = note_user_mention(closed, "面试", now)
    assert next(item for item in mentioned if item["summary"] == "面试")["status"] == "active"


def test_refusals_survive_the_ordinary_limit() -> None:
    now = datetime(2026, 12, 12, tzinfo=UTC)
    states = apply_topic_command([], classify_topic_command("别再提面试", current_topic=None), now)
    for index in range(40):
        states = transition_topics(states, None, f"话题{index}", "new_topic", now)
    assert any(item["summary"] == "面试" and item["status"] == "rejected" for item in states)
    assert sum(item["status"] != "rejected" and item.get("restriction") != "shelved" for item in states) <= 32


def test_blank_new_topic_does_not_rewrite_the_old_label() -> None:
    assert next_topic_label("架构", "new_topic", "  ") is None
    assert topic_expressed("泡茶", "我刚泡了茶，想跟你说。") is False
    assert topic_expressed("泡茶", "泡茶这件事我还想再说一句。") is True


def test_refused_evidence_is_filtered_for_the_turn_only() -> None:
    now = datetime(2026, 12, 12, tzinfo=UTC)
    states = apply_topic_command([], classify_topic_command("别再提面试", current_topic=None), now)
    command = classify_topic_command("今天天气不错", current_topic="天气")
    assert evidence_blocked("用户下周要去面试", states, command) is True
    answer = classify_topic_command("就这一次，别再提面试", current_topic=None)
    assert evidence_blocked("用户下周要去面试", states, answer) is False


def test_embedded_alias_is_blocked_and_authorization_covers_one_target() -> None:
    states = [
        {
            "summary": "数学竞赛",
            "semantic_key": "数学竞赛",
            "aliases": ["奥数"],
            "status": "rejected",
            "restriction": "until_resume",
        },
        {
            "summary": "面试",
            "semantic_key": "面试",
            "status": "rejected",
            "restriction": "until_resume",
        },
    ]
    assert explicit_topic_block(states, "奥数") == "topic_refused"
    assert explicit_topic_block(states, "我想说奥数的一件事") == "topic_refused"
    assert explicit_topic_block(
        states,
        "我想说奥数的一件事",
        authorization=TopicAuthorization.THIS_TURN_ANSWER,
        authorized_target="奥数",
    ) is None
    assert explicit_topic_block(
        states,
        "我想说奥数，也想说面试",
        authorization=TopicAuthorization.THIS_TURN_ANSWER,
        authorized_target="奥数",
    ) == "topic_refused"
    assert explicit_topic_block(
        states,
        "我想说奥数的一件事",
        authorization=TopicAuthorization.THIS_TURN_ANSWER,
        authorized_target="面试",
    ) == "topic_refused"


def test_send_blocks_an_explicit_hit_and_allows_one_answer() -> None:
    now = datetime(2026, 12, 12, tzinfo=UTC)
    states = apply_topic_command([], classify_topic_command("别再提面试", current_topic=None), now)
    assert explicit_topic_block(states, "面试后来怎么样了") == "topic_refused"
    answer = classify_topic_command("就这一次，别再提面试", current_topic=None)
    assert explicit_topic_block(
        states, "面试后来怎么样了", authorization=answer.authorization, authorized_target=answer.target,
    ) is None


def test_illegal_focus_is_cleared_without_a_replacement_topic() -> None:
    now = datetime(2026, 12, 12, tzinfo=UTC)
    states = apply_topic_command([], classify_topic_command("别再提面试", current_topic=None), now)
    suggestion = ModelDecisionSuggestion(
        should_send=True,
        primary_action=DialogueAction.SHARE,
        secondary_actions=[],
        motivation=DecisionMotivation(primary="分享"),
        user_need=UserNeed(summary="随便聊聊"),
        self_motivation=SelfMotivation(interest="面试", viewpoint="没有", desire_to_express="想继续"),
        topic=DecisionTopic(topic_id="面试", transition=TopicTransition.NEW_TOPIC),
        confidence=1,
        reasoning_summary="接着面试说",
        memory_references=["m1"],
        resolved_intent={
            "communicative_goal": "share",
            "selected_motivation": "分享",
            "content_focus": "面试进展",
        },
    )
    updated, audit = apply_topic_constraint(
        suggestion,
        states,
        "随便",
        current_topic="别的事",
        evidence=[{"memory_id": "m1", "fact": "用户下周要去面试"}],
    )
    assert updated.topic.topic_id is None
    assert updated.topic.transition == TopicTransition.NONE
    assert updated.memory_references == []
    assert updated.resolved_intent is not None
    assert updated.resolved_intent.content_focus == "当前用户消息"
    assert audit["rewrite_reason"] == "topic_refused"
