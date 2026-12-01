"""稳定前缀只改字段顺序，系统规则和字段集合保持原样。"""

import json

from app.modules.dialogue.domain.context_builder import (
    decision_messages,
    decision_system_prompt,
    realization_messages,
    realization_system_prompt,
)
from app.modules.dialogue.domain.enums import DialogueAction
from app.modules.dialogue.domain.suggestion import ModelDecisionSuggestion
from app.modules.persona.domain.enums import MbtiType
from app.modules.persona.domain.templates import load_persona_templates

_DECISION_KEYS = [
    "identity",
    "self_model",
    "relationship_profile",
    "core_persona",
    "relationship_assertion",
    "current_local_time",
    "versions",
    "state",
    "working_memory",
    "attention_topics",
    "interests",
    "viewpoints",
    "attention",
    "initial_memories",
    "acquired_memories",
    "memory_evidence",
    "adopted_evidence",
    "current_names",
    "turn_kind",
    "immediate_facts",
    "recent_messages",
]
_STABLE_DECISION = _DECISION_KEYS[:5]


def _suggestion() -> ModelDecisionSuggestion:
    return ModelDecisionSuggestion.model_validate(
        {
            "should_send": True,
            "primary_action": DialogueAction.RESPOND.value,
            "secondary_actions": [],
            "motivation": {"primary": "回应当前内容", "summary": "先接住"},
            "user_need": {"summary": "用户在问看法"},
            "self_motivation": {
                "kind": "share_interest",
                "interest": "故事",
                "viewpoint": "想说说自己的看法",
                "desire_to_express": "把这个判断说出来",
            },
            "topic": {"transition": "continue"},
            "confidence": 0.6,
            "reasoning_summary": "先说明自己的判断",
        }
    )


def test_decision_prompt_keeps_rules_and_puts_stable_persona_first() -> None:
    archive = load_persona_templates()[MbtiType.ENFP].archive.dump()
    messages = decision_messages(
        mbti_type="ENFP",
        core_traits={"title": "探索型", "summary": "外向、好奇、热情。"},
        communication_preferences={"summary": "主动分享"},
        emotion_primary="calm",
        emotion_cause="状态初始化",
        relationship_summary="状态初始化",
        interaction_mode="available",
        proactive_allowed=True,
        recent_messages=[{"sender_type": "user", "content": "你平时会喜欢故事吗？"}],
        repair=False,
        immediate_facts=[{"content": "你平时会喜欢故事吗？", "source": "current_message"}],
        archive=archive,
        versions={"persona_version_id": "persona-1"},
        current_local_time="2026-12-01T20:00:00+08:00",
        memories=[
            {"origin": "user_explicit", "content": "用户私人记忆不进稳定前缀", "is_inference": False},
            {"origin": "system_generated", "content": "初始时就关注故事", "is_inference": False},
        ],
        working_memory={"summary": "还在谈故事", "current_topic": "故事"},
        attention_topics=[{"title": "故事"}],
    )
    assert messages[0].content == decision_system_prompt()
    body = json.loads(messages[1].content)
    assert list(body) == _DECISION_KEYS
    assert list(body)[:5] == _STABLE_DECISION
    raw = messages[1].content
    assert raw.index("用户私人记忆不进稳定前缀") > raw.index("current_local_time")
    assert raw.index("2026-12-01T20:00:00+08:00") > raw.index("relationship_assertion")


def test_realization_prompt_keeps_rules_and_puts_fixed_content_first() -> None:
    archive = load_persona_templates()[MbtiType.INTJ].archive.dump()
    messages = realization_messages(
        _suggestion(),
        [{"sender_type": "user", "content": "这个长期方向你怎么看"}],
        memories=[{"origin": "user_explicit", "content": "用户在问方向", "is_inference": False}],
        immediate_facts=[{"content": "这个长期方向你怎么看", "source": "current_message"}],
        mbti_type="INTJ",
        core_traits={"title": "战略型", "summary": "独立、目标导向、结构化。"},
        communication_preferences={"summary": "表达直接"},
        emotion_primary="calm",
        emotion_cause="状态初始化",
        relationship_summary="状态初始化",
        interaction_mode="available",
        proactive_allowed=False,
        working_memory={"summary": "还在谈长期方向", "current_topic": "长期方向"},
        archive=archive,
        versions={"persona_version_id": "persona-2"},
        current_local_time="2026-12-01T20:00:00+08:00",
    )
    assert messages[0].content == realization_system_prompt()
    body = json.loads(messages[1].content)
    keys = list(body)
    assert keys.index("identity") < keys.index("current_local_time")
    assert keys.index("speech") < keys.index("relationship_assertion")
    assert keys.index("current_local_time") < keys.index("versions")
    assert keys.index("speech") < keys.index("current_local_time")
    assert keys.index("core_persona") < keys.index("state")
    assert keys.index("relationship_assertion") < keys.index("acquired_memories")
    assert keys.index("immediate_facts") < keys.index("recent_messages")
    assert body["working_memory"]["current_topic"] == "长期方向"
    assert "用户在问方向" in messages[1].content
    assert messages[1].content.index("用户在问方向") > messages[1].content.index("current_local_time")
