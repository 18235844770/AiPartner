import json
from decimal import Decimal

from app.modules.dialogue.domain.context_builder import decision_system_prompt, realization_messages, realization_system_prompt
from app.modules.dialogue.domain.decision import DecisionMotivation, DecisionTopic
from app.modules.dialogue.domain.enums import DialogueAction, SelfMotivationKind, TopicTransition
from app.modules.dialogue.domain.persona_stance import apply_boundary_repair, reconcile_executed_intent
from app.modules.dialogue.domain.suggestion import (
    EmotionalMotivation,
    ModelDecisionSuggestion,
    RelationshipMotivation,
    ResolvedIntent,
    SelfMotivation,
    UserNeed,
)


def test_empathy_is_not_delivered_unless_the_motive_is_selected() -> None:
    parked = _suggestion(
        emotion="委屈",
        selected="回应当前消息",
        supporting=[],
        deferred=["委屈"],
    )
    brief = _brief(parked)
    assert "emotional_motivation" not in brief["decision"]

    chosen = _suggestion(
        emotion="委屈",
        selected="回应当前消息",
        supporting=["委屈"],
        deferred=[],
        ownership="self",
    )
    delivered = _brief(chosen)["decision"]
    assert delivered["emotional_motivation"]["ownership"] == "self"
    assert delivered["viewpoint"] == "这件事我有不同看法"
    assert "理解感受和是否认同结论分开" in decision_system_prompt()
    assert "只实现已经选中的感受" in realization_system_prompt()


def test_a_rejected_boundary_does_not_become_a_relationship_repair() -> None:
    suggestion = _suggestion(
        relationship=SelfMotivationKind.SEEK_CONNECTION,
        reason="想把关系修复一下",
        kind=SelfMotivationKind.SEEK_CONNECTION,
    )
    blocked, audit = apply_boundary_repair(suggestion, "先别联系我")
    assert blocked.relationship_motivation is None
    assert blocked.self_motivation.kind == SelfMotivationKind.NONE
    assert audit["relationship_repair"] == "blocked_by_boundary"

    ordinary, quiet = apply_boundary_repair(suggestion, "今天有点累")
    assert ordinary.relationship_motivation is not None
    assert quiet == {}


def test_shrinking_the_budget_keeps_the_stance() -> None:
    planned = _suggestion(secondary=[DialogueAction.ASK], tone="firm", focus="换工作这件事")
    executed = planned.model_copy(update={"secondary_actions": []})
    updated, audit = reconcile_executed_intent(planned, executed)
    assert audit["intent_consistency"] == "budget_reduced"
    assert updated.resolved_intent is not None
    assert updated.resolved_intent.utterance_tone.value == "firm"
    assert updated.resolved_intent.content_focus == "换工作这件事"
    assert updated.resolved_intent.supporting_motivations == ["补充一点"]
    assert updated.self_motivation.viewpoint == "这件事我有不同看法"


def test_changing_focus_rebinds_evidence_and_drops_an_unsourced_experience() -> None:
    planned = _suggestion(
        action=DialogueAction.SHARE,
        focus="旧话题",
        viewpoint="我昨晚自己去过那家店",
        kind=SelfMotivationKind.SHARE_EXPERIENCE,
        references=["old"],
    )
    executed = planned.model_copy(update={
        "primary_action": DialogueAction.RESPOND,
        "topic": DecisionTopic(transition=TopicTransition.NONE),
        "resolved_intent": planned.resolved_intent.model_copy(update={"content_focus": "当前用户消息"}) if planned.resolved_intent else None,
    })
    updated, audit = reconcile_executed_intent(
        planned,
        executed,
        evidence=[{"memory_id": "old", "fact": "上周的安排已经结束"}, {"memory_id": "keep", "fact": "下周还有一场会面"}],
    )
    assert audit["intent_consistency"] == "reconciled"
    assert updated.resolved_intent is not None
    assert updated.resolved_intent.content_focus == "当前用户消息"
    assert updated.resolved_intent.utterance_tone.value == "firm"
    assert updated.resolved_intent.supporting_motivations == []
    assert updated.memory_references == []
    assert updated.self_motivation.kind == SelfMotivationKind.NONE
    assert updated.self_motivation.viewpoint == "没有"


def _brief(suggestion: ModelDecisionSuggestion) -> dict[str, object]:
    return json.loads(realization_messages(suggestion, [])[-1].content)


def _suggestion(
    *,
    emotion: str | None = None,
    selected: str = "说出自己的看法",
    supporting: list[str] | None = None,
    deferred: list[str] | None = None,
    ownership: str = "empathic",
    relationship: SelfMotivationKind | None = None,
    reason: str | None = None,
    secondary: list[DialogueAction] | None = None,
    tone: str = "firm",
    focus: str = "这件事",
    action: DialogueAction = DialogueAction.RESPOND,
    viewpoint: str = "这件事我有不同看法",
    kind: SelfMotivationKind = SelfMotivationKind.EXPRESS_OPINION,
    references: list[str] | None = None,
) -> ModelDecisionSuggestion:
    return ModelDecisionSuggestion(
        should_send=True,
        primary_action=action,
        secondary_actions=secondary or [],
        motivation=DecisionMotivation(primary="表达看法"),
        user_need=UserNeed(summary="想听一个判断"),
        self_motivation=SelfMotivation(
            kind=kind,
            interest="没有",
            viewpoint=viewpoint,
            desire_to_express="说这一句",
        ),
        emotional_motivation=None if emotion is None else EmotionalMotivation(
            emotion=emotion, intensity=0.6, ownership=ownership,
        ),
        relationship_motivation=None if relationship is None else RelationshipMotivation(
            kind=relationship, intensity=0.4, reason=reason,
        ),
        topic=DecisionTopic(topic_id="这件事", transition=TopicTransition.NONE),
        confidence=Decimal("0.8"),
        reasoning_summary="这一轮有一个自己的判断",
        memory_references=references or [],
        resolved_intent=ResolvedIntent(
            communicative_goal="表达看法",
            selected_motivation=selected,
            content_focus=focus,
            supporting_motivations=supporting if supporting is not None else ["补充一点"],
            deferred_motivations=deferred or [],
            utterance_tone=tone,
        ),
    )
