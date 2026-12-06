"""可切换的云端音色目录。内容来自数据文件，不写进合成分支。"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple, TypedDict

from pydantic import BaseModel, ConfigDict, Field

from app.modules.audio.domain.expression import AudioExpression, UtteranceTone

_DATA_PATH = Path(__file__).resolve().parents[1] / "data" / "preset_voices.json"

_CLAUSES = re.compile(r"[^，。！？；,.!?;…]+[，。！？；,.!?;…]*|[，。！？；,.!?;…]+")


class _ToneCue(NamedTuple):
    pattern: re.Pattern[str]
    emotion: str
    direction: str
    pitch: float
    fish_direction: str | None = None


_TONE_CUES = (
    _ToneCue(re.compile(r"^(?:哈哈|(?:我(?:刚刚|刚才)?是?)?逗你|开个玩笑|俏皮一下|你这还挺会的|那我可得给你(?:鼓掌|点个赞))"),
             "joy", "带一点笑意，轻松俏皮", 1.04, "playful, with a smile"),
    _ToneCue(re.compile(r"^(?:嘿嘿|我就皮一下|让我皮一下|略略略|调皮一下|被我(?:抓到|发现)了|你猜我信不信|你这点小心思)"),
             "joy", "调皮地逗一下对方，语尾微扬", 1.06, "mischievous, gently teasing"),
    _ToneCue(re.compile(r"^(?:噔噔噔|当当当|搞怪一下|假装严肃|一本正经地胡说|本台(?:郑重|正式)宣布|这剧情怎么还)"),
             "joy", "用一本正经的搞怪语气，带一点夸张的重音", 1.08, "silly, mock-serious with playful emphasis"),
    _ToneCue(re.compile(r"^(?:别担心|别急|不用着急|没关系|慢慢来|我陪你|你(?:先)?别勉强自己|听起来你(?:很难受|很难过|很累|很不容易))"),
             "comfort", "语气柔和，像在认真安抚对方", 0.97),
    _ToneCue(re.compile(r"^(?:说真的|说正经的|认真说|不开玩笑)"),
             "calm", "收起玩笑，认真而平稳地说", 0.99),
    _ToneCue(re.compile(r"^(?:太好了|真替你高兴|恭喜你)"),
             "excitement", "语气明亮，带着真诚的喜悦", 1.06),
    _ToneCue(re.compile(r"^(?:听到这儿我也难过|说到这儿有点难过|我也觉得难过)"),
             "sadness", "声音放轻，语气有些低落", 0.95),
)


class SpeechSegment(TypedDict):
    text: str
    instruction: str
    pitch: float

_FISH_TONE = {
    "curious": "interested, gently inquisitive",
    "playful": "playful, with a smile",
    "joy": "cheerful, with a smile",
    "affection": "affectionate, soft and warm",
    "longing": "wistful, speaking softly",
    "comfort": "soothing, gentle reassurance",
    "excitement": "excited, bright and lively",
    "sadness": "sad, soft and subdued",
    "anxiety": "uneasy, with light hesitation",
    "jealousy": "jealous, softly teasing",
    "anger": "angry, firm and controlled",
    "hurt": "hurt, quiet and restrained",
}


_VOLC_TONE = {
    UtteranceTone.NEUTRAL: "自然平稳，像日常交谈",
    UtteranceTone.WARM: "温和亲切，语气自然",
    UtteranceTone.CURIOUS: "带着好奇，语尾轻微上扬",
    UtteranceTone.PLAYFUL: "轻松俏皮，带一点笑意",
    UtteranceTone.JOYFUL: "明快愉悦，保持自然音量",
    UtteranceTone.REASSURING: "柔和舒缓，发音清楚",
    UtteranceTone.WISTFUL: "语气轻柔，带一点想念",
    UtteranceTone.FIRM: "坚定清楚，语气平稳",
    UtteranceTone.SUBDUED: "语气低缓，保留自然停顿",
}


class PresetInstruct(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scene: str = Field(min_length=1)
    template: str = Field(min_length=1)
    emotion_map: dict[str, str] = Field(default_factory=dict)


class PresetVoice(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=64)
    provider: str = Field(min_length=1, max_length=32)
    provider_label: str = Field(min_length=1, max_length=32)
    model: str = Field(min_length=1, max_length=128)
    voice_id: str = Field(min_length=1, max_length=128)
    language: str = Field(min_length=1, max_length=16)
    instruct: PresetInstruct | None = None
    fixed_speed: float | None = Field(default=None, gt=0.5, le=2.0)

    def resolve_speed(self, requested_speed: float) -> float:
        if self.fixed_speed is not None:
            return self.fixed_speed
        return 1.0 if self.provider == "fish" else requested_speed

    @property
    def cache_key(self) -> str:
        return f"{self.provider}:{self.voice_id}"


LOCAL_PRESET_ID = "local"


class PresetCatalog(BaseModel):
    model_config = ConfigDict(extra="forbid")

    default_id: str = Field(min_length=1, max_length=64)
    voices: list[PresetVoice] = Field(min_length=1)


@lru_cache
def load_preset_catalog() -> PresetCatalog:
    payload = json.loads(_DATA_PATH.read_text(encoding="utf-8"))
    catalog = PresetCatalog.model_validate(payload)
    ids = [item.id for item in catalog.voices]
    if len(ids) != len(set(ids)):
        raise ValueError("预设音色 id 重复")
    if catalog.default_id not in ids:
        raise ValueError("默认音色不在目录中")
    return catalog


def default_preset() -> PresetVoice:
    preset = get_preset(load_preset_catalog().default_id)
    if preset is None:
        raise ValueError("默认音色不在目录中")
    return preset


def resolve_stored_preset(stored_id: str | None) -> PresetVoice | None:
    """没有记录、记录已下线，或仍标着已移除的本地合成时，用目录默认音色。"""
    if stored_id == LOCAL_PRESET_ID:
        stored_id = None
    if stored_id:
        found = get_preset(stored_id)
        if found is not None:
            return found
    return default_preset()


def get_preset(preset_id: str) -> PresetVoice | None:
    for item in load_preset_catalog().voices:
        if item.id == preset_id:
            return item
    return None


def render_preset_instruction(preset: PresetVoice, expression: AudioExpression) -> str:
    """Render delivery cues in the format used by the selected provider."""
    if preset.provider == "fish":
        tone = _FISH_TONE.get(expression.primary_emotion)
        if not tone or expression.intensity_source_level < 12:
            tone = "warm, conversational"
        elif expression.intensity < 0.25:
            tone = f"slightly {tone}"
        elif expression.intensity >= 0.6:
            tone = f"{tone}, expressive"
        if expression.pause_style == "short":
            tone += ", brief pauses"
        elif expression.pause_style == "long":
            tone += ", unhurried pauses"
        return tone
    if preset.provider == "volcengine" and expression.utterance_tone is not None:
        return _VOLC_TONE[expression.utterance_tone]
    instruct = preset.instruct
    if instruct is None:
        return expression.tts_instruction
    emotion = expression.primary_emotion
    fallback = {"playful": "joy", "curious": "calm"}.get(emotion, emotion)
    api_emotion = instruct.emotion_map.get(emotion, instruct.emotion_map.get(fallback, "neutral"))
    if expression.intensity == 0:
        api_emotion = "neutral"
    return instruct.template.format(scene=instruct.scene, api_emotion=api_emotion)


def plan_speech_segments(text: str, preset: PresetVoice, expression: AudioExpression) -> list[SpeechSegment]:
    """Split only where a clear cue changes the delivery, preserving the original words."""
    if expression.utterance_tone is not None:
        return []
    instruction = render_preset_instruction(preset, expression)
    pitch = expression.pitch
    base_delivery = (instruction, pitch)
    segments: list[SpeechSegment] = []
    for clause in _CLAUSES.findall(text):
        candidate = re.sub(r"^(?:不过|但是|可是|只是)\s*", "", clause.lstrip(), count=1)
        if len(segments) < 3:
            for tone in _TONE_CUES:
                if tone.pattern.match(candidate):
                    cue = expression.model_copy(update={
                        "primary_emotion": tone.emotion,
                        "intensity": 0.45 if tone.emotion != "calm" else 0.0,
                        "intensity_source_level": 50.0 if tone.emotion != "calm" else 0.0,
                        "tts_instruction": tone.direction,
                    })
                    instruction = tone.fish_direction if preset.provider == "fish" and tone.fish_direction else render_preset_instruction(preset, cue)
                    pitch = tone.pitch
                    break
        if segments and (segments[-1]["instruction"], segments[-1]["pitch"]) == (instruction, pitch):
            segments[-1]["text"] += clause
        else:
            segments.append({"text": clause, "instruction": instruction, "pitch": pitch})
    return segments if segments and (len(segments) > 1 or (instruction, pitch) != base_delivery) else []


def cache_matches(model_name: str | None, preset_key: str | None, *, expected_model: str | None = None) -> bool:
    stored = model_name or ""
    if preset_key:
        if expected_model is not None:
            return stored == f"{preset_key}:{expected_model}"
        return stored.startswith(f"{preset_key}:")
    return not stored.startswith(("fish:", "volcengine:", "dashscope:"))
