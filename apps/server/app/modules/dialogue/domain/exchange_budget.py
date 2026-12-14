"""倾听窗口和这一轮的交流预算。Python 决定听、短回还是停，不另调模型。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from app.modules.audio.domain.expression import UtteranceTone
from app.modules.dialogue.domain.enums import DialogueAction, SelfMotivationKind, TopicTransition
from app.modules.dialogue.domain.speech_turn import TurnShape, asks_for_guidance, build_turn_shape
from app.modules.dialogue.domain.suggestion import ModelDecisionSuggestion
from app.modules.memory.domain.topic_lifecycle import classify_topic_command

_LISTEN = ("先听我说完", "先听我说", "让我说完", "先别打断", "你先听着")
_YIELD = ("你说吧", "说完了", "你怎么看", "我说完了", "到你了")
_QUOTE_SPAN = re.compile(r"「[^」]*」|『[^』]*』|“[^”]*”|\"[^\"]*\"|'[^']*'")
_WINDOW = timedelta(minutes=30)
_LOOKBACK = 18
_REFUSAL = {"reject", "answer_once", "shelve", "close_topic", "user_only"}


@dataclass(frozen=True)
class ListeningWindow:
    active: bool
    confirm_allowed: bool


def detect_listening(messages: list[dict[str, object]], now: datetime) -> ListeningWindow:
    """最近 18 条、30 分钟内的倾听请求。让出或明确提问之后窗口结束。"""
    window: list[tuple[str, str]] = []
    moment = _aware(now)
    for item in messages[-_LOOKBACK:]:
        created = _stamp(item.get("created_at"))
        if created is not None and moment - created > _WINDOW:
            continue
        content = str(item.get("content") or "").strip()
        if content:
            window.append((_sender(item), content))
    cue_at = None
    for index, (sender, content) in enumerate(window):
        if sender == "user" and any(mark in content for mark in _LISTEN):
            cue_at = index
    if cue_at is None:
        return ListeningWindow(False, False)
    if _ends_listening(window[cue_at][1]):
        return ListeningWindow(False, False)
    after = window[cue_at + 1 :]
    for sender, content in after:
        if sender == "user" and _ends_listening(content):
            return ListeningWindow(False, False)
    companion_after = any(sender == "companion" for sender, _content in after)
    return ListeningWindow(True, not companion_after)


def apply_exchange_budget(
    suggestion: ModelDecisionSuggestion,
    user_text: str,
    *,
    listening: ListeningWindow,
) -> tuple[ModelDecisionSuggestion, TurnShape, dict[str, object]]:
    """硬边界已经生效时保持安静。明确问题优先于倾听和暂停。"""
    if suggestion.primary_action == DialogueAction.QUIET or not suggestion.should_send:
        shape = build_turn_shape("quiet", user_text, exchange_mode="pause")
        return suggestion, shape, {"exchange_mode": "pause", "exchange": "held"}
    mode = _resolve_mode(suggestion, user_text, listening)
    forbid = _forbid_decoration(suggestion, user_text, listening, mode)
    if mode == "pause" or (mode == "listen" and not listening.confirm_allowed):
        quiet = suggestion.model_copy(update={
            "primary_action": DialogueAction.QUIET,
            "secondary_actions": [],
            "should_send": False,
            "resolved_intent": None,
        })
        shape = build_turn_shape("quiet", user_text, exchange_mode="pause")
        reason = "pause" if mode == "pause" else "listening"
        return quiet, shape, {"exchange_mode": mode, "exchange": reason}
    confirm = mode == "listen" and listening.confirm_allowed
    updated = _short_confirm(suggestion) if confirm else suggestion
    shape = build_turn_shape(
        updated.primary_action.value,
        user_text,
        exchange_mode="brief" if confirm else mode,
        listen_confirm=confirm,
        forbid_decoration=forbid,
    )
    audit = {"exchange_mode": "listen" if confirm else mode, "exchange": "listen_confirm" if confirm else mode}
    return updated, shape, audit


def _resolve_mode(
    suggestion: ModelDecisionSuggestion,
    user_text: str,
    listening: ListeningWindow,
) -> str:
    if _needs_answer(user_text):
        if suggestion.user_need.exchange_mode == "brief":
            return "brief"
        return "normal"
    if listening.active:
        return "listen"
    hint = suggestion.user_need.exchange_mode
    if hint in {"pause", "brief"}:
        return hint
    return "normal"


def _needs_answer(user_text: str) -> bool:
    visible = _outside_quotes(user_text)
    return "?" in visible or "？" in visible or asks_for_guidance(visible)


def _short_confirm(suggestion: ModelDecisionSuggestion) -> ModelDecisionSuggestion:
    update: dict[str, object] = {
        "primary_action": DialogueAction.RESPOND,
        "secondary_actions": [],
        "should_send": True,
    }
    if suggestion.topic.transition not in {None, TopicTransition.NONE}:
        update["topic"] = suggestion.topic.model_copy(update={
            "transition": TopicTransition.NONE,
            "topic_id": None,
        })
    return suggestion.model_copy(update=update)


def _forbid_decoration(
    suggestion: ModelDecisionSuggestion,
    user_text: str,
    listening: ListeningWindow,
    mode: str,
) -> bool:
    if suggestion.fact_check.should_correct or listening.active or mode in {"listen", "pause"}:
        return True
    if user_text.strip():
        kind = classify_topic_command(user_text, current_topic=None).kind
        if kind in _REFUSAL:
            return True
    tone = suggestion.resolved_intent.utterance_tone if suggestion.resolved_intent is not None else None
    return tone in {UtteranceTone.FIRM, UtteranceTone.SUBDUED} and suggestion.self_motivation.kind in {
        SelfMotivationKind.ASSERT_STANCE,
        SelfMotivationKind.EXPRESS_GRIEVANCE,
    }


def _ends_listening(text: str) -> bool:
    visible = _outside_quotes(text)
    return _needs_answer(visible) or any(mark in visible for mark in _YIELD)


def _outside_quotes(text: str) -> str:
    return _QUOTE_SPAN.sub(" ", text)


def _sender(item: dict[str, object]) -> str:
    sender = str(item.get("sender_type") or item.get("role") or "")
    if sender in {"companion", "assistant"}:
        return "companion"
    if sender == "user":
        return "user"
    return sender


def _stamp(value: object) -> datetime | None:
    if isinstance(value, datetime):
        return _aware(value)
    if isinstance(value, str) and value.strip():
        try:
            return _aware(datetime.fromisoformat(value))
        except ValueError:
            return None
    return None


def _aware(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        return moment.replace(tzinfo=UTC)
    return moment
