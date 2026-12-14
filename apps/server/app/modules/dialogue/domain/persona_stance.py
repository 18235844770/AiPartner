"""这一轮的立场只来自已经核准的意图。表达不能另选，纠偏也不能把缩句写成换焦点。"""

from datetime import UTC, datetime

from app.modules.dialogue.domain.enums import DialogueAction, SelfMotivationKind
from app.modules.dialogue.domain.quiet_policy import ContactChange, ReplyLimit, classify_user_boundary
from app.modules.dialogue.domain.suggestion import EmotionalMotivation, ModelDecisionSuggestion, ResolvedIntent
from app.modules.memory.domain.retrieval import topic_related
from app.modules.memory.domain.topic_lifecycle import classify_topic_command

_ABSENT = frozenset({"没有", "无", "暂无"})
_REPAIR_KINDS = frozenset({
    SelfMotivationKind.SEEK_CONNECTION,
    SelfMotivationKind.SEEK_ACKNOWLEDGMENT,
    SelfMotivationKind.SEEK_ATTENTION,
})
_REPAIR_TEXT = ("修复关系", "求你回来", "别不理", "安慰我", "是不是不在乎我")
_BOUNDARY_TOPICS = frozenset({"reject", "answer_once", "shelve", "close_topic"})
_OWNERSHIP_WORDS = {
    "empathic": ("共情", "接住"),
    "self": ("自身", "自己的感受"),
    "relational": ("在意", "关系里"),
}


def approved_viewpoint(suggestion: ModelDecisionSuggestion) -> str | None:
    """被延后或丢弃的观点不下发。没有立场时保留「没有」，避免表达另造一个。"""
    text = suggestion.self_motivation.viewpoint.strip()
    intent = suggestion.resolved_intent
    if intent is not None and text in _parked(intent):
        return None
    return text


def approved_emotional_motivation(suggestion: ModelDecisionSuggestion) -> EmotionalMotivation | None:
    """只有选中或明确支持的情绪动机才带归属。旧记录没有意图时仍按原样透传。"""
    motive = suggestion.emotional_motivation
    if motive is None:
        return None
    intent = suggestion.resolved_intent
    if intent is None:
        return motive
    labels = [motive.emotion, motive.ownership.value, *_OWNERSHIP_WORDS[motive.ownership.value]]
    if _hits(_parked(intent), labels):
        return None
    active = [intent.selected_motivation, *intent.supporting_motivations]
    if _hits(active, labels):
        return motive
    return None


def apply_boundary_repair(
    suggestion: ModelDecisionSuggestion,
    user_text: str,
) -> tuple[ModelDecisionSuggestion, dict[str, object]]:
    """用户已经否决的边界不是关系裂痕，不能拿来生成修复、索取或施压。"""
    if not _rejected_boundary(user_text):
        return suggestion, {}
    updates: dict[str, object] = {}
    relationship = suggestion.relationship_motivation
    if relationship is not None and (
        relationship.kind in _REPAIR_KINDS or _repair_text(relationship.reason or "")
    ):
        updates["relationship_motivation"] = None
    if suggestion.self_motivation.kind in _REPAIR_KINDS:
        updates["self_motivation"] = suggestion.self_motivation.model_copy(update={
            "kind": SelfMotivationKind.NONE,
            "desire_to_express": "没有",
        })
    intent = suggestion.resolved_intent
    if intent is not None and _repair_text(intent.selected_motivation):
        updates["resolved_intent"] = intent.model_copy(update={
            "selected_motivation": "遵守已经说明的边界",
            "supporting_motivations": [item for item in intent.supporting_motivations if not _repair_text(item)],
            "expression_tendency": "",
        })
    if not updates:
        return suggestion, {}
    return suggestion.model_copy(update=updates), {"relationship_repair": "blocked_by_boundary"}


def reconcile_executed_intent(
    planned: ModelDecisionSuggestion,
    executed: ModelDecisionSuggestion,
    *,
    accepted_candidate: bool = False,
    resolved_topic_label: str | None = None,
    evidence: list[dict[str, object]] | None = None,
) -> tuple[ModelDecisionSuggestion, dict[str, object]]:
    intent = planned.resolved_intent
    if intent is None:
        return executed, {"intent_consistency": "legacy"}
    if not executed.should_send or executed.primary_action == DialogueAction.QUIET:
        return executed.model_copy(update={"resolved_intent": None}), {"intent_consistency": "suppressed"}
    topic_conflicts = _topic_conflicts(
        planned, executed, accepted_candidate=accepted_candidate, resolved_topic_label=resolved_topic_label,
    )
    focus_differs = (
        executed.resolved_intent is not None
        and executed.resolved_intent.content_focus != intent.content_focus
    )
    action_differs = planned.primary_action != executed.primary_action
    shrunk = set(executed.secondary_actions).issubset(set(planned.secondary_actions))
    secondary_differs = planned.secondary_actions != executed.secondary_actions
    if not action_differs and not topic_conflicts and not focus_differs:
        if secondary_differs and shrunk:
            return executed, {"intent_consistency": "budget_reduced"}
        if not secondary_differs:
            return executed, {"intent_consistency": "validated"}
    focus = _rebound_focus(intent, executed, topic_conflicts, resolved_topic_label)
    selected = intent.selected_motivation
    if topic_conflicts or (
        executed.resolved_intent is not None
        and executed.resolved_intent.selected_motivation != intent.selected_motivation
    ):
        selected = (
            executed.resolved_intent.selected_motivation
            if executed.resolved_intent is not None
            else executed.motivation.primary
        )
    resolved = intent.model_copy(update={
        "communicative_goal": executed.primary_action.value,
        "content_focus": focus[:240],
        "selected_motivation": selected[:160],
        "supporting_motivations": [],
        "deferred_motivations": [],
        "discarded_motivations": [],
        "expression_tendency": "",
        "utterance_tone": intent.utterance_tone,
        "explicit_persona_expression": None if topic_conflicts or focus != intent.content_focus else intent.explicit_persona_expression,
    })
    references = _references_for_focus(executed.memory_references, evidence, focus) if (
        topic_conflicts or focus_differs or action_differs
    ) else list(executed.memory_references)
    updated = executed.model_copy(update={"resolved_intent": resolved, "memory_references": references})
    if topic_conflicts or focus_differs:
        updated = _clear_unrelated_viewpoint(updated, focus)
    updated = _drop_unsourced_experience(updated)
    return updated, {
        "intent_consistency": "reconciled",
        "proposed_intent": intent.model_dump(mode="json"),
    }


def _parked(intent: ResolvedIntent) -> set[str]:
    return {item.strip() for item in (*intent.deferred_motivations, *intent.discarded_motivations)}


def _hits(motives: list[str] | set[str], labels: list[str]) -> bool:
    for motive in motives:
        folded = motive.casefold()
        for label in labels:
            text = label.strip()
            if text and text.casefold() in folded:
                return True
    return False


def _repair_text(text: str) -> bool:
    return any(mark in text for mark in _REPAIR_TEXT)


def _rejected_boundary(user_text: str) -> bool:
    if not user_text.strip():
        return False
    boundary = classify_user_boundary(user_text, now=datetime.now(UTC), timezone="Asia/Shanghai")
    if boundary.contact_change in {
        ContactChange.TEMPORARY, ContactChange.REST_OF_DAY, ContactChange.STOP_CONTACT,
    }:
        return True
    if boundary.reply_limit in {ReplyLimit.THIS_TURN_QUIET, ReplyLimit.CLOSE}:
        return True
    command = classify_topic_command(user_text, current_topic=None)
    return command.kind in _BOUNDARY_TOPICS


def _topic_conflicts(
    planned: ModelDecisionSuggestion,
    executed: ModelDecisionSuggestion,
    *,
    accepted_candidate: bool,
    resolved_topic_label: str | None,
) -> bool:
    if planned.topic == executed.topic:
        return False
    if accepted_candidate and planned.topic.topic_id in {None, executed.topic.topic_id, resolved_topic_label}:
        return False
    return True


def _rebound_focus(
    intent: ResolvedIntent,
    executed: ModelDecisionSuggestion,
    topic_conflicts: bool,
    resolved_topic_label: str | None,
) -> str:
    if topic_conflicts:
        label = resolved_topic_label or executed.topic.topic_id
        if label:
            return label
        if executed.resolved_intent is not None and executed.resolved_intent.content_focus != intent.content_focus:
            return executed.resolved_intent.content_focus
        return "当前交流内容"
    if executed.resolved_intent is not None and executed.resolved_intent.content_focus != intent.content_focus:
        return executed.resolved_intent.content_focus
    return intent.content_focus


def _references_for_focus(
    references: list[str],
    evidence: list[dict[str, object]] | None,
    focus: str,
) -> list[str]:
    if evidence is None:
        return list(references)
    facts = {str(item.get("memory_id") or ""): str(item.get("fact") or "") for item in evidence}
    kept: list[str] = []
    for item in references:
        fact = facts.get(item, "")
        if fact and topic_related(focus, fact):
            kept.append(item)
    return kept


def _clear_unrelated_viewpoint(suggestion: ModelDecisionSuggestion, focus: str) -> ModelDecisionSuggestion:
    text = suggestion.self_motivation.viewpoint.strip()
    if text in _ABSENT or focus in text or text in focus or topic_related(focus, text):
        return suggestion
    return suggestion.model_copy(update={
        "self_motivation": suggestion.self_motivation.model_copy(update={"viewpoint": "没有"}),
    })


def _drop_unsourced_experience(suggestion: ModelDecisionSuggestion) -> ModelDecisionSuggestion:
    motive = suggestion.self_motivation
    if motive.kind != SelfMotivationKind.SHARE_EXPERIENCE or motive.source or suggestion.memory_references:
        return suggestion
    return suggestion.model_copy(update={
        "self_motivation": motive.model_copy(update={
            "kind": SelfMotivationKind.NONE,
            "viewpoint": "没有",
            "desire_to_express": "没有",
        }),
    })
