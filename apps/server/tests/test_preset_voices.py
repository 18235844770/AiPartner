from app.modules.audio.domain.preset_voices import (
    LOCAL_PRESET_ID,
    cache_matches,
    default_preset,
    get_preset,
    load_preset_catalog,
    render_preset_instruction,
    plan_speech_segments,
    resolve_stored_preset,
)
from app.modules.audio.domain.expression import AudioExpressionInput, build_audio_expression


def test_catalog_keeps_fish_volcengine_and_longanhuan() -> None:
    catalog = load_preset_catalog()
    by_id = {item.id: item for item in catalog.voices}
    assert set(by_id) == {
        "fish-xue-zhiqian",
        "fish-deng-ziqi",
        "fish-wang-sulong",
        "fish-xu",
        "fish-cao-yang",
        "fish-wang-fei",
        "volc-xiaohe-3",
        "longanhuan-3",
    }
    assert "volc-vivi-3" not in by_id
    assert catalog.default_id == "longanhuan-3"
    assert default_preset().id == "longanhuan-3"
    unset = resolve_stored_preset(None)
    removed = resolve_stored_preset("volc-vivi-3")
    assert unset is not None and unset.id == "longanhuan-3"
    assert removed is not None and removed.id == "longanhuan-3"
    local = resolve_stored_preset(LOCAL_PRESET_ID)
    assert local is not None and local.id == "longanhuan-3"
    assert by_id["fish-wang-sulong"].voice_id == "092d735394c64eefba2f966432c7526e"
    assert by_id["fish-xu"].name == "徐"
    assert by_id["fish-xu"].provider == "fish"
    assert by_id["fish-xu"].voice_id == "e0198f639f844b41a4aef688db892e83"
    assert by_id["fish-cao-yang"].name == "曹杨"
    assert by_id["fish-cao-yang"].provider == "fish"
    assert by_id["fish-cao-yang"].voice_id == "9ed0444bdf644deba7b83b6c804954d9"
    assert by_id["fish-wang-fei"].name == "王菲"
    assert by_id["fish-wang-fei"].provider == "fish"
    assert by_id["fish-wang-fei"].voice_id == "0422f2871d234ef5982c45c0004a498b"
    assert {item.model for item in catalog.voices if item.provider == "fish"} == {"s3-pro-free"}
    assert by_id["volc-xiaohe-3"].model == "doubao-seed-tts-3.0"
    assert by_id["longanhuan-3"].model == "cosyvoice-v3-plus"
    assert by_id["longanhuan-3"].voice_id == "longanhuan"
    assert get_preset("missing") is None
    assert get_preset("fish-yutong") is None
    assert resolve_stored_preset("fish-yutong") == default_preset()


def test_longanhuan_instruction_uses_official_scene() -> None:
    preset = get_preset("longanhuan-3")
    assert preset is not None
    def instruction(emotion: str, level: float) -> str:
        return render_preset_instruction(preset, build_audio_expression(
            AudioExpressionInput(primary=emotion, levels={emotion: level}),
        ))

    joy = instruction("joy", 75)
    jealousy = instruction("jealousy", 75)
    assert joy == "你正在进行闲聊对话，你说话的情感是happy。"
    assert jealousy == "你正在进行闲聊对话，你说话的情感是neutral。"
    assert instruction("joy", 16) == jealousy
    assert instruction("anxiety", 75) == "你正在进行闲聊对话，你说话的情感是fearful。"


def test_intensity_changes_delivery_without_changing_the_persona_baseline() -> None:
    mild = build_audio_expression(AudioExpressionInput(primary="sadness", levels={"sadness": 16}))
    strong = build_audio_expression(AudioExpressionInput(primary="sadness", levels={"sadness": 90}))
    assert strong.speed < mild.speed
    assert strong.pitch < mild.pitch == 1


def test_fish_uses_compact_delivery_cues_at_different_intensities() -> None:
    preset = get_preset("fish-xue-zhiqian")
    assert preset is not None
    mild = build_audio_expression(AudioExpressionInput(primary="joy", levels={"joy": 16}))
    strong = build_audio_expression(AudioExpressionInput(primary="joy", levels={"joy": 90}))
    assert render_preset_instruction(preset, mild) == "slightly cheerful, with a smile"
    assert render_preset_instruction(preset, strong) == "cheerful, with a smile, expressive"


def test_xiaohe_uses_normal_speed_regardless_of_expression() -> None:
    preset = get_preset("volc-xiaohe-3")
    assert preset is not None
    assert preset.resolve_speed(0.85) == 1.0
    assert preset.resolve_speed(1.25) == 1.0
    assert default_preset().resolve_speed(1.25) == 1.25


def test_speech_changes_tone_inside_a_sentence_only_at_clear_cues() -> None:
    preset = get_preset("volc-xiaohe-3")
    assert preset is not None
    expression = build_audio_expression(AudioExpressionInput(primary="calm"))
    text = "我刚刚是逗你的，不过别担心，我会陪你慢慢说。"
    segments = plan_speech_segments(text, preset, expression)
    assert [segment["text"] for segment in segments] == ["我刚刚是逗你的，", "不过别担心，我会陪你慢慢说。"]
    assert segments[0]["instruction"] != segments[1]["instruction"]
    assert plan_speech_segments("我刚到家，先倒杯水，然后坐下来聊。", preset, expression) == []


def test_stored_neutral_tone_does_not_suppress_changes_inside_a_sentence() -> None:
    fish = get_preset("fish-cao-yang")
    xiaohe = get_preset("volc-xiaohe-3")
    assert fish is not None and xiaohe is not None
    expression = build_audio_expression(AudioExpressionInput(primary="comfort", utterance_tone="neutral"))
    text = "哈哈，逗你的，不过说真的，你别担心，我会陪你。"
    for preset in (fish, xiaohe):
        segments = plan_speech_segments(text, preset, expression)
        assert "".join(segment["text"] for segment in segments) == text
        assert len(segments) == 3
        assert len({segment["instruction"] for segment in segments}) == 3
    assert plan_speech_segments("我刚到家，先倒杯水，然后坐下来聊。", fish, expression) == []


def test_leading_tone_and_later_clauses_follow_actual_speech() -> None:
    from app.modules.audio.domain.expression import UtteranceTone
    from app.modules.audio.domain.preset_voices import infer_leading_tone

    fish = get_preset("fish-cao-yang")
    assert fish is not None
    text = "你好啊，我在呢。刚才那两句就当它抽风了，不是我不理你。"
    tone = infer_leading_tone(text)
    assert tone is UtteranceTone.WARM
    expression = build_audio_expression(AudioExpressionInput(primary="comfort", utterance_tone=tone))
    segments = plan_speech_segments(text, fish, expression)
    assert "".join(segment["text"] for segment in segments) == text
    assert [segment["instruction"].split(",")[0] for segment in segments] == [
        "affectionate", "playful", "soothing",
    ]
    assert infer_leading_tone("我在考虑这个问题。") is None
    assert infer_leading_tone("刚才说完了，真的假的？") is None
    assert infer_leading_tone("真的假的？") is UtteranceTone.SURPRISED


def test_speech_segment_limit_preserves_all_original_text() -> None:
    fish = get_preset("fish-cao-yang")
    assert fish is not None
    text = "哈哈，嘿嘿，噔噔噔，不过说真的，别担心，我陪你。"
    expression = build_audio_expression(AudioExpressionInput(primary="calm", utterance_tone="neutral"))
    segments = plan_speech_segments(text, fish, expression)
    assert len(segments) == 3
    assert "".join(segment["text"] for segment in segments) == text


def test_playful_mischievous_and_silly_cues_work_for_standalone_replies() -> None:
    fish = get_preset("fish-xue-zhiqian")
    xiaohe = get_preset("volc-xiaohe-3")
    assert fish is not None and xiaohe is not None
    expression = build_audio_expression(AudioExpressionInput(primary="calm"))
    options = [
        ("我逗你的啦。", "playful", "俏皮"),
        ("我就皮一下。", "mischievous", "调皮"),
        ("噔噔噔，今日大奖是一杯空气。", "silly", "搞怪"),
    ]
    for text, en, zh in options:
        assert en in plan_speech_segments(text, fish, expression)[0]["instruction"]
        assert zh in plan_speech_segments(text, xiaohe, expression)[0]["instruction"]


def test_light_banter_can_change_tone_without_announcing_a_joke() -> None:
    fish = get_preset("fish-xue-zhiqian")
    assert fish is not None
    expression = build_audio_expression(AudioExpressionInput(primary="calm"))
    text = "你这还挺会的，被我抓到了吧？本台郑重宣布，今天的冠军是你。"
    segments = plan_speech_segments(text, fish, expression)
    assert "".join(segment["text"] for segment in segments) == text
    assert [segment["instruction"].split(",")[0] for segment in segments] == ["playful", "mischievous", "silly"]
    comfort = plan_speech_segments("你先别勉强自己，听起来你很难受。", fish, expression)
    assert "soothing" in comfort[-1]["instruction"]


def test_cache_is_scoped_to_the_selected_preset() -> None:
    fish = "fish:61b33c9a45324f69a22dbb5f91a526d0"
    assert cache_matches(f"{fish}:s2.1-pro-free", fish)
    assert cache_matches(f"{fish}:s3-pro-free", fish, expected_model="s3-pro-free")
    assert not cache_matches(f"{fish}:s2.1-pro", fish, expected_model="s3-pro-free")
    assert not cache_matches("Fun-CosyVoice3-0.5B-2512", fish)
    assert cache_matches("Fun-CosyVoice3-0.5B-2512", None)
    assert not cache_matches(f"{fish}:s2.1-pro-free", None)
