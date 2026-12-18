"""本地规则决定用户回合走普通直连还是完整决策链路，不增加模型分类请求。"""

from __future__ import annotations

import re
from enum import StrEnum

from app.modules.dialogue.domain.quiet_policy import requires_response, user_requests_silence
from app.modules.dialogue.domain.relationship_assertion import user_message_has_friction
from app.modules.dialogue.domain.speech_turn import is_user_closing, rejects_current_topic
_BOUNDARY_MARKERS = (
    "别再提",
    "不要再提",
    "永远别",
    "以后都别",
    "不要再联系",
    "别联系我",
    "分手",
    "拉黑",
    "删除好友",
)

_RELATION_FEEDBACK = (
    "好生硬",
    "没情感",
    "太冷",
    "太冰冷",
    "像机器人",
    "像 ai",
    "像ai",
    "不像真人",
    "说教",
    "讲道理",
    "分析我",
)

_FACT_CONFLICT_MARKERS = (
    "说错了",
    "记错了",
    "不是这样的",
    "你搞错",
    "刚才说错",
    "其实是",
    "改成",
    "更正",
)

_STYLE_REQUESTS = ("随便聊", "自然一点", "轻松一点", "轻松点", "别太正式", "别那么正式", "别老分析", "少分析")
_STYLE_TARGETS = ("你说话", "你讲话", "你聊天", "你回复", "你回答", "你偶尔说话", "你有时候说话", "你总是说话")
_SHARED_CONVERSATION = ("咱俩", "我们", "跟我", "和我")
_AFFECTION_QUESTIONS = ("想我", "想念我", "喜欢我", "在乎我", "在意我", "爱我", "惦记我", "关心我")
_AFFECTION_SHARES = ("我想你", "好想你", "有点想你", "挺想你", "很想你", "想念你", "我喜欢你", "我爱你", "我在乎你")
_AFFECTION_SIGNAL = re.compile(
    "(?:" + "|".join(re.escape(marker) for marker in (*_AFFECTION_QUESTIONS, *_AFFECTION_SHARES)) + r")(?=$|[\s，。！？!?、,；;]|了|吗|么|呢|吧|呀|啊|的程度|多少|多一点)"
)
_AFFECTION_REJECTIONS = ("不想你", "不喜欢你", "不爱你", "别想我", "别喜欢我", "别爱我", "想你帮", "想你给", "想你做", "想你应该", "想你能", "想你可以", "想我帮", "想我做", "想我给")
_PRESSURE_REQUESTS = ("不用报备", "别催我", "不要催我", "别等我", "不必等我")


def relationship_exchange_guidance(user_message: str) -> dict[str, str] | None:
    """识别明确的亲密邀约和交流偏好，避免把友好的互动引向关系冲突。"""
    text = user_message.strip()
    if not text or user_message_has_friction(text) or any(marker in text for marker in _BOUNDARY_MARKERS):
        return None
    feedback = next((marker for marker in _RELATION_FEEDBACK if marker in text), None)
    style_addressed = any(marker in text for marker in _STYLE_TARGETS)
    style_requested = any(marker in text for marker in _STYLE_REQUESTS)
    if (
        (style_addressed and (feedback is not None or style_requested))
        or (style_requested and any(marker in text for marker in _SHARED_CONVERSATION))
        or (feedback is not None and f"你{feedback}" in text)
    ):
        return {
            "kind": "communication_preference",
            "guidance": "用户正在调整双方的交流方式。真诚回应具体反馈，在这一句话里自然展示调整。交流方式可以变化，自己的观点仍可在真正涉及该观点时表达。普通偏好反馈无需辩护或争论。",
        }
    if any(marker in text for marker in _PRESSURE_REQUESTS) or ("你" in text and ("给我压力" in text or "给我太大压力" in text)):
        return {
            "kind": "reassurance",
            "guidance": "用户在说明可接受的联系节奏。给出温和、具体的回应，尊重对方的时间和空间。表达在意时让用户拥有自由，不要求回复、证明或解释。",
        }
    if any(marker in text for marker in _AFFECTION_REJECTIONS):
        return None
    if _AFFECTION_SIGNAL.search(text):
        return {
            "kind": "affection",
            "guidance": "用户在表达亲近或询问你对这段关系的感受。根据当前真实的情感和关系状态，先用自然、具体的口语表达自己的在意或程度；克制的性格也可以坦率表达温柔。这个场景允许亲密，不需要证明独立性、解释感情如何计量或评价用户的表达方式。",
        }
    return None


class TurnProcessingMode(StrEnum):
    DIRECT = "direct"
    DEEP = "deep"


def route_user_turn(
    user_message: str,
    *,
    memory_evidence: list[dict[str, object]],
    interaction_mode: str,
    relationship_detail: dict[str, object] | None,
    emotion_detail: dict[str, object] | None,
) -> TurnProcessingMode:
    text = user_message.strip()
    if rejects_current_topic(text):
        return TurnProcessingMode.DEEP
    if is_user_closing(text):
        return TurnProcessingMode.DEEP
    if any(marker in text for marker in _BOUNDARY_MARKERS):
        return TurnProcessingMode.DEEP
    if any(marker in text for marker in _RELATION_FEEDBACK):
        return TurnProcessingMode.DEEP
    if any(marker in text for marker in _FACT_CONFLICT_MARKERS):
        return TurnProcessingMode.DEEP
    if _memory_evidence_conflict(memory_evidence):
        return TurnProcessingMode.DEEP
    if user_requests_silence(text) and not requires_response(text):
        return TurnProcessingMode.DIRECT
    if interaction_mode in {"paused", "quiet"} and _high_tension_state(relationship_detail, emotion_detail):
        return TurnProcessingMode.DEEP
    return TurnProcessingMode.DEEP if _acute_emotion_crisis(text) else TurnProcessingMode.DIRECT


def _memory_evidence_conflict(memory_evidence: list[dict[str, object]]) -> bool:
    for item in memory_evidence:
        if item.get("status") == "conflict":
            return True
    return False


def _high_tension_state(
    relationship_detail: dict[str, object] | None,
    emotion_detail: dict[str, object] | None,
) -> bool:
    detail = relationship_detail or {}
    tension = detail.get("current_tension")
    if isinstance(tension, (int, float)) and float(tension) >= 0.75:
        return True
    emotion = emotion_detail or {}
    intensity = emotion.get("intensity")
    return isinstance(intensity, (int, float)) and float(intensity) >= 0.85


def _acute_emotion_crisis(text: str) -> bool:
    lowered = text.lower()
    crisis = ("想死", "活不下去", "自杀", "伤害自己", "别活了", "不想活了")
    return any(item in lowered for item in crisis)
