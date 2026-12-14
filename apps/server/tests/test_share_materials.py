import json
from datetime import UTC, datetime
from decimal import Decimal

from app.modules.dialogue.domain.context import final_send
from app.modules.dialogue.domain.context_builder import realization_messages
from app.modules.dialogue.domain.decision import DecisionMotivation, DecisionTopic
from app.modules.dialogue.domain.enums import DialogueAction, TopicTransition
from app.modules.dialogue.domain.persona_stance import apply_boundary_repair, reconcile_executed_intent
from app.modules.dialogue.domain.quiet_policy import apply_quiet_gate, with_executed_action
from app.modules.dialogue.domain.share_materials import align_share_selection, build_share_materials
from app.modules.dialogue.domain.speech_turn import build_turn_shape
from app.modules.dialogue.domain.suggestion import ModelDecisionSuggestion, SelfMotivation, UserNeed
from app.modules.dialogue.domain.topic_gate import apply_topic_constraint
from app.modules.memory.domain.topic_lifecycle import apply_topic_command, classify_topic_command


def test_current_topic_comes_first_and_a_new_interest_needs_permission() -> None:
    staying = build_share_materials(
        user_text="今天的面试还是没结果",
        current_topic="面试",
        evidence=[{"memory_id": "m1", "fact": "用户在准备面试"}],
        interests=["泡茶", "旧书"],
        recent_companion_texts=[],
        topic_states=[],
    )
    assert [item.source for item in staying] == ["current"]
    assert staying[0].evidence_ids == ("m1",)
    assert staying[0].opens_topic is False

    switching = build_share_materials(
        user_text="这个先放一放，聊点别的",
        current_topic="面试",
        evidence=[],
        interests=["泡茶", "旧书"],
        recent_companion_texts=["昨天已经说过泡茶"],
        topic_states=[],
    )
    assert [item.summary for item in switching] == ["面试", "旧书"]
    assert switching[1].opens_topic is True


def test_refused_topic_and_greetings_are_not_materials() -> None:
    now = datetime(2026, 12, 12, tzinfo=UTC)
    states = apply_topic_command([], classify_topic_command("别再提面试", current_topic=None), now)
    materials = build_share_materials(
        user_text="聊点别的吧",
        current_topic="面试",
        evidence=[{"memory_id": "m1", "fact": "用户下周面试"}],
        interests=["面试", "泡茶"],
        recent_companion_texts=[],
        topic_states=states,
    )
    assert [item.summary for item in materials] == ["泡茶"]
    assert build_share_materials(
        user_text="你好",
        current_topic=None,
        evidence=[],
        interests=["早上好"],
        recent_companion_texts=[],
        topic_states=[],
    ) == []


def test_a_mismatched_new_topic_returns_to_the_current_reply() -> None:
    materials = build_share_materials(
        user_text="今天有点累",
        current_topic="工作",
        evidence=[{"memory_id": "m1", "fact": "用户最近工作很多"}],
        interests=["泡茶"],
        recent_companion_texts=[],
        topic_states=[],
    )
    suggestion = _suggestion(
        DialogueAction.SHARE,
        topic=DecisionTopic(topic_id="泡茶", transition=TopicTransition.NEW_TOPIC),
        material_id="missing",
        interest="泡茶",
    )
    updated, audit = align_share_selection(suggestion, materials, user_text="今天有点累")
    assert updated.primary_action == DialogueAction.RESPOND
    assert updated.topic.transition == TopicTransition.NONE
    assert updated.share_material_id is None
    assert audit["rewrite_reason"] == "share_material_unknown"


def test_an_allowed_interest_is_a_new_topic_and_a_current_share_is_not() -> None:
    materials = build_share_materials(
        user_text="聊点别的",
        current_topic="工作",
        evidence=[{"memory_id": "m1", "fact": "用户喜欢在晚上泡茶"}],
        interests=["泡茶"],
        recent_companion_texts=[],
        topic_states=[],
    )
    interest = next(item for item in materials if item.opens_topic)
    suggestion = _suggestion(
        DialogueAction.SHARE,
        topic=DecisionTopic(topic_id="泡茶", transition=TopicTransition.NEW_TOPIC),
        material_id=interest.material_id,
        interest="泡茶",
        references=["m1", "other"],
    )
    updated, audit = align_share_selection(suggestion, materials, user_text="聊点别的")
    assert updated.topic.transition == TopicTransition.NEW_TOPIC
    assert updated.topic.topic_id == "泡茶"
    assert updated.memory_references == ["m1"]
    assert audit["opens_topic"] is True

    current = next(item for item in materials if not item.opens_topic)
    staying = _suggestion(
        DialogueAction.SHARE,
        topic=DecisionTopic(transition=TopicTransition.NONE),
        material_id=current.material_id,
        interest="没有",
    )
    kept, _ = align_share_selection(staying, materials, user_text="聊点别的")
    assert kept.topic.transition == TopicTransition.NONE
    assert kept.primary_action == DialogueAction.SHARE


def test_respond_drops_an_extra_share_id_and_keeps_approved_evidence() -> None:
    question = "我以前说过喜欢什么电影"
    evidence = [
        {"memory_id": "m-horror", "fact": "用户觉得恐怖片最有意思", "status": "valid"},
        {"memory_id": "m-scifi", "fact": "用户觉得科幻片也很有意思", "status": "valid"},
    ]
    materials = build_share_materials(
        user_text=question,
        current_topic=None,
        evidence=evidence,
        interests=["泡茶"],
        recent_companion_texts=[],
        topic_states=[],
    )
    focus = "用户喜欢的电影"
    for material_id in ("s1", "missing"):
        planned = _movie_reply(material_id, focus, ["m-horror", "m-scifi"])
        gated, _topic_audit = apply_topic_constraint(
            planned, [], question, current_topic=None, evidence=evidence,
        )
        cleared, audit = align_share_selection(gated, materials, user_text=question)
        repaired, _boundary = apply_boundary_repair(cleared, question)
        aligned, intent_audit = reconcile_executed_intent(planned, repaired, evidence=evidence)
        assert audit["rewrite_reason"] == "share_material_unused"
        assert aligned.primary_action == DialogueAction.RESPOND
        assert aligned.share_material_id is None
        assert aligned.memory_references == ["m-horror", "m-scifi"]
        assert aligned.resolved_intent is not None
        assert aligned.resolved_intent.content_focus == focus
        assert aligned.resolved_intent.selected_motivation == "回答电影偏好"
        assert aligned.self_motivation.interest == "没有"
        assert intent_audit["intent_consistency"] == "validated"
        expressed = json.loads(realization_messages(
            aligned,
            [{"sender_type": "user", "content": question}],
            immediate_facts=[{"content": question, "source": "current_message"}],
            memory_evidence=evidence,
            turn_shape=build_turn_shape("respond", question),
        )[1].content)
        facts = [item["fact"] for item in expressed["memory_evidence"]]
        assert "用户觉得恐怖片最有意思" in facts
        assert "用户觉得科幻片也很有意思" in facts
        assert expressed["decision"]["content_focus"] == focus

    share = _movie_reply("s1", focus, ["m-horror"]).model_copy(update={
        "primary_action": DialogueAction.SHARE,
        "self_motivation": SelfMotivation(interest="泡茶", viewpoint="想说茶", desire_to_express="说茶"),
        "topic": DecisionTopic(topic_id="泡茶", transition=TopicTransition.NONE),
    })
    rewritten, share_audit = align_share_selection(share, materials, user_text=question)
    assert share_audit["rewrite_reason"] == "share_material_mismatch"
    assert rewritten.memory_references == []
    assert rewritten.primary_action == DialogueAction.RESPOND

    now = datetime(2026, 12, 12, tzinfo=UTC)
    refused = apply_topic_command([], classify_topic_command("别再提面试", current_topic=None), now)
    mixed = [*evidence, {"memory_id": "m-job", "fact": "用户下周面试", "status": "valid"}]
    blocked = _movie_reply("s1", focus, ["m-horror", "m-job"])
    gated, gate_audit = apply_topic_constraint(
        blocked, refused, question, current_topic=None, evidence=mixed,
    )
    assert gate_audit["topic_gate"] == "clear"
    assert gated.memory_references == ["m-horror"]
    kept, _audit = align_share_selection(gated, materials, user_text=question)
    assert kept.memory_references == ["m-horror"]
    assert kept.resolved_intent is not None
    assert kept.resolved_intent.content_focus == focus


def test_share_fallback_answers_an_explicit_memory_question_from_matching_evidence() -> None:
    question = "我以前说过喜欢什么电影"
    focus = "转述记忆中的用户电影偏好"
    horror = {"memory_id": "m-horror", "fact": "用户觉得恐怖片最有意思", "status": "valid"}
    evidence = [
        horror,
        {"memory_id": "m-comedy", "fact": "用户觉得喜剧片也不错", "status": "valid"},
        {"memory_id": "m-cat", "fact": "用户家的猫叫核桃", "status": "valid"},
        {"memory_id": "m-guess", "fact": "用户觉得恐怖片最有意思", "status": "uncertain", "is_inference": True},
    ]
    now = datetime(2026, 12, 12, tzinfo=UTC)
    refused = apply_topic_command([], classify_topic_command("别再提喜剧", current_topic=None), now)
    materials = build_share_materials(
        user_text=question,
        current_topic=None,
        evidence=evidence,
        interests=["泡茶"],
        recent_companion_texts=[],
        topic_states=refused,
    )
    assert [item.evidence_ids for item in materials if item.material_id == "s1"] == [()]
    planned = _memory_share(focus, ["m-horror"])
    gated, gate = apply_quiet_gate(
        planned, user_message=question, consecutive_quiet=0, user_triggered=True, now=now,
    )
    assert gate["original_action"] == "share"
    assert gate["final_action"] == "share"
    cleared, audit = align_share_selection(
        gated, materials, user_text=question, evidence=evidence, topic_states=refused,
    )
    assert audit["rewrite_reason"] == "share_evidence_mismatch"
    repaired, _boundary = apply_boundary_repair(cleared, question)
    aligned, _intent_audit = reconcile_executed_intent(planned, repaired, evidence=evidence)
    assert aligned.primary_action == DialogueAction.RESPOND
    assert aligned.topic.transition != TopicTransition.NEW_TOPIC
    assert aligned.share_material_id is None
    assert aligned.memory_references == ["m-horror"]
    assert aligned.resolved_intent is not None
    assert aligned.resolved_intent.content_focus == focus
    assert aligned.resolved_intent.selected_motivation == "recall_memory"
    expressed = json.loads(realization_messages(
        aligned,
        [{"sender_type": "user", "content": question}],
        immediate_facts=[{"content": question, "source": "current_message"}],
        memory_evidence=evidence,
        turn_shape=build_turn_shape("respond", question),
    )[1].content)
    facts = [item["fact"] for item in expressed["memory_evidence"]]
    assert facts == ["用户觉得恐怖片最有意思"]
    action, _should_send = final_send(aligned)
    validation = with_executed_action({**gate, **audit}, action)
    assert validation["original_action"] == "share"
    assert validation["final_action"] == "respond"

    unmatched = [item for item in evidence if item["memory_id"] != "m-horror"]
    dropped, dropped_audit = align_share_selection(
        planned, materials, user_text=question, evidence=unmatched, topic_states=refused,
    )
    assert dropped_audit["rewrite_reason"] == "share_evidence_mismatch"
    assert dropped.primary_action == DialogueAction.RESPOND
    assert dropped.memory_references == []


def test_pure_share_does_not_allow_a_question() -> None:
    opened = "家里又来电话了，开口就是催"
    assert build_turn_shape("respond", opened).max_questions == 1
    assert build_turn_shape("share", opened).max_questions == 0
    assert build_turn_shape("ask", opened).max_questions == 1


def _memory_share(focus: str, references: list[str]) -> ModelDecisionSuggestion:
    return ModelDecisionSuggestion(
        should_send=True,
        primary_action=DialogueAction.SHARE,
        secondary_actions=[],
        motivation=DecisionMotivation(primary="转述记得的偏好"),
        user_need=UserNeed(summary="在问以前说过的喜好"),
        self_motivation=SelfMotivation(interest="没有", viewpoint="按记得的说", desire_to_express="转述这一条"),
        topic=DecisionTopic(transition=TopicTransition.NONE),
        share_material_id="s1",
        confidence=Decimal("0.8"),
        reasoning_summary="用分享转述已经记得的偏好",
        memory_references=references,
        resolved_intent={
            "communicative_goal": "share",
            "selected_motivation": "recall_memory",
            "content_focus": focus,
        },
    )


def _movie_reply(material_id: str, focus: str, references: list[str]) -> ModelDecisionSuggestion:
    return ModelDecisionSuggestion(
        should_send=True,
        primary_action=DialogueAction.RESPOND,
        secondary_actions=[],
        motivation=DecisionMotivation(primary="回答已经记得的偏好"),
        user_need=UserNeed(summary="在问以前说过的电影"),
        self_motivation=SelfMotivation(interest="没有", viewpoint="按记得的说", desire_to_express="回答这一问"),
        topic=DecisionTopic(topic_id=focus, transition=TopicTransition.NONE),
        share_material_id=material_id,
        confidence=Decimal("0.8"),
        reasoning_summary="用已经采用的电影偏好回答",
        memory_references=references,
        resolved_intent={
            "communicative_goal": "respond",
            "selected_motivation": "回答电影偏好",
            "content_focus": focus,
        },
    )


def _suggestion(
    action: DialogueAction,
    *,
    topic: DecisionTopic,
    material_id: str | None,
    interest: str,
    references: list[str] | None = None,
) -> ModelDecisionSuggestion:
    return ModelDecisionSuggestion(
        should_send=True,
        primary_action=action,
        secondary_actions=[],
        motivation=DecisionMotivation(primary="分享"),
        user_need=UserNeed(summary="想听一点别的"),
        self_motivation=SelfMotivation(interest=interest, viewpoint="有一点想说的", desire_to_express="说这一件"),
        topic=topic,
        share_material_id=material_id,
        confidence=Decimal("0.8"),
        reasoning_summary="想分享一件相关的事",
        memory_references=references or [],
        resolved_intent={
            "communicative_goal": "share",
            "selected_motivation": "分享",
            "content_focus": interest,
        },
    )
