"""决策后的话题准入。非法焦点被去掉，不换成另一个主题。"""

from app.modules.dialogue.domain.decision import DecisionTopic
from app.modules.dialogue.domain.enums import TopicTransition
from app.modules.dialogue.domain.suggestion import ModelDecisionSuggestion
from app.modules.memory.domain.topic_lifecycle import (
    TopicCommand,
    classify_topic_command,
    evidence_blocked,
    topic_admission,
)


def apply_topic_constraint(
    suggestion: ModelDecisionSuggestion,
    states: list[dict[str, object]],
    text: str,
    *,
    current_topic: str | None,
    evidence: list[dict[str, object]],
) -> tuple[ModelDecisionSuggestion, dict[str, object]]:
    command = classify_topic_command(text, current_topic=current_topic)
    kept = _kept_references(suggestion.memory_references, evidence, states, command)
    label = suggestion.topic.topic_id
    admission = topic_admission(states, label, authorization=command.authorization, topic_id=label)
    audit: dict[str, object] = {
        "topic_gate": admission.reason if label else "clear",
        "topic_boundary": command.reason,
    }
    updates: dict[str, object] = {}
    if kept != suggestion.memory_references:
        updates["memory_references"] = kept
    if label and not admission.allowed:
        updates["topic"] = DecisionTopic(transition=TopicTransition.NONE)
        updates["proactive_topic_candidate_id"] = None
        if suggestion.resolved_intent is not None:
            updates["resolved_intent"] = suggestion.resolved_intent.model_copy(
                update={"content_focus": "当前用户消息"},
            )
        audit["rewrite_reason"] = "topic_refused"
    if not updates:
        return suggestion, audit
    return suggestion.model_copy(update=updates), audit


def _kept_references(
    references: list[str],
    evidence: list[dict[str, object]],
    states: list[dict[str, object]],
    command: TopicCommand,
) -> list[str]:
    facts = {str(item.get("memory_id") or ""): str(item.get("fact") or "") for item in evidence}
    kept: list[str] = []
    for item in references:
        fact = facts.get(item, "")
        if fact and evidence_blocked(fact, states, command):
            continue
        kept.append(item)
    return kept
