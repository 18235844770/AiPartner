import json
import struct

import httpx
import pytest
from pydantic import ValidationError

from audio_worker.backends import cloud_preset
from audio_worker.backends.cloud_preset import (
    _fish_request, _pcm_to_wav, _synthesize_segments, fish_text, repair_wav, wav_duration_ms,
)
from audio_worker.config import WorkerSettings
from audio_worker.schemas import SpeechSegment, TtsRequest


def test_fish_proxy_is_validated_and_redacted() -> None:
    config = WorkerSettings(_env_file=None, fish_proxy_url="http://fixture:secret@127.0.0.1:7890")
    assert "secret" not in repr(config)
    assert config.fish_proxy_url.get_secret_value().endswith(":7890")
    with pytest.raises(ValidationError):
        WorkerSettings(_env_file=None, fish_proxy_url="socks5://127.0.0.1:7890")


@pytest.mark.asyncio
async def test_only_fish_uses_its_dedicated_proxy(monkeypatch, tmp_path) -> None:
    proxies = []
    audio = _pcm_to_wav(b"\x01\x00" * 240, 24000)

    def client_factory(**kwargs):
        proxies.append(kwargs["proxy"])
        return httpx_client(transport=httpx.MockTransport(lambda request: httpx.Response(200)))

    async def fish(*args):
        return audio, "s3-pro-free"

    async def other_provider(*args):
        return audio

    httpx_client = httpx.AsyncClient
    monkeypatch.setattr(cloud_preset.httpx, "AsyncClient", client_factory)
    monkeypatch.setattr(cloud_preset, "_fish", fish)
    monkeypatch.setattr(cloud_preset, "_volcengine", other_provider)
    monkeypatch.setattr(cloud_preset, "_dashscope", other_provider)
    settings = WorkerSettings(_env_file=None, fish_proxy_url="http://127.0.0.1:7890", output_dir=tmp_path)
    for provider in ("fish", "volcengine", "dashscope"):
        await cloud_preset.synthesize_cloud(settings, TtsRequest(
            text="你好。", provider=provider, provider_model="model", provider_voice_id="voice",
        ))
    assert proxies == ["http://127.0.0.1:7890", None, None]


def test_fish_text_puts_instruction_in_brackets() -> None:
    assert fish_text("你好。", "语气自然") == "[语气自然] 你好。"
    assert fish_text("你好。", "  ") == "你好。"


@pytest.mark.asyncio
async def test_fish_uses_normal_speed_even_when_persona_requests_faster_speech() -> None:
    def capture(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        assert request.headers["model"] == "s3-pro-free"
        assert request.extensions["timeout"]["connect"] == 8.0
        assert payload["text"] == "[cheerful, with a smile] 你好。"
        assert payload["prosody"] == {"speed": 1.0}
        return httpx.Response(200)

    async with httpx.AsyncClient(transport=httpx.MockTransport(capture)) as client:
        await _fish_request(client, "test", "voice", TtsRequest(
            text="你好。", instruction="cheerful, with a smile", speed=1.25,
        ), "s3-pro-free")


@pytest.mark.asyncio
async def test_segmented_synthesis_keeps_order_and_the_selected_speed() -> None:
    segments = [
        SpeechSegment(text="逗你的，", instruction="带着笑意", pitch=1.04),
        SpeechSegment(text="别担心。", instruction="温和安抚", pitch=0.97),
    ]
    request = TtsRequest(text="逗你的，别担心。", speed=1.0, segments=segments)
    calls = []

    async def synthesize(client, settings, part, voice_id, model):
        calls.append((part.text, part.instruction, part.speed))
        return _pcm_to_wav(b"\x01\x00" * 240, 24000)

    async with httpx.AsyncClient() as client:
        audio = await _synthesize_segments(synthesize, client, WorkerSettings(), request, "voice", "model")
    assert calls == [(segment.text, segment.instruction, 1.0) for segment in segments]
    assert wav_duration_ms(audio) == 20

    def capture(fish_request: httpx.Request) -> httpx.Response:
        payload = json.loads(fish_request.content)
        assert payload["text"] == "[带着笑意] 逗你的， [温和安抚] 别担心。"
        assert payload["prosody"]["speed"] == 1.0
        return httpx.Response(200)

    async with httpx.AsyncClient(transport=httpx.MockTransport(capture)) as client:
        await _fish_request(client, "test", "voice", request, "s3-pro-free")


def test_repair_wav_rewrites_streaming_sizes() -> None:
    pcm = b"\x01\x00" * 240
    broken = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        0xFFFFFFFF,
        b"WAVE",
        b"fmt ",
        16,
        1,
        1,
        24000,
        48000,
        2,
        16,
        b"data",
        0xFFFFFFFF,
    ) + pcm
    repaired = repair_wav(broken, 24000)
    assert repaired[4:8] != b"\xff\xff\xff\xff"
    assert wav_duration_ms(repaired) == 10
