"""动态作息：人格基线、EMA 适应与例外（不绕过用户边界）。"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field

from app.modules.temporal.domain.clock import DayPart, daypart_at


class RoutineSegment(str, Enum):
    DAWN = "dawn"
    MORNING = "morning"
    AFTERNOON = "afternoon"
    EVENING = "evening"
    NIGHT = "night"
    LATE_NIGHT = "late_night"


_SEGMENT_DEFAULTS: dict[RoutineSegment, float] = {
    RoutineSegment.DAWN: 0.30,
    RoutineSegment.MORNING: 0.45,
    RoutineSegment.AFTERNOON: 0.50,
    RoutineSegment.EVENING: 0.55,
    RoutineSegment.NIGHT: 0.38,
    RoutineSegment.LATE_NIGHT: 0.24,
}

_DAYPART_TO_SEGMENT = {
    DayPart.DAWN: RoutineSegment.DAWN,
    DayPart.MORNING: RoutineSegment.MORNING,
    DayPart.AFTERNOON: RoutineSegment.AFTERNOON,
    DayPart.EVENING: RoutineSegment.EVENING,
    DayPart.NIGHT: RoutineSegment.NIGHT,
    DayPart.LATE_NIGHT: RoutineSegment.LATE_NIGHT,
}

_MBTI_ACTIVITY_NUDGE: dict[str, dict[RoutineSegment, float]] = {
    "INFP": {RoutineSegment.NIGHT: 0.06, RoutineSegment.LATE_NIGHT: 0.05},
    "ENFP": {RoutineSegment.EVENING: 0.07, RoutineSegment.NIGHT: 0.05},
    "INFJ": {RoutineSegment.DAWN: 0.05, RoutineSegment.MORNING: 0.04},
    "ENFJ": {RoutineSegment.EVENING: 0.06, RoutineSegment.MORNING: 0.03},
    "INTJ": {RoutineSegment.MORNING: 0.06, RoutineSegment.LATE_NIGHT: 0.04},
    "INTP": {RoutineSegment.NIGHT: 0.05, RoutineSegment.AFTERNOON: 0.04},
}


class RoutineTendencies(BaseModel):
    model_config = ConfigDict(frozen=True)

    activity_tendency: float = Field(ge=0.0, le=1.0)
    social_tendency: float = Field(ge=0.0, le=1.0, default=0.5)
    sharing_tendency: float = Field(ge=0.0, le=1.0, default=0.5)
    emotional_expression_tendency: float = Field(ge=0.0, le=1.0, default=0.5)
    preferred_behavior: str = ""


class RoutineProfile(BaseModel):
    model_config = ConfigDict(frozen=True)

    timezone: str
    segments: dict[RoutineSegment, RoutineTendencies]


class RoutineOverrideRequest(BaseModel):
    model_config = ConfigDict(frozen=True)

    segment: RoutineSegment
    activity_tendency: float
    override_strength: float
    user_quiet_until: datetime | None
    proactive_allowed: bool
    now: datetime


class RoutineOverrideResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    allowed: bool
    reason: str = ""


def segment_for_daypart(daypart: DayPart) -> RoutineSegment:
    return _DAYPART_TO_SEGMENT[daypart]


def _trait_blob(
    core_traits: dict[str, object] | None,
    communication_preferences: dict[str, object] | None,
    behavior_traits: dict[str, object] | None,
) -> str:
    parts: list[str] = []
    for payload in (core_traits, communication_preferences, behavior_traits):
        if not payload:
            continue
        for key in ("summary", "identity_summary", "title"):
            value = payload.get(key)
            if isinstance(value, str):
                parts.append(value)
        for nested in (payload.get("communication"), payload.get("emotional_expression"), payload.get("natural_behavior")):
            if isinstance(nested, list):
                parts.extend(str(item) for item in nested)
    return " ".join(parts).lower()


def _trait_nudges(blob: str) -> dict[RoutineSegment, float]:
    nudges = {segment: 0.0 for segment in RoutineSegment}
    if any(token in blob for token in ("夜猫", "熬夜", "深夜", "night")):
        nudges[RoutineSegment.LATE_NIGHT] += 0.08
        nudges[RoutineSegment.NIGHT] += 0.05
        nudges[RoutineSegment.MORNING] -= 0.04
    if any(token in blob for token in ("早起", "清晨", "晨型", "morning")):
        nudges[RoutineSegment.DAWN] += 0.07
        nudges[RoutineSegment.MORNING] += 0.05
        nudges[RoutineSegment.LATE_NIGHT] -= 0.05
    if any(token in blob for token in ("内敛", "安静", "独处", "慢热")):
        for segment in (RoutineSegment.DAWN, RoutineSegment.MORNING):
            nudges[segment] -= 0.03
        nudges[RoutineSegment.EVENING] += 0.02
    if any(token in blob for token in ("外向", "健谈", "分享", "热情")):
        nudges[RoutineSegment.EVENING] += 0.05
        nudges[RoutineSegment.AFTERNOON] += 0.04
    return nudges


def initialize_baseline_profile(
    *,
    mbti_type: str,
    routine_timezone: str,
    core_traits: dict[str, object] | None = None,
    communication_preferences: dict[str, object] | None = None,
    behavior_traits: dict[str, object] | None = None,
) -> RoutineProfile:
    blob = _trait_blob(core_traits, communication_preferences, behavior_traits)
    trait_nudge = _trait_nudges(blob)
    mbti_nudge = _MBTI_ACTIVITY_NUDGE.get(mbti_type.upper(), {})
    segments: dict[RoutineSegment, RoutineTendencies] = {}
    for segment in RoutineSegment:
        activity = _SEGMENT_DEFAULTS[segment]
        activity += trait_nudge.get(segment, 0.0)
        activity += mbti_nudge.get(segment, 0.0)
        activity = min(1.0, max(0.12, round(activity, 3)))
        social = min(1.0, max(0.2, activity + 0.05))
        if any(token in blob for token in ("内敛", "安静", "慢热")):
            social = max(0.2, social - 0.08)
        segments[segment] = RoutineTendencies(
            activity_tendency=activity,
            social_tendency=round(social, 3),
            sharing_tendency=round(min(1.0, social + 0.03), 3),
            emotional_expression_tendency=round(min(1.0, social), 3),
            preferred_behavior="share" if activity >= 0.45 else "react",
        )
    return RoutineProfile(timezone=routine_timezone, segments=segments)


def map_timezone_shift(profile: RoutineProfile, *, from_tz: str, to_tz: str) -> RoutineProfile:
    """仅用于展示层映射，不改变段内倾向数值。"""
    _ = from_tz
    return profile.model_copy(update={"timezone": to_tz})


def blend_effective_tendency(
    *,
    baseline: RoutineTendencies,
    observed: RoutineTendencies,
    sample_count: int,
    confidence_k: int,
    alpha: Decimal,
) -> RoutineTendencies:
    confidence = Decimal(sample_count) / (Decimal(sample_count) + Decimal(confidence_k))
    alpha_f = float(alpha)
    observed_activity = alpha_f * observed.activity_tendency + (1 - alpha_f) * baseline.activity_tendency
    effective_activity = float(confidence) * observed_activity + (1 - float(confidence)) * baseline.activity_tendency
    return RoutineTendencies(
        activity_tendency=min(1.0, max(0.0, effective_activity)),
        social_tendency=baseline.social_tendency,
        sharing_tendency=baseline.sharing_tendency,
        emotional_expression_tendency=baseline.emotional_expression_tendency,
        preferred_behavior=baseline.preferred_behavior,
    )


def apply_routine_override(request: RoutineOverrideRequest) -> RoutineOverrideResult:
    if not request.proactive_allowed:
        return RoutineOverrideResult(allowed=False, reason="proactive_not_allowed")
    if request.user_quiet_until is not None and request.user_quiet_until > request.now:
        return RoutineOverrideResult(allowed=False, reason="quiet_until")
    if request.override_strength < 0.8:
        return RoutineOverrideResult(allowed=False, reason="override_too_weak")
    if request.activity_tendency >= 0.35:
        return RoutineOverrideResult(allowed=False, reason="segment_already_active")
    return RoutineOverrideResult(allowed=True, reason="strong_expression")


def observation_weight_for(*, event_type: str, source: str) -> Decimal:
    if event_type == "companion_unanswered":
        return Decimal("0")
    if source == "inference" and event_type.endswith("unanswered"):
        return Decimal("0")
    return Decimal("1")


def decay_confidence_after_idle(*, current: Decimal, idle_days: int) -> Decimal:
    factor = Decimal("0.98") ** Decimal(max(idle_days, 0))
    return (current * factor).quantize(Decimal("0.001"))


_MAX_DELTA = 0.08
_SHORT_SAMPLE_CAP = 0.03


def adapt_segment_from_observations(
    *,
    profile: RoutineProfile,
    baseline: RoutineProfile,
    segment: RoutineSegment,
    observed_value: float,
    sample_count: int,
    signal_weight: Decimal,
    alpha: Decimal,
    confidence_k: int,
) -> RoutineProfile:
    if sample_count <= 0:
        return profile
    confidence = sample_count / (sample_count + confidence_k)
    if confidence < 0.15:
        return profile
    current = profile.segments[segment].activity_tendency
    base = baseline.segments[segment].activity_tendency
    ema = float(alpha) * observed_value + (1 - float(alpha)) * current
    target = confidence * ema + (1 - confidence) * base
    delta = target - current
    delta *= float(signal_weight)
    if sample_count < 5:
        delta = max(-_SHORT_SAMPLE_CAP, min(_SHORT_SAMPLE_CAP, delta))
    delta = max(-_MAX_DELTA, min(_MAX_DELTA, delta))
    new_value = min(1.0, max(0.0, current + delta))
    if abs(new_value - current) < 0.0005:
        return profile
    segments = dict(profile.segments)
    segments[segment] = profile.segments[segment].model_copy(update={"activity_tendency": round(new_value, 3)})
    return profile.model_copy(update={"segments": segments})


def profile_to_json(profile: RoutineProfile) -> dict[str, object]:
    return {
        "timezone": profile.timezone,
        "segments": {
            key.value: value.model_dump(mode="json") for key, value in profile.segments.items()
        },
    }


def profile_from_json(data: dict[str, object]) -> RoutineProfile:
    timezone = str(data.get("timezone") or "UTC")
    raw_segments = data.get("segments")
    if not isinstance(raw_segments, dict):
        raise ValueError("作息配置缺少 segments")
    segments: dict[RoutineSegment, RoutineTendencies] = {}
    for key, value in raw_segments.items():
        segment = RoutineSegment(str(key))
        if not isinstance(value, dict):
            raise ValueError("作息段配置无效")
        segments[segment] = RoutineTendencies.model_validate(value)
    return RoutineProfile(timezone=timezone, segments=segments)