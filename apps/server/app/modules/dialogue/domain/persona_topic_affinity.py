"""基于人格档案与 core_traits 估计话题候选的人格贴合度，不用 MBTI 硬编码结论。"""

from __future__ import annotations

from typing import Any

from app.modules.dialogue.domain.proactive_topics import ProactiveTopicSource
from app.modules.memory.domain.retrieval import topic_related

_DEPTH_MARKERS = ("深思", "倾听", "内敛", "安静", "细节", "复盘", "理解")
_OUTWARD_MARKERS = ("即兴", "发散", "分享", "热情", "新鲜", "外向", "探索", "轻松")
_SOCIAL_MARKERS = ("问候", "寒暄", "陪伴", "在场", "冒泡")


def list_trait_lines(*parts: object) -> list[str]:
    rows: list[str] = []
    for part in parts:
        if part is None:
            continue
        if isinstance(part, str):
            stripped = part.strip()
            if stripped:
                rows.append(stripped)
            continue
        if isinstance(part, list):
            for item in part:
                if isinstance(item, str) and item.strip():
                    rows.append(item.strip())
    return rows


def resolve_persona_interests(core_traits: dict[str, Any] | None, archive: dict[str, Any] | None) -> list[str]:
    traits = core_traits or {}
    direct = traits.get("interest_tendency")
    if isinstance(direct, list):
        cleaned = [str(item).strip() for item in direct if str(item).strip()]
        if cleaned:
            return cleaned
    if archive is None:
        return []
    identity = archive.get("identity")
    if isinstance(identity, dict):
        tendency = identity.get("interest_tendency")
        if isinstance(tendency, list):
            return [str(item).strip() for item in tendency if str(item).strip()]
    return []


def personality_fit_for_source(
    source: ProactiveTopicSource,
    topic: str | None,
    *,
    core_traits: dict[str, Any] | None,
    archive: dict[str, Any] | None,
    communication_preferences: dict[str, Any] | None = None,
    declared_interests: list[str] | None = None,
) -> float:
    interests = list(declared_interests or []) or resolve_persona_interests(core_traits, archive)
    attention = list_trait_lines((core_traits or {}).get("attention"))
    if archive and isinstance(archive.get("identity"), dict):
        identity = archive["identity"]
        attention.extend(
            list_trait_lines(
                identity.get("attention"),
                identity.get("natural_behavior"),
                identity.get("communication_tendency"),
                identity.get("social_tendency"),
            )
        )
    comm = list_trait_lines((communication_preferences or {}).get("style"), (communication_preferences or {}).get("pace"))
    corpus = " ".join(attention + comm + interests)
    depth = _marker_density(corpus, _DEPTH_MARKERS)
    outward = _marker_density(corpus, _OUTWARD_MARKERS)
    social = _marker_density(corpus, _SOCIAL_MARKERS)
    label = topic or ""

    if source == ProactiveTopicSource.PERSONA_INTEREST:
        if label and interests and (label in interests or any(topic_related(label, interest) for interest in interests)):
            return min(1.0, 0.72 + 0.08 * min(len(interests), 3))
        return 0.55 if interests else 0.42

    if source == ProactiveTopicSource.ATTENTION_TOPICS:
        if label and any(topic_related(label, item) for item in attention + interests):
            return min(1.0, 0.66 + 0.1 * depth)
        return 0.54

    if source == ProactiveTopicSource.MEMORY_RECALL:
        if label and any(topic_related(label, item) for item in attention + interests):
            return min(1.0, 0.6 + 0.12 * depth + 0.05 * outward)
        return 0.52 + 0.08 * depth

    if source == ProactiveTopicSource.PREVIOUS_CONTEXT:
        return min(1.0, 0.5 + 0.14 * depth + 0.06 * social)

    if source == ProactiveTopicSource.SPONTANEOUS:
        return min(1.0, 0.48 + 0.18 * outward + 0.06 * social)

    if source == ProactiveTopicSource.SOCIAL_PING:
        return min(1.0, 0.46 + 0.16 * social + 0.08 * outward)

    return 0.5


def preferred_greeting_action(
    core_traits: dict[str, Any] | None,
    archive: dict[str, Any] | None,
    communication_preferences: dict[str, Any] | None,
) -> str:
    """返回 share / ask / react 之一，供社交问候候选参考，不强制决策。"""
    from app.modules.dialogue.domain.enums import DialogueAction

    fit_share = personality_fit_for_source(
        ProactiveTopicSource.SPONTANEOUS,
        None,
        core_traits=core_traits,
        archive=archive,
        communication_preferences=communication_preferences,
    )
    fit_social = personality_fit_for_source(
        ProactiveTopicSource.SOCIAL_PING,
        None,
        core_traits=core_traits,
        archive=archive,
        communication_preferences=communication_preferences,
    )
    if fit_share >= fit_social + 0.08:
        return DialogueAction.SHARE.value
    if fit_social >= fit_share + 0.08:
        return DialogueAction.REACT.value
    return DialogueAction.ASK.value


def _marker_density(text: str, markers: tuple[str, ...]) -> float:
    if not text:
        return 0.0
    hits = sum(1 for item in markers if item in text)
    return min(1.0, hits / 4)