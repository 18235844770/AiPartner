"""普通对话单请求：精简上下文、合成决策记录与本地 Quiet。"""

from __future__ import annotations

from decimal import Decimal

from app.config.settings import get_settings
from app.modules.dialogue.domain.decision import DecisionMotivation, DecisionTopic
from app.modules.dialogue.domain.enums import DialogueAction, TopicTransition
from app.modules.dialogue.domain.speech_turn import is_user_closing
from app.modules.dialogue.domain.suggestion import (
    ModelDecisionSuggestion,
    ResolvedIntent,
    SelfMotivation,
    UserNeed,
    considered_exchange,
)
from app.modules.dialogue.domain.turn_routing import TurnProcessingMode, route_user_turn


def dialogue_direct_mode_enabled() -> bool:
    return get_settings().dialogue_direct_mode_enabled


def resolve_user_turn_mode(
    user_message: str,
    *,
    memory_evidence: list[dict[str, object]],
    interaction_mode: str,
    relationship_detail: dict[str, object] | None,
    emotion_detail: dict[str, object] | None,
) -> TurnProcessingMode:
    if not dialogue_direct_mode_enabled():
        return TurnProcessingMode.DEEP
    return route_user_turn(
        user_message,
        memory_evidence=memory_evidence,
        interaction_mode=interaction_mode,
        relationship_detail=relationship_detail,
        emotion_detail=emotion_detail,
    )


def local_quiet_suggestion(user_message: str) -> ModelDecisionSuggestion:
    user_need, self_motivation = considered_exchange("用户希望暂时安静", "尊重边界保持沉默")
    del user_message
    return ModelDecisionSuggestion(
        should_send=False,
        primary_action=DialogueAction.QUIET,
        motivation=DecisionMotivation(primary="尊重边界", summary="用户要求减少回复"),
        user_need=user_need,
        self_motivation=self_motivation,
        topic=DecisionTopic(transition=TopicTransition.NONE),
        confidence=Decimal("0.9"),
        reasoning_summary="用户明确要求安静，本地判定无需模型回复",
    )


def synthesize_direct_suggestion(user_message: str) -> ModelDecisionSuggestion:
    text = user_message.strip()
    if is_user_closing(text):
        action = DialogueAction.CLOSE
        transition = TopicTransition.CLOSE
        goal = "自然道别"
    elif "?" in text or "？" in text or text.endswith("吗") or text.endswith("么"):
        action = DialogueAction.ASK
        transition = TopicTransition.CONTINUE
        goal = "回应并延续话题"
    else:
        action = DialogueAction.RESPOND
        transition = TopicTransition.CONTINUE
        goal = "自然闲聊"
    user_need, self_motivation = considered_exchange("日常交流", "顺势表达")
    topic_id = text[:32] if len(text) >= 4 else None
    return ModelDecisionSuggestion(
        should_send=True,
        primary_action=action,
        motivation=DecisionMotivation(primary="日常交流", summary="普通对话直连"),
        user_need=user_need,
        self_motivation=self_motivation,
        topic=DecisionTopic(topic_id=topic_id, transition=transition),
        confidence=Decimal("0.75"),
        reasoning_summary="普通对话单请求模式",
        resolved_intent=ResolvedIntent(
            communicative_goal=goal,
            selected_motivation="日常交流",
            content_focus=text[:64] or "当前消息",
        ),
    )