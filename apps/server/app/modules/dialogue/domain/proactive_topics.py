"""主动交流话题候选与选择用的领域模型（与七种主行为、表达意图分离）。"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.modules.dialogue.domain.enums import DialogueAction, TopicTransition
from app.modules.dialogue.domain.proactive import ProactiveMessage


class ProactiveTopicSource(StrEnum):
    PREVIOUS_CONTEXT = "previous_context"
    MEMORY_RECALL = "memory_recall"
    ATTENTION_TOPICS = "attention_topics"
    PERSONA_INTEREST = "persona_interest"
    SPONTANEOUS = "spontaneous"
    SOCIAL_PING = "social_ping"


class ExpressionIntent(StrEnum):
    TOPIC_CONTINUATION = "topic_continuation"
    NEW_TOPIC = "new_topic"
    CASUAL_GREETING = "casual_greeting"
    CASUAL_CHECKIN = "casual_checkin"
    EMOTIONAL_EXPRESSION = "emotional_expression"
    SPONTANEOUS_SHARING = "spontaneous_sharing"
    PLAYFUL_INTERACTION = "playful_interaction"
    AFFECTIONATE_CONTACT = "affectionate_contact"


class ProactiveContextMode(StrEnum):
    CONTINUATION = "continuation"
    INDEPENDENT = "independent"


class ProactiveTopicCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate_id: str = Field(default="unassigned", min_length=1, max_length=32)
    source: ProactiveTopicSource
    topic: str | None = None
    topic_id: str | None = None
    relevance: float = Field(ge=0, le=1)
    freshness: float = Field(ge=0, le=1)
    personality_fit: float = Field(ge=0, le=1)
    emotional_fit: float = Field(ge=0, le=1)
    conversational_value: float = Field(ge=0, le=1)
    repetition_penalty: float = Field(ge=0, le=1)
    created_at: datetime
    expression_intent: ExpressionIntent
    suggested_primary_action: DialogueAction | None = None
    suggested_secondary_actions: list[DialogueAction] = Field(default_factory=list)
    topic_transition: TopicTransition | None = None
    selection_notes: str | None = None


class ProactiveOutreachLog(BaseModel):
    model_config = ConfigDict(extra="forbid")

    created_at: datetime | None = None
    selected_source: str | None = None
    expression_intent: str | None = None
    topic_label: str | None = None
    primary_action: str | None = None


class ProactiveTopicSelectionInput(BaseModel):
    """与 TurnContext 对齐的输入；测试与回合服务均可构造。"""

    model_config = ConfigDict(extra="forbid")

    now: datetime
    mbti_type: str
    emotion_primary: str = "calm"
    relationship_closeness_desire: float = Field(default=0.0, ge=0, le=1)
    recent_messages: list[dict[str, Any]] = Field(default_factory=list)
    working_memory: dict[str, Any] | None = None
    attention_topics: list[dict[str, Any]] = Field(default_factory=list)
    memories: list[dict[str, Any]] = Field(default_factory=list)
    persona_interests: list[str] = Field(default_factory=list)
    core_traits: dict[str, Any] | None = None
    archive: dict[str, Any] | None = None
    communication_preferences: dict[str, Any] | None = None
    recent_proactive_outreach: list[dict[str, Any]] = Field(default_factory=list)
    proactive_message_history: list[ProactiveMessage] = Field(default_factory=list)
    interaction_energy: str = "normal"
    temporal_spontaneous_boost: float = Field(default=0.0, ge=0, le=0.25)

    @field_validator("persona_interests", mode="before")
    @classmethod
    def strip_interests(cls, value: object) -> list[str]:
        if not value:
            return []
        return [str(item).strip() for item in value if str(item).strip()]

    @classmethod
    def from_dialogue_fields(
        cls,
        *,
        now: datetime,
        mbti_type: str,
        emotion_primary: str,
        relationship_closeness_desire: float,
        recent_messages: list[dict[str, Any]],
        working_memory: dict[str, Any] | None,
        attention_topics: list[dict[str, Any]] | None,
        memories: list[dict[str, Any]] | None,
        core_traits: dict[str, Any] | None = None,
        archive: dict[str, Any] | None = None,
        communication_preferences: dict[str, Any] | None = None,
        recent_proactive_outreach: list[dict[str, Any]] | None = None,
        proactive_message_history: list[ProactiveMessage] | None = None,
        interaction_energy: str = "normal",
        temporal_spontaneous_boost: float = 0.0,
    ) -> ProactiveTopicSelectionInput:
        """从回合上下文已有字段构造，避免在业务里重复拆字段。"""
        return cls(
            now=now,
            mbti_type=mbti_type,
            emotion_primary=emotion_primary,
            relationship_closeness_desire=relationship_closeness_desire,
            recent_messages=recent_messages,
            working_memory=working_memory,
            attention_topics=list(attention_topics or []),
            memories=list(memories or []),
            core_traits=core_traits,
            archive=archive,
            communication_preferences=communication_preferences,
            recent_proactive_outreach=list(recent_proactive_outreach or []),
            proactive_message_history=list(proactive_message_history or []),
            interaction_energy=interaction_energy,
            temporal_spontaneous_boost=temporal_spontaneous_boost,
        )


class ProactiveTopicSelectionResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate_sources: list[str]
    selected_source: ProactiveTopicSource
    selected_topic_id: str | None = None
    topic: str | None = None
    expression_intent: ExpressionIntent
    topic_transition: TopicTransition | None = None
    selection_reason: str
    previous_topic_rejected: bool = False
    episode_closed: bool = False
    candidate_blocked: bool = False
    recommended_primary_action: DialogueAction | None = None
    recommended_secondary_actions: list[DialogueAction] = Field(default_factory=list)