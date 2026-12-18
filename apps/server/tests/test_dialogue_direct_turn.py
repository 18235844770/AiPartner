import json
import uuid
from contextlib import aclosing
from dataclasses import replace

import pytest

from app.modules.dialogue.domain.direct_turn import synthesize_direct_suggestion
from app.modules.dialogue.services.turn_service import DialogueTurnService, TurnContext
from app.modules.model_adapter.services.model_adapter import ModelCallScope


class _DirectAdapter:
    def __init__(self, text: str = "哈哈，这也太真实了。") -> None:
        self.text = text
        self.structured_calls = 0
        self.stream_calls = 0

    async def complete_structured(self, task: object, messages: list[object], result_type: object, scope: object) -> object:
        del task, messages, result_type, scope
        self.structured_calls += 1
        raise AssertionError("direct mode should not call decision model")

    async def stream_text(self, task: object, messages: list[object], scope: object):
        del task, messages, scope
        self.stream_calls += 1
        yield self.text


def _minimal_context() -> TurnContext:
    return TurnContext(
        mbti_type="INTJ",
        core_traits={"title": "理性"},
        communication_preferences={"pace": "slow"},
        emotion_primary="calm",
        emotion_cause="初始化",
        relationship_summary="熟悉",
        interaction_mode="available",
        proactive_allowed=True,
        recent_messages=[{"sender_type": "user", "content": "周末想去书店"}],
        memories=[],
        immediate_facts=[{"role": "user", "content": "周末想去书店"}],
    )


def test_direct_context_preserves_more_recent_messages_and_local_days() -> None:
    context = replace(
        _minimal_context(),
        current_local_time="2026-12-19T00:10:00+08:00",
        recent_messages=[
            {"sender_type": "user", "content": f"消息 {index}", "created_at": "2026-12-18T15:00:00+00:00"}
            for index in range(24)
        ] + [{"sender_type": "user", "content": "刚刚的消息", "created_at": "2026-12-18T16:05:00+00:00"}],
    )

    direct = json.loads(context.direct_input()[1].content)
    recent = direct["recent_messages"]
    assert len(recent) == 20
    assert recent[0]["content"] == "消息 5"
    assert recent[-2]["local_day"] == "昨天"
    assert recent[-1]["local_day"] == "今天"
    assert recent[-1]["local_date"] == "2026-12-19"
    assert "local_day" not in context.recent_messages[-1]
    assert len(json.loads(context.decision_input(False)[1].content)["recent_messages"]) == 10


def test_direct_context_preserves_personal_relationship_and_speech_style() -> None:
    context = _minimal_context()
    messages = context.direct_input()
    body = json.loads(messages[1].content)
    assert body["relationship_profile"]["relationship_preferences"]["preferred_interaction"]
    assert body["speech"]["habit"]
    assert "用户明确想听建议" in messages[0].content
    assert "坦率表达自己的当下感情" in messages[0].content


def test_affection_context_does_not_prime_dormant_conflict_assertion() -> None:
    context = replace(_minimal_context(), immediate_facts=[{"role": "user", "content": "那你有多想我？"}])
    messages = context.direct_input()
    body = json.loads(messages[1].content)
    assert body["relationship_exchange"]["kind"] == "affection"
    assert "先用自然、具体的口语" in messages[0].content
    assert "self_assertion" not in body["relationship_profile"]
    assert body["relationship_profile"]["relationship_preferences"]

    tense = replace(context, emotion_detail={"levels": {"anger": 85}})
    assert "self_assertion" in json.loads(tense.direct_input()[1].content)["relationship_profile"]


def test_style_feedback_context_reaches_both_deep_decision_and_expression() -> None:
    user_text = "你偶尔说话还是有点像在讲道理，咱俩随便聊就好嘛"
    context = replace(_minimal_context(), immediate_facts=[{"role": "user", "content": user_text}])
    decision = context.decision_input(False)
    expression = context.realization_input(synthesize_direct_suggestion(user_text))
    for messages in (decision, expression):
        body = json.loads(messages[1].content)
        assert body["relationship_exchange"]["kind"] == "communication_preference"
        assert "自然展示调整" in messages[0].content

    ordinary = _minimal_context().direct_input()
    assert "relationship_exchange" not in json.loads(ordinary[1].content)


@pytest.mark.asyncio
async def test_direct_realize_uses_single_stream_call() -> None:
    adapter = _DirectAdapter()
    service = DialogueTurnService(adapter=adapter)
    context = _minimal_context()
    messages = context.direct_input()
    scope = ModelCallScope(trace_id=uuid.uuid4())
    chunks: list[str] = []
    async with aclosing(service._direct_realize_bubbles(messages, context, "周末想去书店", scope)) as stream:
        async for piece in stream:
            chunks.append(piece)
    assert adapter.structured_calls == 0
    assert adapter.stream_calls == 1
    assert chunks
