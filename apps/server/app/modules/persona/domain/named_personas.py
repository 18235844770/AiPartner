"""具名人格。MBTI 仍是核心底色，具体档案、说话习惯和声音分开存放。"""

from __future__ import annotations

import json
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from app.modules.persona.domain.archive import PersonaArchive
from app.modules.persona.domain.enums import MbtiType
from app.modules.persona.domain.speech_habit import SpeechHabit
from app.modules.persona.domain.templates import PersonaTemplate
from app.modules.persona.domain.voice_expression import VoiceExpressionProfile

_DATA = Path(__file__).resolve().parents[1] / "data" / "named_personas.json"


class NamedPersona(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str = Field(min_length=1, max_length=32)
    display_name: str = Field(min_length=1)
    mbti_type: MbtiType
    title: str = Field(min_length=1)
    summary: str = Field(min_length=1)
    expression: str = Field(min_length=1)
    speech: SpeechHabit
    voice_expression: VoiceExpressionProfile
    archive: PersonaArchive

    def as_template(self) -> PersonaTemplate:
        return PersonaTemplate(
            mbti_type=self.mbti_type,
            title=self.title,
            summary=self.summary,
            expression=self.expression,
            archive=self.archive,
        )


@lru_cache
def load_named_personas() -> dict[str, NamedPersona]:
    raw = json.loads(_DATA.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not raw:
        raise ValueError("具名人格必须是非空对象")
    blocked = {item.value for item in MbtiType}
    personas: dict[str, NamedPersona] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not key.isidentifier() or key in blocked:
            raise ValueError(f"具名人格键无效: {key}")
        if not isinstance(value, dict):
            raise ValueError(f"{key} 必须是对象")
        personas[key] = NamedPersona.model_validate({**value, "key": key})
    return personas


def speech_for_turn(mbti_type: str, core_traits: Mapping[str, object] | None = None) -> SpeechHabit | None:
    """具名人格优先使用自己的说话习惯，否则回落到 MBTI。"""
    key = ""
    if core_traits is not None:
        raw = core_traits.get("persona_key")
        if isinstance(raw, str):
            key = raw.strip()
    if key:
        named = load_named_personas().get(key)
        if named is not None:
            return named.speech
    from app.modules.persona.domain.speech_habit import speech_habit_for

    return speech_habit_for(mbti_type)
