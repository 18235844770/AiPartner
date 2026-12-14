"""主动话题候选生成与确定性选择；决策模型仍只调用一次，本模块产出注入提示。"""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta
from typing import Any

from app.modules.dialogue.domain.enums import DialogueAction, TopicTransition
from app.modules.dialogue.domain.proactive import PROACTIVE_QUIET_END_HOUR, ProactiveMessage
from app.modules.dialogue.domain.proactive_topics import (
    ExpressionIntent,
    ProactiveContextMode,
    ProactiveOutreachLog,
    ProactiveTopicCandidate,
    ProactiveTopicSelectionInput,
    ProactiveTopicSelectionResult,
    ProactiveTopicSource,
)
from app.modules.dialogue.domain.persona_topic_affinity import (
    personality_fit_for_source,
    preferred_greeting_action,
    resolve_persona_interests,
)
from app.modules.dialogue.domain.speech_turn import current_user_text, is_user_closing, proactive_question_count
from app.modules.memory.domain.retrieval import topic_related
from app.modules.memory.domain.topic_lifecycle import TopicAuthorization, same_topic, topic_admission
from app.modules.temporal.domain.timezone_util import earlier_local_day

_STALE_EPISODE = timedelta(hours=6)
_RECENT_USER = timedelta(hours=3)
_REPEAT_LOOKBACK = timedelta(hours=48)
_TENDER_EMOTIONS = frozenset({"tender", "warm", "soft", "missing", "lonely", "依恋", "想念"})

_CLOSING_PHRASES = ("就聊到这", "这个话题到此为止", "不聊这个了", "先不聊了", "下次再聊")
_CLOSING_TOPIC_MARKERS = frozenset({"道别", "晚安", "收束", "结束对话"})


def generate_topic_candidates(inp: ProactiveTopicSelectionInput) -> list[ProactiveTopicCandidate]:
    now = _aware(inp.now)
    interests = _resolve_interests(inp)
    closed, stale = _closing_state(inp, now)
    followup_blocked = proactive_followup_block(inp) is not None
    rows: list[ProactiveTopicCandidate] = []

    if not closed:
        rows.extend(_previous_context_candidates(inp, now))
    rows.extend(_memory_recall_candidates(inp, now))
    rows.extend(_attention_candidates(inp, now))
    rows.extend(_persona_interest_candidates(inp, now, interests))
    rows.extend(_spontaneous_candidates(inp, now, interests, closed, stale))
    rows.extend(_social_ping_candidates(inp, now, interests, followup_blocked))

    if closed:
        rows = [
            item.model_copy(update={"suggested_primary_action": DialogueAction.SHARE})
            for item in rows
            if _can_open_after_close(item, inp)
        ]

    stamped: list[ProactiveTopicCandidate] = []
    for index, item in enumerate(rows, start=1):
        stamped.append(
            item.model_copy(
                update={
                    "candidate_id": f"c{index}",
                    "personality_fit": personality_fit_for_source(
                        item.source,
                        item.topic,
                        core_traits=inp.core_traits,
                        archive=inp.archive,
                        communication_preferences=inp.communication_preferences,
                        declared_interests=interests,
                    ),
                }
            )
        )
    return stamped


def shortlist_candidates(
    inp: ProactiveTopicSelectionInput, *, followup: bool = False,
) -> list[ProactiveTopicCandidate]:
    followup_blocked = proactive_followup_block(inp) is not None
    episode_closed, _ = _closing_state(inp, _aware(inp.now))
    lifecycle = (inp.working_memory or {}).get("topic_states") or []
    ranked: list[tuple[float, ProactiveTopicCandidate]] = []
    for item in generate_topic_candidates(inp):
        if not _candidate_allowed(item, inp, followup_blocked, episode_closed):
            continue
        if not _topic_admitted(lifecycle, item):
            continue
        if followup and any(
            same_topic(item.topic or "", str(log.get("topic_label") or ""))
            for log in inp.recent_proactive_outreach[:2]
        ):
            continue
        if followup and item.source in {
            ProactiveTopicSource.PREVIOUS_CONTEXT, ProactiveTopicSource.MEMORY_RECALL,
            ProactiveTopicSource.ATTENTION_TOPICS,
        }:
            continue
        status = next((
            row.get("status") for row in reversed(lifecycle)
            if isinstance(row, dict) and same_topic(str(row.get("summary") or ""), item.topic or "")
        ), None)
        ranked.append((_score(item, inp) - (0.25 if status == "dormant" else 0), item))
    ranked.sort(key=lambda pair: pair[0], reverse=True)
    shortlist: list[ProactiveTopicCandidate] = []
    for _, item in ranked:
        if any(same_topic(item.topic or "", kept.topic or "") for kept in shortlist):
            continue
        shortlist.append(item)
        if len(shortlist) == 12:
            break
    if not shortlist:
        shortlist.append(ProactiveTopicCandidate(
            candidate_id="social_fallback", source=ProactiveTopicSource.SOCIAL_PING,
            created_at=inp.now, expression_intent=ExpressionIntent.CASUAL_GREETING,
            relevance=0.0, freshness=1.0, personality_fit=0.5, emotional_fit=0.5,
            conversational_value=0.5, repetition_penalty=0.0,
            suggested_primary_action=DialogueAction.SHARE, topic_transition=TopicTransition.NONE,
        ))
    return shortlist


def select_proactive_topic(
    inp: ProactiveTopicSelectionInput,
    candidates: list[ProactiveTopicCandidate],
    *,
    rng: random.Random | None = None,
) -> ProactiveTopicSelectionResult:
    del rng
    now = _aware(inp.now)
    episode_closed, _ = _closing_state(inp, now)
    followup_blocked = proactive_followup_block(inp) is not None
    usable = [item for item in candidates if _candidate_allowed(item, inp, followup_blocked, episode_closed) and _topic_admitted((inp.working_memory or {}).get("topic_states") or [], item)]
    if not usable:
        usable = [item for item in candidates if not _hard_blocked(item, episode_closed)]

    scored = sorted(usable, key=lambda item: (_score(item, inp), item.source.value, item.topic or ""), reverse=True)
    pick = scored[0]
    transition = pick.topic_transition
    if episode_closed and transition in {TopicTransition.CONTINUE, TopicTransition.CLOSE}:
        transition = TopicTransition.NEW_TOPIC

    primary = pick.suggested_primary_action
    secondary = list(pick.suggested_secondary_actions)
    if followup_blocked:
        secondary = [action for action in secondary if action != DialogueAction.ASK]
        if primary == DialogueAction.ASK:
            primary = DialogueAction.SHARE if pick.expression_intent != ExpressionIntent.PLAYFUL_INTERACTION else DialogueAction.REACT

    sources = sorted({item.source.value for item in candidates})
    reason = pick.selection_notes or _default_reason(pick)
    return ProactiveTopicSelectionResult(
        candidate_sources=sources,
        selected_source=pick.source,
        selected_topic_id=pick.topic_id,
        topic=pick.topic,
        expression_intent=pick.expression_intent,
        topic_transition=transition,
        selection_reason=reason,
        previous_topic_rejected=_explicit_current_refusal(inp),
        episode_closed=episode_closed,
        recommended_primary_action=primary,
        recommended_secondary_actions=secondary,
    )


def build_proactive_context_mode(inp: ProactiveTopicSelectionInput) -> ProactiveContextMode:
    now = _aware(inp.now)
    closed, _ = _closing_state(inp, now)
    if closed:
        return ProactiveContextMode.INDEPENDENT
    wm = inp.working_memory or {}
    threads = wm.get("open_threads")
    if isinstance(threads, list) and _open_threads(threads) and not _cross_day(inp, now):
        last_user_age = _last_user_age(inp, now)
        if last_user_age is not None and last_user_age <= _RECENT_USER:
            return ProactiveContextMode.CONTINUATION
    last_user_age = _last_user_age(inp, now)
    if (
        last_user_age is not None
        and last_user_age <= _RECENT_USER
        and not _last_user_closing(inp)
        and not _cross_day(inp, now)
    ):
        topic = wm.get("current_topic")
        if isinstance(topic, str) and topic.strip():
            return ProactiveContextMode.CONTINUATION
    return ProactiveContextMode.INDEPENDENT


def proactive_repeat_block(
    inp: ProactiveTopicSelectionInput,
    *,
    topic: str,
    source: ProactiveTopicSource,
) -> str | None:
    needle = topic.strip()
    if not needle:
        return None
    since = _aware(inp.now) - _REPEAT_LOOKBACK
    hits = 0
    for raw in inp.recent_proactive_outreach:
        log = _coerce_outreach(raw)
        label = (log.topic_label or "").strip()
        if not same_topic(label, needle):
            continue
        if log.created_at is not None and log.created_at < since:
            continue
        hits += 1
    if hits >= 2:
        return "topic_repeat"
    return None


def proactive_followup_block(inp: ProactiveTopicSelectionInput) -> str | None:
    for item in reversed(inp.recent_messages):
        if item.get("sender_type") == "user":
            break
        content = item.get("content")
        if item.get("sender_type") == "companion" and isinstance(content, str) and proactive_question_count(content):
            return "unanswered_checkin"

    history = inp.proactive_message_history
    if not inp.recent_proactive_outreach or not _trailing_companion_without_user(history):
        return None
    last_user = next((_aware(item.created_at) for item in reversed(history) if item.sender_type == "user"), None)
    for raw in inp.recent_proactive_outreach:
        log = _coerce_outreach(raw)
        if last_user is not None and (log.created_at is None or _aware(log.created_at) <= last_user):
            continue
        if log.primary_action == DialogueAction.ASK.value or log.expression_intent == ExpressionIntent.CASUAL_CHECKIN.value:
            return "unanswered_checkin"
    return None


def map_selection_to_decision_hints(result: ProactiveTopicSelectionResult) -> dict[str, object]:
    """供单次决策模型调用读取；不替代 structured 决策，只约束话题与表达意图。"""
    transition = result.topic_transition.value if result.topic_transition is not None else None
    hints: dict[str, object] = {
        "proactive_topic_selection": {
            "selected_source": result.selected_source.value,
            "selected_topic_id": result.selected_topic_id,
            "expression_intent": result.expression_intent.value,
            "topic_transition": transition,
            "selection_reason": result.selection_reason,
            "previous_topic_rejected": result.previous_topic_rejected,
            "candidate_sources": list(result.candidate_sources),
        },
        "topic": {
            "topic_id": result.selected_topic_id,
            "transition": transition,
        },
    }
    if result.topic:
        hints["proactive_topic_selection"]["topic"] = result.topic
    if result.recommended_primary_action is not None:
        hints["proactive_topic_selection"]["recommended_primary_action"] = result.recommended_primary_action.value
    if result.recommended_secondary_actions:
        hints["proactive_topic_selection"]["recommended_secondary_actions"] = [
            item.value for item in result.recommended_secondary_actions
        ]
    return hints


def _previous_context_candidates(
    inp: ProactiveTopicSelectionInput,
    now: datetime,
) -> list[ProactiveTopicCandidate]:
    wm = inp.working_memory
    if wm is None:
        return []
    topic = wm.get("current_topic")
    if not isinstance(topic, str) or not topic.strip():
        return []
    label = topic.strip()
    summary = wm.get("summary")
    summary_text = summary if isinstance(summary, str) else ""
    last_age = _last_user_age(inp, now)
    freshness = _freshness_from_age(last_age)
    penalty = _topic_repeat_penalty(inp, label, ProactiveTopicSource.PREVIOUS_CONTEXT)
    return [
        ProactiveTopicCandidate(
            source=ProactiveTopicSource.PREVIOUS_CONTEXT,
            topic=label,
            relevance=0.72,
            freshness=freshness,
            personality_fit=0.55,
            emotional_fit=0.5,
            conversational_value=0.65,
            repetition_penalty=penalty,
            created_at=now,
            expression_intent=ExpressionIntent.TOPIC_CONTINUATION,
            suggested_primary_action=DialogueAction.SHARE,
            topic_transition=TopicTransition.CONTINUE,
            selection_notes=f"工作记忆里仍留着「{label}」" + (f"：{summary_text[:40]}" if summary_text else ""),
        )
    ]


def _memory_recall_candidates(inp: ProactiveTopicSelectionInput, now: datetime) -> list[ProactiveTopicCandidate]:
    rows: list[ProactiveTopicCandidate] = []
    wm = inp.working_memory or {}
    for thread in _open_threads(wm.get("open_threads")):
        title = str(thread.get("title", "")).strip()
        if not title:
            continue
        penalty = _topic_repeat_penalty(inp, title, ProactiveTopicSource.MEMORY_RECALL)
        last_user = _last_user_content(inp)
        cross_day = _cross_day(inp, now)
        timely = (not cross_day) and (topic_related(title, last_user) or topic_related(last_user, title))
        urgent = (not cross_day) and any(marker in title for marker in ("面试", "简历", "紧张", "明天"))
        relevance = 0.9 if (timely or urgent) else 0.78
        conversational_value = 0.86 if (timely or urgent) else 0.66
        emotional_fit = 0.76 if (timely or urgent) else 0.62
        rows.append(
            ProactiveTopicCandidate(
                source=ProactiveTopicSource.MEMORY_RECALL,
                topic=title,
                relevance=relevance,
                freshness=_freshness_from_age(_last_user_age(inp, now)),
                personality_fit=0.58,
                emotional_fit=emotional_fit,
                conversational_value=conversational_value,
                repetition_penalty=penalty,
                created_at=now,
                expression_intent=ExpressionIntent.CASUAL_CHECKIN
                if "面试" in title or "紧张" in title
                else ExpressionIntent.TOPIC_CONTINUATION,
                suggested_primary_action=DialogueAction.ASK,
                topic_transition=TopicTransition.CONTINUE,
                selection_notes=f"开放线索「{title}」仍可自然提起",
            )
        )
    for raw in inp.memories:
        if not isinstance(raw, dict):
            continue
        title = _memory_label(raw)
        if not title:
            continue
        rows.append(
            ProactiveTopicCandidate(
                source=ProactiveTopicSource.MEMORY_RECALL,
                topic=title,
                topic_id=str(raw.get("id")) if raw.get("id") else None,
                relevance=0.62,
                freshness=0.55,
                personality_fit=0.52,
                emotional_fit=0.5,
                conversational_value=0.58,
                repetition_penalty=_topic_repeat_penalty(inp, title, ProactiveTopicSource.MEMORY_RECALL),
                created_at=now,
                expression_intent=ExpressionIntent.TOPIC_CONTINUATION,
                suggested_primary_action=DialogueAction.SHARE,
                topic_transition=TopicTransition.CONTINUE,
            )
        )
    return rows


def _attention_candidates(inp: ProactiveTopicSelectionInput, now: datetime) -> list[ProactiveTopicCandidate]:
    rows: list[ProactiveTopicCandidate] = []
    for raw in inp.attention_topics:
        if not isinstance(raw, dict):
            continue
        title = raw.get("title")
        if not isinstance(title, str) or not title.strip():
            continue
        topic_id = raw.get("id")
        due = raw.get("review_due", True)
        relevance = 0.7 if due else 0.55
        rows.append(
            ProactiveTopicCandidate(
                source=ProactiveTopicSource.ATTENTION_TOPICS,
                topic=title.strip(),
                topic_id=str(topic_id) if topic_id is not None else None,
                relevance=relevance,
                freshness=0.6,
                personality_fit=0.56,
                emotional_fit=0.54,
                conversational_value=0.6,
                repetition_penalty=_topic_repeat_penalty(inp, title.strip(), ProactiveTopicSource.ATTENTION_TOPICS),
                created_at=now,
                expression_intent=ExpressionIntent.SPONTANEOUS_SHARING,
                suggested_primary_action=DialogueAction.SHARE,
                topic_transition=TopicTransition.NEW_TOPIC,
                selection_notes=f"关注主题「{title.strip()}」仍值得提起",
            )
        )
    return rows


def _persona_interest_candidates(
    inp: ProactiveTopicSelectionInput,
    now: datetime,
    interests: list[str],
) -> list[ProactiveTopicCandidate]:
    if not interests:
        return []
    has_open = bool(_open_threads((inp.working_memory or {}).get("open_threads")))
    persona_relevance = 0.56 if has_open else 0.64
    persona_conv = 0.52 if has_open else 0.6
    rows: list[ProactiveTopicCandidate] = []
    for item in interests[:3]:
        rows.append(
            ProactiveTopicCandidate(
                source=ProactiveTopicSource.PERSONA_INTEREST,
                topic=item,
                relevance=persona_relevance,
                freshness=0.85,
                personality_fit=0.72,
                emotional_fit=0.55,
                conversational_value=persona_conv,
                repetition_penalty=_topic_repeat_penalty(inp, item, ProactiveTopicSource.PERSONA_INTEREST),
                created_at=now,
                expression_intent=ExpressionIntent.SPONTANEOUS_SHARING,
                suggested_primary_action=DialogueAction.SHARE,
                topic_transition=TopicTransition.NEW_TOPIC,
                selection_notes=f"人格兴趣「{item}」可以独立成话题",
            )
        )
    return rows


def _spontaneous_candidates(
    inp: ProactiveTopicSelectionInput,
    now: datetime,
    interests: list[str],
    closed: bool,
    stale: bool,
) -> list[ProactiveTopicCandidate]:
    if closed and stale and not interests and not inp.attention_topics and not inp.memories:
        return []
    if not interests and not inp.attention_topics and not inp.memories and not inp.working_memory:
        return []
    closeness = float(inp.relationship_closeness_desire)
    emotion = inp.emotion_primary.strip().lower()
    last_age = _last_user_age(inp, now)
    emotional_fit = 0.45
    intent = ExpressionIntent.NEW_TOPIC
    primary = DialogueAction.SHARE
    topic: str | None = "今天突然想到的一件事"
    if closeness >= 0.75 and (emotion in _TENDER_EMOTIONS or closeness >= 0.8):
        if last_age is None or last_age > timedelta(hours=12):
            emotional_fit = 0.88
            intent = ExpressionIntent.EMOTIONAL_EXPRESSION
            topic = None
            primary = DialogueAction.SHARE
    elif interests:
        topic = f"关于{interests[0]}的一点想法"
        intent = ExpressionIntent.SPONTANEOUS_SHARING
    return [
        ProactiveTopicCandidate(
            source=ProactiveTopicSource.SPONTANEOUS,
            topic=topic,
            relevance=0.52,
            freshness=0.78,
            personality_fit=0.5,
            emotional_fit=emotional_fit,
            conversational_value=0.55,
            repetition_penalty=0.1,
            created_at=now,
            expression_intent=intent,
            suggested_primary_action=primary,
            suggested_secondary_actions=[],
            topic_transition=TopicTransition.NEW_TOPIC,
            selection_notes="与旧话题无强绑定的自发表达",
        )
    ]


def _social_ping_candidates(
    inp: ProactiveTopicSelectionInput,
    now: datetime,
    interests: list[str],
    followup_blocked: bool,
) -> list[ProactiveTopicCandidate]:
    rows: list[ProactiveTopicCandidate] = []
    bare = not interests and inp.working_memory is None and not inp.recent_messages
    playful_relevance = 0.58 if bare else 0.42
    rows.append(
        ProactiveTopicCandidate(
            source=ProactiveTopicSource.SOCIAL_PING,
            topic=None,
            relevance=playful_relevance,
            freshness=0.95,
            personality_fit=0.48,
            emotional_fit=0.42,
            conversational_value=0.45 if bare else 0.4,
            repetition_penalty=0.05,
            created_at=now,
            expression_intent=ExpressionIntent.PLAYFUL_INTERACTION,
            suggested_primary_action=DialogueAction.REACT,
            topic_transition=TopicTransition.NONE,
            selection_notes="无明确主题时的轻量触达",
        )
    )
    greet_topic = _greeting_label(now)
    greet_relevance = 0.52 if interests else (0.38 if bare else 0.46)
    rows.append(
        ProactiveTopicCandidate(
            source=ProactiveTopicSource.SOCIAL_PING,
            topic=greet_topic,
            relevance=greet_relevance,
            freshness=0.9,
            personality_fit=0.5,
            emotional_fit=0.45,
            conversational_value=0.48,
            repetition_penalty=0.08,
            created_at=now,
            expression_intent=ExpressionIntent.CASUAL_GREETING,
            suggested_primary_action=_greeting_action(inp),
            topic_transition=TopicTransition.NONE,
            selection_notes="一句简单问候",
        )
    )
    if not followup_blocked and interests:
        rows.append(
            ProactiveTopicCandidate(
                source=ProactiveTopicSource.SOCIAL_PING,
                topic="在干嘛",
                relevance=0.38,
                freshness=0.7,
                personality_fit=0.45,
                emotional_fit=0.4,
                conversational_value=0.35,
                repetition_penalty=0.12,
                created_at=now,
                expression_intent=ExpressionIntent.CASUAL_CHECKIN,
                suggested_primary_action=DialogueAction.ASK,
                topic_transition=TopicTransition.NONE,
                selection_notes="轻松确认对方状态",
            )
        )
    return rows


def _can_open_after_close(item: ProactiveTopicCandidate, inp: ProactiveTopicSelectionInput) -> bool:
    if item.expression_intent == ExpressionIntent.CASUAL_GREETING:
        return True
    if item.topic_transition != TopicTransition.NEW_TOPIC or item.expression_intent not in {
        ExpressionIntent.NEW_TOPIC, ExpressionIntent.SPONTANEOUS_SHARING,
    }:
        return False
    old_topic = (inp.working_memory or {}).get("current_topic")
    if not isinstance(old_topic, str) or not item.topic:
        return True
    return not (topic_related(old_topic, item.topic) or topic_related(item.topic, old_topic))


def _candidate_allowed(
    item: ProactiveTopicCandidate,
    inp: ProactiveTopicSelectionInput,
    followup_blocked: bool,
    episode_closed: bool,
) -> bool:
    if _hard_blocked(item, episode_closed):
        return False
    if followup_blocked and item.expression_intent == ExpressionIntent.CASUAL_CHECKIN:
        return False
    if followup_blocked and item.suggested_primary_action == DialogueAction.ASK:
        return False
    if proactive_repeat_block(inp, topic=item.topic or "", source=item.source) == "topic_repeat":
        return False
    if episode_closed and item.source == ProactiveTopicSource.PREVIOUS_CONTEXT:
        return False
    if episode_closed and item.topic_transition == TopicTransition.CLOSE:
        return False
    return True


def _hard_blocked(item: ProactiveTopicCandidate, episode_closed: bool) -> bool:
    if episode_closed and item.topic_transition == TopicTransition.CLOSE:
        return True
    if episode_closed and item.expression_intent == ExpressionIntent.TOPIC_CONTINUATION and item.source == (
        ProactiveTopicSource.PREVIOUS_CONTEXT
    ):
        return True
    return False


def _topic_admitted(lifecycle: object, item: ProactiveTopicCandidate) -> bool:
    states = lifecycle if isinstance(lifecycle, list) else []
    return topic_admission(
        states, item.topic, authorization=TopicAuthorization.NONE, topic_id=item.topic_id,
    ).allowed


def _explicit_current_refusal(inp: ProactiveTopicSelectionInput) -> bool:
    working = inp.working_memory or {}
    topic = working.get("current_topic")
    states = working.get("topic_states")
    if not isinstance(topic, str) or not isinstance(states, list):
        return False
    admission = topic_admission(states, topic, authorization=TopicAuthorization.NONE)
    return not admission.allowed and not admission.fuzzy and admission.reason == "refused"


def _score(item: ProactiveTopicCandidate, inp: ProactiveTopicSelectionInput) -> float:
    base = (
        item.relevance * 0.28
        + item.freshness * 0.18
        + item.personality_fit * 0.22
        + item.emotional_fit * 0.18
        + item.conversational_value * 0.22
        - item.repetition_penalty * 0.45
    )
    if item.expression_intent == ExpressionIntent.EMOTIONAL_EXPRESSION:
        base += item.emotional_fit * 0.2
    if item.source == ProactiveTopicSource.SPONTANEOUS:
        base += inp.temporal_spontaneous_boost
    if item.source == ProactiveTopicSource.MEMORY_RECALL:
        wm = inp.working_memory or {}
        if _open_threads(wm.get("open_threads")) and item.topic:
            last_user = _last_user_content(inp)
            if topic_related(item.topic, last_user) or any(
                marker in (item.topic or "") for marker in ("面试", "简历", "明天")
            ):
                base += 0.12
    if item.source == ProactiveTopicSource.SOCIAL_PING and item.topic in (None, ""):
        base += 0.02
    if item.source == ProactiveTopicSource.SOCIAL_PING and item.expression_intent == ExpressionIntent.CASUAL_GREETING:
        base += 0.04
    return base


def _closing_state(inp: ProactiveTopicSelectionInput, now: datetime) -> tuple[bool, bool]:
    wm = inp.working_memory or {}
    topic = wm.get("current_topic")
    topic_closed = isinstance(topic, str) and (
        topic.strip() in _CLOSING_TOPIC_MARKERS or "晚安" in topic or "道别" in topic
    )
    closed = _last_user_closing(inp) or topic_closed
    if not closed:
        return False, False
    age = _last_user_age(inp, now)
    stale = age is None or age >= _STALE_EPISODE
    return closed, stale


def _last_user_content(inp: ProactiveTopicSelectionInput) -> str:
    return current_user_text([], inp.recent_messages)


def _cross_day(inp: ProactiveTopicSelectionInput, now: datetime) -> bool:
    """隔日按 now 所在时区的日历日，不按满 24 小时。"""
    moment = _last_user_moment(inp)
    if moment is None:
        return False
    return earlier_local_day(moment, now)


def _last_user_moment(inp: ProactiveTopicSelectionInput) -> datetime | None:
    for item in reversed(inp.recent_messages):
        if str(item.get("sender_type")) != "user":
            continue
        created = item.get("created_at")
        if isinstance(created, str):
            try:
                return _aware(datetime.fromisoformat(created.replace("Z", "+00:00")))
            except ValueError:
                return None
        if isinstance(created, datetime):
            return _aware(created)
        return None
    return None


def _last_user_age(inp: ProactiveTopicSelectionInput, now: datetime) -> timedelta | None:
    for item in reversed(inp.recent_messages):
        if str(item.get("sender_type")) != "user":
            continue
        created = item.get("created_at")
        if isinstance(created, str):
            try:
                moment = datetime.fromisoformat(created.replace("Z", "+00:00"))
            except ValueError:
                moment = None
        elif isinstance(created, datetime):
            moment = created
        else:
            moment = None
        if moment is not None:
            return now - _aware(moment)
        return timedelta(hours=1)
    return None


def _last_user_closing(inp: ProactiveTopicSelectionInput) -> bool:
    text = _last_user_content(inp)
    return bool(text and (is_user_closing(text) or any(phrase in text for phrase in _CLOSING_PHRASES)))


def _freshness_from_age(age: timedelta | None) -> float:
    if age is None:
        return 0.5
    hours = age.total_seconds() / 3600
    if hours <= 2:
        return 0.95
    if hours <= 8:
        return 0.75
    if hours <= 24:
        return 0.55
    return 0.35


def _topic_repeat_penalty(inp: ProactiveTopicSelectionInput, topic: str, source: ProactiveTopicSource) -> float:
    block = proactive_repeat_block(inp, topic=topic, source=source)
    if block == "topic_repeat":
        return 0.82
    since = _aware(inp.now) - _REPEAT_LOOKBACK
    hits = 0
    for raw in inp.recent_proactive_outreach:
        log = _coerce_outreach(raw)
        if log.selected_source != source.value:
            continue
        if (log.topic_label or "").strip() != topic.strip():
            continue
        if log.created_at is not None and log.created_at < since:
            continue
        hits += 1
    if hits >= 2:
        return 0.75
    if hits == 1:
        return 0.35
    return 0.05


def _resolve_interests(inp: ProactiveTopicSelectionInput) -> list[str]:
    if inp.persona_interests:
        return list(inp.persona_interests)
    return resolve_persona_interests(inp.core_traits, inp.archive)


def _open_threads(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list):
        return []
    rows: list[dict[str, object]] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        status = str(item.get("status", "open")).lower()
        if status not in {"open", "pending"}:
            continue
        rows.append(item)
    return rows


def _memory_label(raw: dict[str, Any]) -> str:
    for key in ("title", "summary", "content"):
        value = raw.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()[:128]
    return ""


def _greeting_label(now: datetime) -> str:
    hour = _aware(now).hour
    if PROACTIVE_QUIET_END_HOUR <= hour < 11:
        return "早上好"
    if 11 <= hour < 17:
        return "你好"
    if 17 <= hour < 22:
        return "晚上好"
    return "你好"


def _greeting_action(inp: ProactiveTopicSelectionInput) -> DialogueAction:
    choice = preferred_greeting_action(inp.core_traits, inp.archive, inp.communication_preferences)
    try:
        return DialogueAction(choice)
    except ValueError:
        return DialogueAction.ASK


def _trailing_companion_without_user(messages: list[ProactiveMessage]) -> bool:
    if not messages:
        return False
    for item in reversed(messages):
        if item.sender_type == "user":
            return False
        if item.sender_type == "companion":
            return True
    return False


def _coerce_outreach(raw: dict[str, Any]) -> ProactiveOutreachLog:
    created = raw.get("created_at")
    moment: datetime | None = None
    if isinstance(created, str):
        try:
            moment = datetime.fromisoformat(created.replace("Z", "+00:00"))
        except ValueError:
            moment = None
    elif isinstance(created, datetime):
        moment = created
    payload = dict(raw)
    payload["created_at"] = moment
    return ProactiveOutreachLog.model_validate(payload)


def _default_reason(pick: ProactiveTopicCandidate) -> str:
    return f"选用 {pick.source.value}，表达意图 {pick.expression_intent.value}"


def _aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value