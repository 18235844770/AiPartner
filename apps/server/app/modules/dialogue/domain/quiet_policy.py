"""本轮回复边界、结束交流，以及 Quiet 过用闸。

联系限制的持久化不在这里落库。这里只识别，并把已经确定的边界应用到建议上。
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum

from app.modules.audio.domain.expression import UtteranceTone
from app.modules.dialogue.domain.decision import DecisionMotivation, DecisionTopic
from app.modules.dialogue.domain.enums import DialogueAction, TopicTransition
from app.modules.dialogue.domain.outreach_hold import TEMPORARY_HOLD, end_of_local_day
from app.modules.dialogue.domain.speech_turn import asks_for_guidance, is_bare_acknowledgement, is_social_signal
from app.modules.dialogue.domain.suggestion import ModelDecisionSuggestion, ResolvedIntent, SelfMotivation, UserNeed
from app.modules.state.domain.enums import InteractionMode, OutreachHold
from app.modules.state.domain.snapshots import InteractionState

# 保留该次数供观测。没有待答内容时，不再用它强制开口。
MAX_CONSECUTIVE_QUIET = 1

_THIS_TURN = (
    "这条不用回",
    "这句不用回",
    "先别回",
    "别回了",
    "不用回",
    "不必回",
    "不用回复",
    "先别说话",
    "别说话",
    "稍后说",
    "一会儿再说",
    "我先安静",
    "你安静",
    "保持安静",
    "先闭嘴",
)

_CLOSE = (
    "我先睡了",
    "今天就这样",
    "今天就到这",
    "今天就到这儿",
    "先睡了",
    "晚安",
    "拜拜",
    "再见",
    "先这样",
    "就这样吧",
    "我去忙",
    "我去睡觉",
    "回头聊",
    "改天聊",
)

_STOP_CONTACT = (
    "先别理我",
    "别再理我",
    "不要再理我",
    "别再联系",
    "不要再联系",
    "别再找我",
    "不要再找我",
    "停止联系",
    "停止主动联系",
    "别联系我",
    "不要联系我",
    "先别联系我",
    "以后别主动联系",
    "以后不要主动联系",
    "别再主动联系",
    "不要再主动联系",
    "别主动联系我",
    "不要主动联系我",
    "永远别主动联系",
    "再也不要主动联系",
    "别主动找我",
    "不要主动找我",
    "别再主动找我",
    "不要再主动找我",
    "以后别主动找我",
    "以后不要主动找我",
)

_REST_OF_DAY = (
    "今天不想聊",
    "今天不想说话",
    "今天别聊",
    "今天别找我",
    "今天先别联系",
    "今天不想说话了",
    "今天别主动联系",
    "今天不要主动联系",
    "今天别主动找我",
    "今天不要主动找我",
    "今天别再主动联系",
    "今天别再主动找我",
)

_TEMPORARY = (
    "安静一会儿",
    "安静一下",
    "想安静",
    "让我安静",
    "自己安静",
    "先安静",
    "我想静静",
    "让我静静",
    "需要安静",
)

_RESUME = (
    "可以联系我了",
    "你可以联系我了",
    "你可以找我了",
    "可以找我了",
    "恢复联系",
    "你可以理我了",
    "可以理我了",
    "现在可以聊了",
)

_DONT_ASK = ("别问", "不用问", "不要问", "别再问")
_PLEASE_ANSWER = ("请回答", "回答我", "告诉我", "直接说", "直接回答", "请说")
_HYPOTHESIS = ("如果", "假如", "要是", "万一", "倘若", "假设", "若是")
_NEGATION = ("不是让你", "不是要你", "我没说", "我没有说", "并不是", "并非", "别理解成", "不要理解成", "不是叫你")
_REPORTED = ("你说", "他说", "她说", "别人说", "刚才说", "所谓")
_QUOTE_SPAN = re.compile(r"「[^」]*」|“[^”]*”|\"[^\"]*\"|'[^']*'")
_CLAUSE_SPLIT = re.compile(r"[。！？!?；;，,\n]+")

_GREETINGS = (
    "你好",
    "嗨",
    "哈喽",
    "hello",
    "hi",
    "在吗",
    "早上好",
    "下午好",
    "晚上好",
)

_EMOTION_SHARE = (
    "难过",
    "开心",
    "害怕",
    "焦虑",
    "不安",
    "委屈",
    "生气",
    "郁闷",
    "想你",
    "想念",
    "喜欢你",
    "爱你",
    "心情",
    "心里",
    "难受",
    "孤独",
    "寂寞",
    "压力",
)

_RELATIONSHIP_CUES = (
    "我们",
    "陪我",
    "在不在",
    "理我",
    "关心我",
    "在意我",
    "分手",
    "喜欢你",
    "爱你",
)

_REQUEST_CUES = (
    "帮我",
    "告诉我",
    "跟我说",
    "你说",
    "聊聊",
    "听我说",
    "想听听",
    "请你",
)

_ALL_CUES = (
    *_THIS_TURN,
    *_CLOSE,
    *_STOP_CONTACT,
    *_REST_OF_DAY,
    *_TEMPORARY,
    *_RESUME,
    *_DONT_ASK,
    *_PLEASE_ANSWER,
)


class BoundaryRecognition(StrEnum):
    NONE = "none"
    DIRECT = "direct"
    QUOTED = "quoted"
    HYPOTHETICAL = "hypothetical"
    NEGATED = "negated"
    ANSWER_WITHOUT_ASKING = "answer_without_asking"


class ReplyLimit(StrEnum):
    NONE = "none"
    THIS_TURN_QUIET = "this_turn_quiet"
    CLOSE = "close"


class ContactChange(StrEnum):
    UNCHANGED = "unchanged"
    TEMPORARY = "temporary"
    REST_OF_DAY = "rest_of_day"
    STOP_CONTACT = "stop_contact"
    RESUME = "resume"


@dataclass(frozen=True)
class UserBoundary:
    """明确边界的识别结果。reason 是原因码，不含用户原文。"""

    recognition: BoundaryRecognition
    reply_limit: ReplyLimit
    contact_change: ContactChange
    until: datetime | None
    reason: str
    answer_without_asking: bool = False

    @property
    def explicit(self) -> bool:
        if self.recognition not in {BoundaryRecognition.DIRECT, BoundaryRecognition.ANSWER_WITHOUT_ASKING}:
            return False
        return (
            self.reply_limit != ReplyLimit.NONE
            or self.contact_change != ContactChange.UNCHANGED
            or self.answer_without_asking
        )

    def public_dict(self) -> dict[str, object]:
        return {
            "recognition": self.recognition.value,
            "reply_limit": self.reply_limit.value,
            "contact_change": self.contact_change.value,
            "reason": self.reason,
            "answer_without_asking": self.answer_without_asking,
            "until": self.until.isoformat() if self.until is not None else None,
        }


def boundary_from_metadata(metadata: object) -> UserBoundary | None:
    if not isinstance(metadata, dict):
        return None
    raw = metadata.get("user_boundary")
    if not isinstance(raw, dict):
        return None
    try:
        until_raw = raw.get("until")
        until = datetime.fromisoformat(until_raw) if isinstance(until_raw, str) and until_raw else None
        return UserBoundary(
            recognition=BoundaryRecognition(str(raw.get("recognition") or "none")),
            reply_limit=ReplyLimit(str(raw.get("reply_limit") or "none")),
            contact_change=ContactChange(str(raw.get("contact_change") or "unchanged")),
            until=until,
            reason=str(raw.get("reason") or "none"),
            answer_without_asking=bool(raw.get("answer_without_asking")),
        )
    except (ValueError, TypeError):
        return None


def classify_user_boundary(text: str | None, *, now: datetime, timezone: str) -> UserBoundary:
    """区分直接命令、引用、假设、否定，以及“别问但请回答”。

    “这条不用回”只限制本轮。“先别联系我”才设置联系限制。“今天”按用户时区截止。
    """
    raw = (text or "").strip()
    if not raw:
        return _empty("none")
    direct_parts: list[str] = []
    skipped: list[str] = []
    for clause in _clauses(raw):
        kind = _clause_disposition(clause)
        if kind == "direct":
            direct_parts.append(_QUOTE_SPAN.sub(" ", clause))
        elif _has_cue(clause) or _has_cue(_QUOTE_SPAN.sub(" ", clause)):
            skipped.append(kind)
    direct_clauses = [part.strip() for part in direct_parts if part.strip()]
    direct = " ".join(direct_clauses)
    if not direct and skipped:
        return _empty(_preferred_skip(skipped))
    answer = _answer_without_asking(direct)
    this_turn = _command_hits(direct_clauses, _THIS_TURN)
    if this_turn and any(cue in direct for cue in _PLEASE_ANSWER):
        this_turn = []
        answer = True
    close = _command_hits(direct_clauses, _CLOSE)
    stop = _command_hits(direct_clauses, _STOP_CONTACT)
    rest = _command_hits(direct_clauses, _REST_OF_DAY)
    stop = _drop_today_scoped(direct_clauses, stop, rest)
    temporary = _drop_contained(_command_hits(direct_clauses, _TEMPORARY), this_turn)
    resume = _command_hits(direct_clauses, _RESUME)
    contact = ContactChange.UNCHANGED
    until: datetime | None = None
    if stop:
        contact = ContactChange.STOP_CONTACT
    elif rest:
        contact = ContactChange.REST_OF_DAY
        until = end_of_local_day(now, timezone)
    elif temporary:
        contact = ContactChange.TEMPORARY
        until = _aware(now) + TEMPORARY_HOLD
    elif resume:
        contact = ContactChange.RESUME
    reply = ReplyLimit.NONE
    if answer:
        reply = ReplyLimit.NONE
    elif this_turn:
        reply = ReplyLimit.THIS_TURN_QUIET
    elif close:
        reply = ReplyLimit.CLOSE
    if reply == ReplyLimit.NONE and contact == ContactChange.UNCHANGED and not answer:
        if skipped:
            return _empty(_preferred_skip(skipped))
        return _empty("none")
    recognition = BoundaryRecognition.ANSWER_WITHOUT_ASKING if answer and reply == ReplyLimit.NONE else BoundaryRecognition.DIRECT
    return UserBoundary(
        recognition=recognition,
        reply_limit=reply,
        contact_change=contact,
        until=until,
        reason=_reason_code(reply, contact, answer),
        answer_without_asking=answer,
    )


def apply_contact_to_interaction(
    current: InteractionState,
    boundary: UserBoundary,
    *,
    message_id: uuid.UUID,
    received_at: datetime,
) -> InteractionState | None:
    """把联系限制和边界回执写进交互快照。普通开口不会走到这里。"""
    updated = current.model_copy(deep=True)
    updated.boundary_message_id = message_id
    updated.boundary_received_at = received_at
    updated.boundary_reply_limit = boundary.reply_limit.value
    change = boundary.contact_change
    if change == ContactChange.RESUME:
        updated.outreach_hold = OutreachHold.NONE
        updated.quiet_until = None
        if updated.mode == InteractionMode.QUIET:
            updated.mode = InteractionMode.AVAILABLE
    elif change == ContactChange.STOP_CONTACT:
        updated.outreach_hold = OutreachHold.STOP_CONTACT
        updated.mode = InteractionMode.QUIET
        updated.quiet_until = None
    elif change == ContactChange.TEMPORARY:
        if current.outreach_hold != OutreachHold.STOP_CONTACT:
            updated.outreach_hold = OutreachHold.TEMPORARY
            updated.mode = InteractionMode.QUIET
            updated.quiet_until = boundary.until
    elif change == ContactChange.REST_OF_DAY:
        if current.outreach_hold != OutreachHold.STOP_CONTACT:
            updated.outreach_hold = OutreachHold.REST_OF_DAY
            updated.mode = InteractionMode.QUIET
            updated.quiet_until = boundary.until
    if updated == current:
        return None
    return updated


def user_requests_silence(text: str) -> bool:
    lowered = text.strip().lower()
    if not lowered:
        return False
    boundary = classify_user_boundary(lowered, now=datetime.now(UTC), timezone="Asia/Shanghai")
    return boundary.reply_limit == ReplyLimit.THIS_TURN_QUIET


def requires_response(text: str) -> bool:
    """用户消息含问句、请求、情绪/关系表达、问候或短附和时，必须回应。"""
    stripped = text.strip()
    if not stripped:
        return False
    if user_requests_silence(stripped):
        return False
    if is_bare_acknowledgement(stripped) or is_social_signal(stripped):
        return True
    lowered = stripped.lower()
    if "?" in stripped or "？" in stripped:
        return True
    if any(cue in lowered for cue in _GREETINGS):
        return True
    if any(cue in lowered for cue in _REQUEST_CUES):
        return True
    if any(cue in lowered for cue in _EMOTION_SHARE):
        return True
    if any(cue in lowered for cue in _RELATIONSHIP_CUES):
        return True
    if _looks_like_question(stripped):
        return True
    return False


def is_substantive_share(text: str) -> bool:
    """用户在分享观点或经历，不能因为话说完了就 Quiet。明确收尾除外。"""
    stripped = text.strip()
    if len(stripped) < 8:
        return False
    if user_requests_silence(stripped):
        return False
    lowered = stripped.lower()
    if any(cue in lowered for cue in _CLOSE) and len(stripped) < 24:
        return False
    return True


def apply_quiet_gate(
    suggestion: ModelDecisionSuggestion,
    *,
    user_message: str | None,
    consecutive_quiet: int,
    user_triggered: bool,
    boundary: UserBoundary | None = None,
    now: datetime | None = None,
    timezone: str = "Asia/Shanghai",
) -> tuple[ModelDecisionSuggestion, dict[str, object]]:
    """硬边界对任何模型动作生效。主动回合不走这道闸。"""
    if not user_triggered:
        return suggestion, {}
    resolved = boundary
    if resolved is None:
        resolved = classify_user_boundary(user_message, now=now or datetime.now(UTC), timezone=timezone)
    original = suggestion.primary_action
    if resolved.reply_limit == ReplyLimit.THIS_TURN_QUIET:
        forced = _ensure_quiet(suggestion)
        return forced, _gate_audit(original, forced, resolved, "allowed_silence_request")
    if resolved.reply_limit == ReplyLimit.CLOSE:
        forced = _constrain_close(suggestion)
        reason = "user_closing" if _changed(suggestion, forced) else "user_closing"
        return forced, _gate_audit(original, forced, resolved, reason)

    message = (user_message or "").strip()
    quiet_like = suggestion.primary_action == DialogueAction.QUIET or not suggestion.should_send
    if resolved.answer_without_asking and quiet_like:
        forced = _strip_questions(_minimal_respond(suggestion, "用户要求直接回答"))
        return forced, _gate_audit(original, forced, resolved, "forced_requires_response")
    if not quiet_like:
        updated = _strip_questions(suggestion) if resolved.answer_without_asking else suggestion
        reason = "answer_without_asking" if resolved.answer_without_asking and _changed(suggestion, updated) else "pass"
        meta = _gate_audit(original, updated, resolved, reason)
        if consecutive_quiet > 0 and updated.should_send:
            meta["consecutive_quiet_reset"] = True
        return updated, meta

    if resolved.answer_without_asking or (requires_response(message) and not _soft_pause(suggestion, message)):
        forced = _strip_questions(_minimal_respond(suggestion, "用户消息需要回应，不能 Quiet"))
        return forced, _gate_audit(original, forced, resolved, "forced_requires_response")
    if is_substantive_share(message) and not _soft_pause(suggestion, message):
        forced = _minimal_respond(suggestion, "用户在分享实质内容，不能当作对话结束")
        return forced, _gate_audit(original, forced, resolved, "forced_substantive_share")
    forced = _ensure_quiet(suggestion)
    return forced, _gate_audit(original, forced, resolved, "allowed")


def align_user_closing(
    suggestion: ModelDecisionSuggestion,
    user_message: str | None,
) -> tuple[ModelDecisionSuggestion, dict[str, object]]:
    """用户在结束对话时，主行为用 close，并清掉换题和额外问句。"""
    if not user_message or not _is_direct_closing(user_message):
        return suggestion, {}
    if suggestion.primary_action == DialogueAction.QUIET or not suggestion.should_send:
        forced = _ensure_quiet(suggestion)
        return forced, {"action_alignment": DialogueAction.QUIET.value}
    if (
        suggestion.primary_action == DialogueAction.CLOSE
        and not suggestion.secondary_actions
        and suggestion.topic.transition == TopicTransition.CLOSE
        and suggestion.topic.topic_id is None
        and suggestion.proactive_topic_candidate_id is None
    ):
        return suggestion, {"action_alignment": DialogueAction.CLOSE.value}
    updated = _constrain_close(suggestion)
    return updated, {
        "action_alignment": "user_closing",
        "from_action": suggestion.primary_action.value,
    }


def this_turn_quiet_suggestion() -> ModelDecisionSuggestion:
    return ModelDecisionSuggestion(
        should_send=False,
        primary_action=DialogueAction.QUIET,
        motivation=DecisionMotivation(primary="遵守本轮静默"),
        user_need=UserNeed(summary="用户要求本轮不回复"),
        self_motivation=SelfMotivation(
            interest="没有",
            viewpoint="没有",
            desire_to_express="不说",
        ),
        topic=DecisionTopic(transition=TopicTransition.NONE),
        confidence=Decimal("1"),
        reasoning_summary="用户明确要求本轮不回复",
    )


def _is_direct_closing(text: str) -> bool:
    boundary = classify_user_boundary(text, now=datetime.now(UTC), timezone="Asia/Shanghai")
    return boundary.reply_limit == ReplyLimit.CLOSE


def _constrain_close(suggestion: ModelDecisionSuggestion) -> ModelDecisionSuggestion:
    if suggestion.primary_action == DialogueAction.QUIET or not suggestion.should_send:
        return _ensure_quiet(suggestion)
    update: dict[str, object] = {
        "should_send": True,
        "primary_action": DialogueAction.CLOSE,
        "secondary_actions": [],
        "topic": DecisionTopic(transition=TopicTransition.CLOSE),
        "proactive_topic_candidate_id": None,
    }
    if suggestion.resolved_intent is not None:
        update["resolved_intent"] = suggestion.resolved_intent.model_copy(
            update={
                "communicative_goal": DialogueAction.CLOSE.value,
                "content_focus": "结束这次交流",
                "supporting_motivations": [],
                "expression_tendency": "",
            }
        )
    return suggestion.model_copy(update=update)


def _minimal_respond(suggestion: ModelDecisionSuggestion, note: str) -> ModelDecisionSuggestion:
    reason = suggestion.reasoning_summary
    if note not in reason:
        reason = f"{reason}；{note}"
    return suggestion.model_copy(
        update={
            "should_send": True,
            "primary_action": DialogueAction.RESPOND,
            "secondary_actions": [],
            "topic": DecisionTopic(transition=TopicTransition.NONE),
            "memory_references": [],
            "proactive_topic_candidate_id": None,
            "emotional_motivation": None,
            "relationship_motivation": None,
            "resolved_intent": ResolvedIntent(
                communicative_goal=DialogueAction.RESPOND.value,
                selected_motivation="回应当前消息",
                content_focus="当前用户消息",
            ),
            "reasoning_summary": reason,
        }
    )


def _strip_questions(suggestion: ModelDecisionSuggestion) -> ModelDecisionSuggestion:
    secondary = [item for item in suggestion.secondary_actions if item != DialogueAction.ASK]
    primary = DialogueAction.RESPOND if suggestion.primary_action == DialogueAction.ASK else suggestion.primary_action
    if primary == suggestion.primary_action and secondary == list(suggestion.secondary_actions):
        return suggestion
    return suggestion.model_copy(update={"primary_action": primary, "secondary_actions": secondary})


def _ensure_quiet(suggestion: ModelDecisionSuggestion) -> ModelDecisionSuggestion:
    if suggestion.primary_action == DialogueAction.QUIET and not suggestion.should_send and not suggestion.secondary_actions:
        if suggestion.resolved_intent is None and suggestion.proactive_topic_candidate_id is None:
            return suggestion
    return suggestion.model_copy(
        update={
            "should_send": False,
            "primary_action": DialogueAction.QUIET,
            "secondary_actions": [],
            "proactive_topic_candidate_id": None,
            "resolved_intent": None,
        }
    )


def with_executed_action(validation: dict[str, object], action: DialogueAction) -> dict[str, object]:
    """后段改写动作之后，审计里的最终动作跟实际保存的决定一致。"""
    return {**validation, "final_action": action.value}


def _gate_audit(
    original: DialogueAction,
    final: ModelDecisionSuggestion,
    boundary: UserBoundary,
    rewrite_reason: str,
) -> dict[str, object]:
    return {
        "quiet_gate": rewrite_reason,
        "original_action": original.value,
        "final_action": final.primary_action.value,
        "should_send": final.should_send and final.primary_action != DialogueAction.QUIET,
        "boundary": boundary.public_dict(),
        "rewrite_reason": rewrite_reason,
    }


def _changed(before: ModelDecisionSuggestion, after: ModelDecisionSuggestion) -> bool:
    return before.primary_action != after.primary_action or before.should_send != after.should_send


def _empty(recognition: str) -> UserBoundary:
    try:
        kind = BoundaryRecognition(recognition)
    except ValueError:
        kind = BoundaryRecognition.NONE
    return UserBoundary(
        recognition=kind,
        reply_limit=ReplyLimit.NONE,
        contact_change=ContactChange.UNCHANGED,
        until=None,
        reason=kind.value,
    )


def _reason_code(reply: ReplyLimit, contact: ContactChange, answer: bool) -> str:
    parts: list[str] = []
    if reply == ReplyLimit.THIS_TURN_QUIET:
        parts.append("this_turn_silence")
    elif reply == ReplyLimit.CLOSE:
        parts.append("close_turn")
    if contact == ContactChange.TEMPORARY:
        parts.append("contact_temporary")
    elif contact == ContactChange.REST_OF_DAY:
        parts.append("contact_rest_of_day")
    elif contact == ContactChange.STOP_CONTACT:
        parts.append("contact_stop")
    elif contact == ContactChange.RESUME:
        parts.append("contact_resume")
    if answer:
        parts.append("answer_without_asking")
    return "+".join(parts) or "none"


def _answer_without_asking(text: str) -> bool:
    return any(cue in text for cue in _DONT_ASK) and any(cue in text for cue in _PLEASE_ANSWER)


def _command_hits(clauses: list[str], phrases: tuple[str, ...]) -> list[str]:
    """短句里的明确说法才算命令，避免长句里的偶然包含。"""
    found: list[str] = []
    for clause in clauses:
        compact = "".join(clause.split())
        for phrase in phrases:
            if phrase in clause and len(phrase) * 2 >= len(compact) and phrase not in found:
                found.append(phrase)
    return found


def _soft_pause(suggestion: ModelDecisionSuggestion, message: str) -> bool:
    """模型明确选择的停顿只在没有待答问题时成立。旧记录没有这个字段，仍按原规则回应。"""
    mode = getattr(suggestion.user_need, "exchange_mode", None)
    if mode != "pause":
        return False
    if "?" in message or "？" in message:
        return False
    return not asks_for_guidance(message)


def _drop_today_scoped(clauses: list[str], stop: list[str], rest: list[str]) -> list[str]:
    """「今天别主动联系」是当天限制，不因为里面含有停止说法而变成永久停止。"""
    if not rest:
        return stop
    kept: list[str] = []
    for phrase in stop:
        shadowed = False
        for clause in clauses:
            if phrase not in clause or "今天" not in clause:
                continue
            if any(mark in clause for mark in ("以后", "永远", "再也不")):
                continue
            if any(item in clause for item in rest):
                shadowed = True
        if not shadowed:
            kept.append(phrase)
    return kept


def _drop_contained(phrases: list[str], containers: list[str]) -> list[str]:
    return [
        phrase
        for phrase in phrases
        if not any(phrase != other and phrase in other for other in containers)
    ]


def _clauses(text: str) -> list[str]:
    parts = [item.strip() for item in _CLAUSE_SPLIT.split(text) if item.strip()]
    return parts or [text.strip()]


def _has_cue(text: str) -> bool:
    return any(cue in text for cue in _ALL_CUES)


def _earliest_cue(text: str) -> int | None:
    positions = [text.find(cue) for cue in _ALL_CUES if cue in text]
    found = [item for item in positions if item >= 0]
    return min(found) if found else None


def _marker_before_cue(text: str, markers: tuple[str, ...]) -> bool:
    at = _earliest_cue(text)
    if at is None:
        return False
    window = text[:at]
    return any(marker in window for marker in markers)


def _clause_disposition(clause: str) -> str:
    visible = _QUOTE_SPAN.sub(" ", clause)
    if _earliest_cue(visible) is None:
        if _earliest_cue(clause) is not None:
            return "quoted"
        return "direct"
    if _marker_before_cue(visible, _REPORTED):
        return "quoted"
    if _marker_before_cue(visible, _HYPOTHESIS):
        return "hypothetical"
    if _marker_before_cue(visible, _NEGATION):
        return "negated"
    return "direct"


def _preferred_skip(kinds: list[str]) -> str:
    if "negated" in kinds:
        return "negated"
    if "hypothetical" in kinds:
        return "hypothetical"
    if "quoted" in kinds:
        return "quoted"
    return "none"


def _looks_like_question(text: str) -> bool:
    starters = ("为什么", "怎么", "如何", "是否", "能不能", "可不可以", "会不会", "有没有", "什么")
    return any(text.startswith(item) or f" {item}" in f" {text}" for item in starters)


def _aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value
