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
    tone: UtteranceTone
    emotion: str
    direction: str
    pitch: float
    fish_direction: str | None = None


_TONE_CUES = (
    _ToneCue(re.compile(r"^(?:哈哈|(?:我(?:刚刚|刚才)?是?)?逗你|开个玩笑|俏皮一下|你这还挺会的|那我可得给你(?:鼓掌|点个赞))"),
             UtteranceTone.PLAYFUL, "joy", "带一点笑意，轻松俏皮", 1.04, "playful, with a smile"),
    _ToneCue(re.compile(r"^(?:嘿嘿|我就皮一下|让我皮一下|略略略|调皮一下|被我(?:抓到|发现)了|你猜我信不信|你这点小心思)"),
             UtteranceTone.MISCHIEVOUS, "playful", "调皮地逗一下对方，语尾微扬", 1.06, "mischievous, gently teasing"),
    _ToneCue(re.compile(r"^(?:噔噔噔|当当当|搞怪一下|假装严肃|一本正经地胡说|本台(?:郑重|正式)宣布|这剧情怎么还)"),
             UtteranceTone.SILLY, "playful", "用一本正经的搞怪语气，带一点夸张的重音", 1.08, "silly, mock-serious with playful emphasis"),
    _ToneCue(re.compile(r"^(?:别担心|别急|不用着急|没关系|没事的|慢慢来|我(?:会)?陪你|你(?:先)?别勉强自己|不是我不理你|不用为难自己|先歇一会|听起来你(?:很难受|很难过|很累|很不容易))"),
             UtteranceTone.REASSURING, "comfort", "语气柔和，像在认真安抚对方", 0.97),
    _ToneCue(re.compile(r"^(?:你还好吗|你(?:今天|现在)?是不是(?:有点)?(?:累|难受|不舒服)|我有点担心你|要不要先休息)"),
             UtteranceTone.CONCERNED, "comfort", "关切而轻柔，留出回应空间", 0.98),
    _ToneCue(re.compile(r"^(?:说真的|说正经的|认真说|不开玩笑|不过说实话|我得认真说)"),
             UtteranceTone.SERIOUS, "calm", "收起玩笑，认真而平稳地说", 0.99, "serious, calm and sincere"),
    _ToneCue(re.compile(r"^(?:太好了|真替你高兴|恭喜你|好耶|终于(?:成功|搞定|完成|等到)了?)"),
             UtteranceTone.EXCITED, "excitement", "语气明亮，带着真诚的喜悦", 1.06),
    _ToneCue(re.compile(r"^(?:听到这儿我也难过|说到这儿有点难过|我也觉得难过|其实我有点(?:难过|失落|委屈)|这让我有点难过)"),
             UtteranceTone.SUBDUED, "sadness", "声音放轻，语气有些低落", 0.95),
    _ToneCue(re.compile(r"^(?:真的假的|真的(?:啊|吗)[？?]?|哇[，！!]?|诶[，？?]|没想到|居然|怎么会这样)"),
             UtteranceTone.SURPRISED, "curious", "有些惊讶，重音轻快，语尾稍稍上扬", 1.07),
    _ToneCue(re.compile(r"^(?:你好(?:啊|呀)?(?=[，。！!、\s]|$)|早(?:上)?好|晚上好|我在(?:呢|啊)(?=[，。！!、\s]|$)|我还挺喜欢你|见到你真好|跟你聊(?:天)?(?:很|真|还挺)?开心)"),
             UtteranceTone.WARM, "affection", "温暖亲切，像和熟悉的人说话", 0.99),
    _ToneCue(re.compile(r"^(?:谢谢(?:你)?|真得谢谢你|多亏有你|你还记得啊|这样我真的很感动)"),
             UtteranceTone.GRATEFUL, "affection", "真诚感激，语气温柔", 0.99),
    _ToneCue(re.compile(r"^(?:对不起|抱歉|刚才是我不好|刚才我说得(?:不太好|太重了)|这次是我的问题)"),
             UtteranceTone.APOLOGETIC, "hurt", "诚恳、略带歉意，放轻声音", 0.97),
    _ToneCue(re.compile(r"^(?:嗯…|那个[，…]|我有点(?:拿不准|不好意思|犹豫)|我(?:还)?不太确定|让我想想)"),
             UtteranceTone.HESITANT, "anxiety", "稍有犹豫，自然地停顿后继续", 1.0),
    _ToneCue(re.compile(r"^(?:有点想你|我(?:还)?挺想你的|突然有点想你|想起你了|有时候还蛮想你的)"),
             UtteranceTone.WISTFUL, "longing", "轻柔，带一点想念", 0.97),
    _ToneCue(re.compile(r"^(?:这(?:件)?事我(?:确实|真)?不(?:能接受|同意)|我(?:确实|真的)不喜欢这样|这个我不太能接受)"),
             UtteranceTone.FIRM, "anger", "立场明确，语气坚定但克制", 0.99),
    _ToneCue(re.compile(r"^(?:刚才.+?抽风了?|(?:它|系统)又?抽风了?)"),
             UtteranceTone.PLAYFUL, "playful", "轻松地吐槽，带一点笑意", 1.04),
    _ToneCue(re.compile(r"^(?:真开心|太开心了|好开心|今天心情(?:真|挺|很)好|可以啊[！!])"),
             UtteranceTone.JOYFUL, "joy", "明快愉悦，带着笑意", 1.04),
    _ToneCue(re.compile(r"(?:[？?][”’」』）)]*\s*$|(?:吗|么)\s*[。！？!?]?$)"),
             UtteranceTone.CURIOUS, "curious", "自然好奇，语尾微微上扬", 1.03),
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
    UtteranceTone.EXCITED: "明亮而兴奋，重音自然",
    UtteranceTone.SURPRISED: "带着惊讶，轻快地上扬",
    UtteranceTone.MISCHIEVOUS: "调皮地逗一下对方，带着笑意",
    UtteranceTone.SILLY: "一本正经地搞怪，带一点夸张的重音",
    UtteranceTone.HESITANT: "略带犹豫，自然停顿",
    UtteranceTone.APOLOGETIC: "诚恳而略带歉意，语气轻柔",
    UtteranceTone.GRATEFUL: "真诚感激，声音温柔",
    UtteranceTone.SERIOUS: "认真而平稳，重点清楚",
    UtteranceTone.CONCERNED: "关切而轻柔，留出回应空间",
}

_FISH_UTTERANCE_TONE = {
    UtteranceTone.SURPRISED: "surprised, with rising emphasis",
    UtteranceTone.MISCHIEVOUS: "mischievous, gently teasing",
    UtteranceTone.SILLY: "silly, mock-serious with playful emphasis",
    UtteranceTone.APOLOGETIC: "apologetic, soft and sincere",
    UtteranceTone.GRATEFUL: "grateful, warm and sincere",
    UtteranceTone.SERIOUS: "serious, calm and sincere",
    UtteranceTone.CONCERNED: "concerned, gently attentive",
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
        tone = _FISH_UTTERANCE_TONE.get(expression.utterance_tone, tone)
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


def _tone_cue(clause: str) -> _ToneCue | None:
    candidate = re.sub(r"^(?:不过|但是|可是|只是)\s*", "", clause.lstrip(), count=1)
    return next((cue for cue in _TONE_CUES if cue.pattern.search(candidate)), None)


def infer_leading_tone(text: str) -> UtteranceTone | None:
    """Use clear cues in the opening clause as the starting tone, never a later turn."""
    first = _CLAUSES.search(text)
    cue = _tone_cue(first.group()) if first else None
    return cue.tone if cue else None


def plan_speech_segments(text: str, preset: PresetVoice, expression: AudioExpression) -> list[SpeechSegment]:
    """Use the message tone as the starting point and follow changes in its actual clauses."""
    instruction = render_preset_instruction(preset, expression)
    pitch = expression.pitch
    base_delivery = (instruction, pitch)
    segments: list[SpeechSegment] = []
    for clause in _CLAUSES.findall(text):
        if len(segments) < 3:
            tone = _tone_cue(clause)
            if tone is not None:
                cue = expression.model_copy(update={
                    "utterance_tone": tone.tone,
                    "primary_emotion": tone.emotion,
                    "intensity": 0.45 if tone.emotion != "calm" else 0.0,
                    "intensity_source_level": 50.0 if tone.emotion != "calm" else 0.0,
                    "tts_instruction": tone.direction,
                })
                instruction = tone.fish_direction if preset.provider == "fish" and tone.fish_direction else render_preset_instruction(preset, cue)
                pitch = tone.pitch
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
