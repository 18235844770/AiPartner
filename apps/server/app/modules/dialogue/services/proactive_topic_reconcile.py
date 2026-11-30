"""主动话题推荐与模型结构化决策之间的对齐、校验与审计。"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from app.modules.dialogue.domain.decision import DecisionTopic
from app.modules.dialogue.domain.enums import DialogueAction, TopicTransition
from app.modules.dialogue.domain.proactive_topics import (
    ExpressionIntent,
    ProactiveTopicCandidate,
    ProactiveTopicSelectionInput,
    ProactiveTopicSelectionResult,
    ProactiveTopicSource,
)
from app.modules.dialogue.domain.speech_turn import is_user_closing
from app.modules.dialogue.domain.suggestion import ModelDecisionSuggestion
from app.modules.dialogue.repositories.models import DialogueDecision
from app.modules.dialogue.services.proactive_topic_selection import (
    proactive_followup_block,
    proactive_repeat_block,
)

_TOPIC_MARKERS = ("道别", "晚安", "收束")


def outreach_logs_from_decisions(rows: list[DialogueDecision]) -> list[dict[str, object]]:
    logs: list[dict[str, object]] = []
    for row in rows:
        validation = row.validation_result if isinstance(row.validation_result, dict) else {}
        audit = validation.get("proactive_topic_audit")
        if not isinstance(audit, dict):
            audit = validation.get("proactive_topic_selection")
        if isinstance(audit, dict):
            logs.append(
                {
                    "created_at": row.created_at.isoformat(),
                    "selected_source": audit.get("selected_source"),
                    "expression_intent": audit.get("expression_intent"),
                    "topic_label": audit.get("topic_label") or audit.get("topic"),
                    "primary_action": row.primary_action,
                }
            )
            continue
        topic = row.topic if isinstance(row.topic, dict) else {}
        logs.append(
            {
                "created_at": row.created_at.isoformat(),
                "selected_source": None,
                "expression_intent": None,
                "topic_label": topic.get("topic_id"),
                "primary_action": row.primary_action,
            }
        )
    return logs


def candidates_for_prompt(candidates: list[ProactiveTopicCandidate]) -> list[dict[str, object]]:
    return [
        {
            "candidate_id": item.candidate_id,
            "source": item.source.value,
            "topic": item.topic,
            "topic_id": item.topic_id,
            "expression_intent": item.expression_intent.value,
            "suggested_primary_action": (
                item.suggested_primary_action.value if item.suggested_primary_action is not None else None
            ),
            "topic_transition": item.topic_transition.value if item.topic_transition is not None else None,
            "relevance": round(item.relevance, 3),
            "personality_fit": round(item.personality_fit, 3),
            "conversational_value": round(item.conversational_value, 3),
        }
        for item in candidates
    ]


def working_memory_for_decision(
    working_memory: dict[str, object] | None,
    *,
    mode_value: str,
    previous_topic_rejected: bool,
) -> dict[str, object] | None:
    return _filter_working_memory(working_memory, mode_value=mode_value, previous_topic_rejected=previous_topic_rejected)


def working_memory_for_expression(
    working_memory: dict[str, object] | None,
    *,
    mode_value: str,
    previous_topic_rejected: bool,
) -> dict[str, object] | None:
    return _filter_working_memory(working_memory, mode_value=mode_value, previous_topic_rejected=previous_topic_rejected)


def _filter_working_memory(
    working_memory: dict[str, object] | None,
    *,
    mode_value: str,
    previous_topic_rejected: bool,
) -> dict[str, object] | None:
    if working_memory is None:
        return None
    if mode_value != "independent" and not previous_topic_rejected:
        return working_memory
    reduced = dict(working_memory)
    topic = reduced.get("current_topic")
    if isinstance(topic, str) and any(marker in topic for marker in _TOPIC_MARKERS):
        reduced.pop("current_topic", None)
    summary = reduced.get("summary")
    if isinstance(summary, str) and any(marker in summary for marker in _TOPIC_MARKERS):
        reduced.pop("summary", None)
    threads = reduced.get("open_threads")
    has_threads = isinstance(threads, list) and bool(_open_thread_rows(threads))
    reduced["context_mode"] = mode_value
    if not has_threads and "current_topic" not in reduced and "summary" not in reduced:
        return None
    return reduced


def resolve_proactive_topic_selection(
    suggestion: ModelDecisionSuggestion,
    rule_selection: ProactiveTopicSelectionResult,
    candidates: list[ProactiveTopicCandidate],
    inp: ProactiveTopicSelectionInput,
) -> ProactiveTopicSelectionResult:
    model_id = suggestion.proactive_topic_candidate_id
    by_id = {item.candidate_id: item for item in candidates}
    if model_id and model_id in by_id:
        candidate = by_id[model_id]
        if _model_candidate_allowed(candidate, inp, rule_selection.previous_topic_rejected):
            return _selection_from_candidate(candidate, rule_selection, source="model")
    inferred = _infer_candidate_from_model_output(
        suggestion,
        candidates,
        inp,
        rule_selection.previous_topic_rejected,
    )
    if inferred is not None and (
        rule_selection.selected_source != inferred.source
        or rule_selection.expression_intent != inferred.expression_intent
        or (rule_selection.topic or "") != (inferred.topic or "")
    ):
        return _selection_from_candidate(inferred, rule_selection, source="action_inferred")
    return rule_selection.model_copy(
        update={
            "selection_reason": (
                f"{rule_selection.selection_reason}；模型未提供合法 candidate_id，使用规则推荐"
                if not model_id
                else f"{rule_selection.selection_reason}；candidate_id={model_id} 无效或不允许，使用规则推荐"
            )
        }
    )


def reconcile_proactive_decision(
    suggestion: ModelDecisionSuggestion,
    rule_selection: ProactiveTopicSelectionResult,
    candidates: list[ProactiveTopicCandidate],
    inp: ProactiveTopicSelectionInput,
) -> tuple[ModelDecisionSuggestion, ProactiveTopicSelectionResult, dict[str, object]]:
    patches: dict[str, object] = {
        "rule_recommended_source": rule_selection.selected_source.value,
        "rule_recommended_expression_intent": rule_selection.expression_intent.value,
        "model_candidate_id": suggestion.proactive_topic_candidate_id,
    }
    resolved = resolve_proactive_topic_selection(suggestion, rule_selection, candidates, inp)
    patches["selected_source"] = resolved.selected_source.value
    patches["expression_intent"] = resolved.expression_intent.value
    model_id = suggestion.proactive_topic_candidate_id
    by_id = {item.candidate_id: item for item in candidates}
    model_valid = bool(
        model_id
        and model_id in by_id
        and _model_candidate_allowed(by_id[model_id], inp, rule_selection.previous_topic_rejected)
    )
    if not model_valid:
        inferred_pick = _infer_candidate_from_model_output(
            suggestion,
            candidates,
            inp,
            rule_selection.previous_topic_rejected,
        )
        if (
            inferred_pick is not None
            and resolved.selected_source == inferred_pick.source
            and resolved.expression_intent == inferred_pick.expression_intent
            and (
                resolved.selected_source != rule_selection.selected_source
                or resolved.expression_intent != rule_selection.expression_intent
            )
        ):
            patches["inferred_from_action"] = True
            patches["inferred_candidate_id"] = inferred_pick.candidate_id
    patches["selection_from_model"] = resolved.selected_source != rule_selection.selected_source or bool(
        suggestion.proactive_topic_candidate_id
    )
    if suggestion.proactive_topic_candidate_id and resolved.selected_source != rule_selection.selected_source:
        patches["model_selected"] = True
    else:
        patches["model_selected"] = bool(
            suggestion.proactive_topic_candidate_id
            and suggestion.proactive_topic_candidate_id in {item.candidate_id for item in candidates}
        )

    if suggestion.primary_action == DialogueAction.QUIET and not suggestion.should_send:
        patches["respected_model_quiet"] = True
        return suggestion, resolved, patches

    updated = deepcopy(suggestion)
    followup_blocked = proactive_followup_block(inp) is not None

    if resolved.previous_topic_rejected:
        if updated.primary_action == DialogueAction.CLOSE:
            patches["blocked_stale_close"] = True
            if resolved.recommended_primary_action is not None:
                updated = updated.model_copy(update={"primary_action": resolved.recommended_primary_action})
        if updated.topic.transition in {TopicTransition.CLOSE, TopicTransition.CONTINUE}:
            patches["topic_transition_adjusted"] = True
            topic = DecisionTopic(
                topic_id=resolved.selected_topic_id or updated.topic.topic_id,
                transition=resolved.topic_transition or TopicTransition.NEW_TOPIC,
            )
            updated = updated.model_copy(update={"topic": topic})

    if followup_blocked:
        if updated.primary_action == DialogueAction.ASK:
            patches["blocked_unanswered_checkin"] = True
            replacement = resolved.recommended_primary_action or DialogueAction.SHARE
            updated = updated.model_copy(update={"primary_action": replacement})
        if DialogueAction.ASK in updated.secondary_actions:
            updated = updated.model_copy(
                update={"secondary_actions": [item for item in updated.secondary_actions if item != DialogueAction.ASK]},
            )
            patches["blocked_secondary_checkin"] = True

    if (
        resolved.expression_intent == ExpressionIntent.EMOTIONAL_EXPRESSION
        and DialogueAction.ASK in updated.secondary_actions
    ):
        updated = updated.model_copy(
            update={"secondary_actions": [item for item in updated.secondary_actions if item != DialogueAction.ASK]},
        )
        patches["dropped_emotional_followup_question"] = True

    if resolved.topic_transition is not None:
        updated = updated.model_copy(
            update={
                "topic": DecisionTopic(
                    topic_id=resolved.selected_topic_id or updated.topic.topic_id,
                    transition=resolved.topic_transition,
                )
            },
        )

    last_user = _last_user_text(inp)
    if resolved.previous_topic_rejected and last_user and is_user_closing(last_user):
        if updated.primary_action == DialogueAction.CLOSE:
            patches["corrected_historical_close"] = True
            if resolved.recommended_primary_action is not None:
                updated = updated.model_copy(update={"primary_action": resolved.recommended_primary_action})

    return updated, resolved, patches


def proactive_topic_transition_should_persist(
    suggestion: ModelDecisionSuggestion,
    resolved: ProactiveTopicSelectionResult,
) -> bool:
    """仅在成功发出、且确实构成话题位移时更新 working memory / attention。"""
    if resolved.selected_source == ProactiveTopicSource.SOCIAL_PING:
        if resolved.topic in (None, ""):
            transition = resolved.topic_transition or suggestion.topic.transition
            if transition in (None, TopicTransition.NONE):
                return False
    transition = resolved.topic_transition or suggestion.topic.transition
    if transition in (None, TopicTransition.NONE):
        topic_id = (resolved.selected_topic_id or suggestion.topic.topic_id or "").strip()
        topic_label = (resolved.topic or "").strip()
        if not topic_id and not topic_label:
            return False
    return True


def build_proactive_topic_audit(
    *,
    resolved: ProactiveTopicSelectionResult,
    candidates: list[ProactiveTopicCandidate],
    reconcile_patches: dict[str, object],
) -> dict[str, object]:
    return {
        "candidate_sources": list(resolved.candidate_sources),
        "candidate_ids": [item.candidate_id for item in candidates],
        "selected_source": resolved.selected_source.value,
        "selected_topic_id": resolved.selected_topic_id,
        "expression_intent": resolved.expression_intent.value,
        "topic_transition": resolved.topic_transition.value if resolved.topic_transition else None,
        "selection_reason": resolved.selection_reason,
        "previous_topic_rejected": resolved.previous_topic_rejected,
        "recommended_primary_action": (
            resolved.recommended_primary_action.value if resolved.recommended_primary_action else None
        ),
        "topic_label": resolved.topic,
        **reconcile_patches,
    }


def resolved_selection_payload(resolved: ProactiveTopicSelectionResult) -> dict[str, object]:
    return {
        "selected_source": resolved.selected_source.value,
        "expression_intent": resolved.expression_intent.value,
        "topic": resolved.topic,
        "selected_topic_id": resolved.selected_topic_id,
        "topic_transition": resolved.topic_transition.value if resolved.topic_transition else None,
        "selection_reason": resolved.selection_reason,
        "recommended_primary_action": (
            resolved.recommended_primary_action.value if resolved.recommended_primary_action else None
        ),
    }


def _selection_from_candidate(
    candidate: ProactiveTopicCandidate,
    rule_selection: ProactiveTopicSelectionResult,
    *,
    source: str,
) -> ProactiveTopicSelectionResult:
    transition = candidate.topic_transition or rule_selection.topic_transition
    if rule_selection.previous_topic_rejected and transition in {TopicTransition.CONTINUE, TopicTransition.CLOSE}:
        transition = TopicTransition.NEW_TOPIC
    primary = candidate.suggested_primary_action or rule_selection.recommended_primary_action
    secondary = list(candidate.suggested_secondary_actions or rule_selection.recommended_secondary_actions)
    reason = candidate.selection_notes or rule_selection.selection_reason
    if source == "model":
        reason = f"模型选择 {candidate.candidate_id}：{reason}"
    elif source == "action_inferred":
        action = candidate.suggested_primary_action.value if candidate.suggested_primary_action else "unknown"
        reason = f"模型未提供 candidate_id，按主行为 {action} 对齐 {candidate.candidate_id}：{reason}"
    return ProactiveTopicSelectionResult(
        candidate_sources=list(rule_selection.candidate_sources),
        selected_source=candidate.source,
        selected_topic_id=candidate.topic_id,
        topic=candidate.topic,
        expression_intent=candidate.expression_intent,
        topic_transition=transition,
        selection_reason=reason,
        previous_topic_rejected=rule_selection.previous_topic_rejected,
        recommended_primary_action=primary,
        recommended_secondary_actions=secondary,
    )


def _model_candidate_allowed(
    candidate: ProactiveTopicCandidate,
    inp: ProactiveTopicSelectionInput,
    previous_topic_rejected: bool,
) -> bool:
    if proactive_followup_block(inp) is not None:
        if candidate.expression_intent == ExpressionIntent.CASUAL_CHECKIN:
            return False
        if candidate.suggested_primary_action == DialogueAction.ASK:
            return False
    if proactive_repeat_block(inp, topic=candidate.topic or "", source=candidate.source) == "topic_repeat":
        return False
    if previous_topic_rejected and candidate.source == ProactiveTopicSource.PREVIOUS_CONTEXT:
        return False
    if previous_topic_rejected and candidate.topic_transition == TopicTransition.CLOSE:
        return False
    if previous_topic_rejected and candidate.expression_intent == ExpressionIntent.TOPIC_CONTINUATION:
        if candidate.source == ProactiveTopicSource.PREVIOUS_CONTEXT:
            return False
    return True


def _open_thread_rows(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list):
        return []
    rows: list[dict[str, object]] = []
    for item in value:
        if isinstance(item, dict):
            rows.append(item)
    return rows


def _last_user_text(inp: ProactiveTopicSelectionInput) -> str:
    for item in reversed(inp.recent_messages):
        if str(item.get("sender_type")) == "user":
            content = item.get("content")
            if isinstance(content, str):
                return content.strip()
    return ""


def _infer_candidate_from_model_output(
    suggestion: ModelDecisionSuggestion,
    candidates: list[ProactiveTopicCandidate],
    inp: ProactiveTopicSelectionInput,
    previous_topic_rejected: bool,
) -> ProactiveTopicCandidate | None:
    compatible = [
        item
        for item in candidates
        if _model_candidate_allowed(item, inp, previous_topic_rejected)
        and _action_compatible_with_candidate(suggestion, item)
    ]
    if not compatible:
        return None
    primary = suggestion.primary_action
    transition = suggestion.topic.transition
    if primary == DialogueAction.REACT:
        playful = [
            item
            for item in compatible
            if item.source == ProactiveTopicSource.SOCIAL_PING
            and item.expression_intent == ExpressionIntent.PLAYFUL_INTERACTION
        ]
        if playful:
            return sorted(playful, key=lambda row: row.candidate_id)[0]
    if transition == TopicTransition.NEW_TOPIC and primary in {DialogueAction.SHARE, DialogueAction.ASK, DialogueAction.CONTINUE}:
        themed = [
            item
            for item in compatible
            if item.topic_transition == TopicTransition.NEW_TOPIC and (item.topic or "").strip()
        ]
        if themed:
            return sorted(themed, key=lambda row: (-row.conversational_value, row.candidate_id))[0]
    if transition == TopicTransition.CLOSE and primary == DialogueAction.CLOSE:
        closing = [item for item in compatible if item.topic_transition == TopicTransition.CLOSE]
        if closing:
            return sorted(closing, key=lambda row: row.candidate_id)[0]
    same_action = [
        item for item in compatible if item.suggested_primary_action == primary
    ]
    if same_action:
        return sorted(
            same_action,
            key=lambda row: (-row.conversational_value, row.candidate_id),
        )[0]
    return sorted(compatible, key=lambda row: row.candidate_id)[0]


def _action_compatible_with_candidate(
    suggestion: ModelDecisionSuggestion,
    candidate: ProactiveTopicCandidate,
) -> bool:
    primary = suggestion.primary_action
    model_secondary = set(suggestion.secondary_actions)
    allowed_actions = {candidate.suggested_primary_action, *candidate.suggested_secondary_actions}
    allowed_actions.discard(None)
    if primary not in allowed_actions and primary not in model_secondary:
        if primary == DialogueAction.REACT and candidate.suggested_primary_action == DialogueAction.REACT:
            pass
        else:
            return False
    transition = suggestion.topic.transition
    cand_transition = candidate.topic_transition
    if transition == TopicTransition.NONE:
        if cand_transition not in (None, TopicTransition.NONE):
            return False
    elif transition == TopicTransition.NEW_TOPIC:
        if cand_transition == TopicTransition.CLOSE:
            return False
    elif transition == TopicTransition.CLOSE:
        if cand_transition not in (None, TopicTransition.CLOSE):
            return False
    if primary == DialogueAction.REACT and candidate.topic not in (None, ""):
        if candidate.expression_intent != ExpressionIntent.PLAYFUL_INTERACTION:
            return False
    return True