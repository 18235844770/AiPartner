"""用户回合的可选分享素材。当前话题优先，换题要有用户信号和准入。"""

from dataclasses import dataclass

from app.modules.dialogue.domain.decision import DecisionTopic
from app.modules.dialogue.domain.enums import DialogueAction, TopicTransition
from app.modules.dialogue.domain.speech_turn import (
    asks_for_guidance,
    is_bare_acknowledgement,
    is_user_closing,
)
from app.modules.dialogue.domain.suggestion import ModelDecisionSuggestion
from app.modules.memory.domain.ranking import mentions_query
from app.modules.memory.domain.retrieval import topic_related
from app.modules.memory.domain.topic_lifecycle import (
    TopicAuthorization,
    classify_topic_command,
    same_topic,
    semantic_key,
    topic_admission,
)

_SWITCH = ("换个话题", "聊点别的", "说点别的", "聊个别的", "说个别的", "换个聊")
_QUESTION = ("什么", "哪里", "哪些", "哪个", "谁", "吗", "为什么", "怎么", "怎样", "多少")
_GREETINGS = frozenset({"你好", "嗨", "早上好", "晚上好", "早安", "晚安", "在吗", "在干嘛", "在做什么"})
_EMPTY_INTEREST = frozenset({"没有", "无", "暂无"})


@dataclass(frozen=True)
class ShareMaterial:
    material_id: str
    source: str
    topic_key: str
    summary: str
    evidence_ids: tuple[str, ...]
    opens_topic: bool

    def as_dict(self) -> dict[str, object]:
        return {
            "material_id": self.material_id,
            "source": self.source,
            "topic_key": self.topic_key,
            "summary": self.summary,
            "evidence_ids": list(self.evidence_ids),
            "opens_topic": self.opens_topic,
        }


def user_allows_topic_change(text: str, *, current_topic: str | None) -> bool:
    """只有用户明确要换题，或结束了当前话题，才提供一条独立兴趣。"""
    raw = text.strip()
    if not raw or is_user_closing(raw):
        return False
    if any(cue in raw for cue in _SWITCH):
        return True
    command = classify_topic_command(raw, current_topic=current_topic)
    return command.kind in {"close_topic", "shelve"}


def build_share_materials(
    *,
    user_text: str,
    current_topic: str | None,
    evidence: list[dict[str, object]],
    interests: list[str],
    recent_companion_texts: list[str],
    topic_states: list[dict[str, object]],
) -> list[ShareMaterial]:
    """最多两条。不含定时问候，也不含无人回应后的追发。"""
    text = user_text.strip()
    topic = current_topic.strip() if isinstance(current_topic, str) else ""
    materials: list[ShareMaterial] = []
    current = _current_material(text, topic, evidence, topic_states)
    if current is not None:
        materials.append(current)
    if user_allows_topic_change(text, current_topic=topic or None):
        interest = _interest_material(
            interests,
            evidence,
            topic_states,
            recent_companion_texts,
            blocked=topic,
            material_id="s2" if materials else "s1",
        )
        if interest is not None:
            materials.append(interest)
    return materials[:2]


def align_share_selection(
    suggestion: ModelDecisionSuggestion,
    materials: list[ShareMaterial],
    *,
    user_text: str,
    evidence: list[dict[str, object]] | None = None,
    topic_states: list[dict[str, object]] | None = None,
) -> tuple[ModelDecisionSuggestion, dict[str, object]]:
    """所选素材、动机、话题和引用必须一致。对不上就回到当前回应，不另换主题。

    普通回应没有换题时，模型多填的素材编号只丢掉，不改已核准的证据、焦点和动机。
    """
    by_id = {item.material_id: item for item in materials}
    chosen = by_id.get(suggestion.share_material_id or "")
    audit: dict[str, object] = {"share_material": suggestion.share_material_id or "none"}
    wants_new = suggestion.topic.transition == TopicTransition.NEW_TOPIC
    wants_share = suggestion.primary_action == DialogueAction.SHARE
    if not wants_share and not wants_new:
        if suggestion.share_material_id is None:
            return suggestion, audit
        cleared = suggestion.model_copy(update={"share_material_id": None})
        return cleared, {**audit, "rewrite_reason": "share_material_unused"}
    if suggestion.share_material_id and chosen is None:
        return _current_response(suggestion, user_text, evidence, topic_states), {
            **audit, "rewrite_reason": "share_material_unknown",
        }
    if wants_share and chosen is None:
        current = next((item for item in materials if not item.opens_topic), None)
        if current is not None and not wants_new:
            chosen = current
        else:
            return _current_response(suggestion, user_text, evidence, topic_states), {
                **audit, "rewrite_reason": "share_without_material",
            }
    if wants_new and (chosen is None or not chosen.opens_topic):
        return _current_response(suggestion, user_text, evidence, topic_states), {
            **audit, "rewrite_reason": "new_topic_without_material",
        }
    if chosen is None:
        return suggestion, audit
    if not _motivation_matches(suggestion, chosen) or not _topic_matches(suggestion, chosen):
        return _current_response(suggestion, user_text, evidence, topic_states), {
            **audit, "rewrite_reason": "share_material_mismatch",
        }
    allowed = set(chosen.evidence_ids)
    references = [item for item in suggestion.memory_references if item in allowed]
    if suggestion.memory_references and not allowed:
        return _current_response(suggestion, user_text, evidence, topic_states), {
            **audit, "rewrite_reason": "share_evidence_mismatch",
        }
    if suggestion.memory_references and allowed and not references:
        return _current_response(suggestion, user_text, evidence, topic_states), {
            **audit, "rewrite_reason": "share_evidence_mismatch",
        }
    transition = TopicTransition.NEW_TOPIC if chosen.opens_topic else TopicTransition.NONE
    updated = suggestion.model_copy(update={
        "share_material_id": chosen.material_id,
        "memory_references": references,
        "topic": DecisionTopic(topic_id=chosen.summary, transition=transition),
    })
    return updated, {**audit, "share_material": chosen.material_id, "share_source": chosen.source, "opens_topic": chosen.opens_topic}


def _current_material(
    text: str,
    topic: str,
    evidence: list[dict[str, object]],
    states: list[dict[str, object]],
) -> ShareMaterial | None:
    if _greeting(text) and not topic:
        return None
    if is_bare_acknowledgement(text) and not topic:
        return None
    label = topic or _clip(_first_clause(text))
    if not label or _greeting(label):
        return None
    if not topic_admission(states, label, authorization=TopicAuthorization.NONE).allowed:
        return None
    return ShareMaterial(
        material_id="s1",
        source="current",
        topic_key=semantic_key(label),
        summary=label,
        evidence_ids=tuple(_evidence_ids(evidence, states, label, text)),
        opens_topic=False,
    )


def _interest_material(
    interests: list[str],
    evidence: list[dict[str, object]],
    states: list[dict[str, object]],
    recent_companion_texts: list[str],
    *,
    blocked: str,
    material_id: str,
) -> ShareMaterial | None:
    spoken = "\n".join(recent_companion_texts)
    for label in interests:
        cleaned = label.strip()
        if not cleaned or cleaned in _EMPTY_INTEREST or _greeting(cleaned):
            continue
        if blocked and (cleaned == blocked or same_topic(cleaned, blocked)):
            continue
        if cleaned in spoken:
            continue
        if not topic_admission(states, cleaned, authorization=TopicAuthorization.NONE).allowed:
            continue
        return ShareMaterial(
            material_id=material_id,
            source="interest",
            topic_key=semantic_key(cleaned),
            summary=cleaned,
            evidence_ids=tuple(_evidence_ids(evidence, states, cleaned)),
            opens_topic=True,
        )
    return None


def _evidence_ids(
    evidence: list[dict[str, object]],
    states: list[dict[str, object]],
    *labels: str,
) -> list[str]:
    found: list[str] = []
    for item in evidence:
        memory_id = str(item.get("memory_id") or "").strip()
        fact = str(item.get("fact") or "").strip()
        if not memory_id or not fact or memory_id in found:
            continue
        if not any(label and topic_related(label, fact) for label in labels):
            continue
        if not topic_admission(states, fact, authorization=TopicAuthorization.NONE).allowed:
            continue
        found.append(memory_id)
        if len(found) == 3:
            break
    return found


def _motivation_matches(suggestion: ModelDecisionSuggestion, material: ShareMaterial) -> bool:
    interest = suggestion.self_motivation.interest.strip()
    if interest in _EMPTY_INTEREST:
        return True
    return _same_label(interest, material.summary, material.topic_key)


def _topic_matches(suggestion: ModelDecisionSuggestion, material: ShareMaterial) -> bool:
    label = suggestion.topic.topic_id
    if not label:
        return True
    return _same_label(label, material.summary, material.topic_key)


def _same_label(left: str, right: str, right_key: str) -> bool:
    key = semantic_key(left)
    if key == right_key or (right_key and key and (right_key in key or key in right_key)):
        return True
    return same_topic(left, right)


def _current_response(
    suggestion: ModelDecisionSuggestion,
    user_text: str,
    evidence: list[dict[str, object]] | None = None,
    topic_states: list[dict[str, object]] | None = None,
) -> ModelDecisionSuggestion:
    if not user_text.strip():
        return suggestion.model_copy(update={
            "should_send": False,
            "primary_action": DialogueAction.QUIET,
            "secondary_actions": [],
            "share_material_id": None,
            "memory_references": [],
            "resolved_intent": None,
            "topic": DecisionTopic(transition=TopicTransition.NONE),
        })
    references = _references_for_question(user_text, evidence or [], topic_states or [])
    intent = suggestion.resolved_intent
    if references and intent is not None:
        intent = intent.model_copy(update={"communicative_goal": DialogueAction.RESPOND.value})
    elif intent is not None:
        intent = intent.model_copy(update={"communicative_goal": "回应当前消息", "content_focus": "当前用户消息"})
    topic = suggestion.topic
    if topic.transition == TopicTransition.NEW_TOPIC or not references:
        topic = DecisionTopic(transition=TopicTransition.NONE)
    return suggestion.model_copy(update={
        "primary_action": DialogueAction.RESPOND,
        "secondary_actions": [],
        "share_material_id": None,
        "memory_references": references,
        "resolved_intent": intent,
        "topic": topic,
    })


def _references_for_question(
    question: str,
    evidence: list[dict[str, object]],
    states: list[dict[str, object]],
) -> list[str]:
    """待答问题只接已准入、来源有效、并且和这句问话相关的证据。对不上的不补。"""
    if not _pending_answer(question):
        return []
    found: list[str] = []
    for item in evidence:
        memory_id = str(item.get("memory_id") or "").strip()
        fact = str(item.get("fact") or "").strip()
        if not memory_id or not fact or memory_id in found:
            continue
        if item.get("status") != "valid" or item.get("is_inference"):
            continue
        if not topic_admission(states, fact, authorization=TopicAuthorization.NONE).allowed:
            continue
        if not (topic_related(question, fact) or mentions_query(question, fact)):
            continue
        found.append(memory_id)
    return found


def _pending_answer(text: str) -> bool:
    """当前这句话明确在要一个答案。没有问法的分享或换题不从记忆里补引用。"""
    raw = text.strip()
    if not raw:
        return False
    if "?" in raw or "？" in raw or asks_for_guidance(raw):
        return True
    return any(mark in raw for mark in _QUESTION)


def _greeting(text: str) -> bool:
    return text.strip() in _GREETINGS


def _first_clause(text: str) -> str:
    buffer = ""
    for char in text.strip():
        if char in "。！？!?；;，,\n":
            break
        buffer += char
    return buffer.strip()


def _clip(text: str) -> str:
    compact = text.strip()
    return compact[:24]
