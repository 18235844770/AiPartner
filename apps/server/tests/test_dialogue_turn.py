import asyncio
import json
import uuid
from contextlib import aclosing
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from app.main import create_app
from app.modules.dialogue.api.stream_schemas import MessageCompleted, MessageDelta, TurnStarted, encode_sse
from app.modules.dialogue.api.turn_router import _event_response, get_turn_service
from app.modules.dialogue.domain.context import decision_messages, final_send
from app.modules.dialogue.domain.decision import DecisionMotivation, DecisionTopic
from app.modules.dialogue.domain.enums import DialogueAction, TopicTransition
from app.modules.dialogue.domain.suggestion import (
    FactCheckResult,
    ModelDecisionSuggestion,
    SelfMotivation,
    UserNeed,
)
from app.modules.dialogue.services.turn_service import (
    _MIN_MESSAGE_GAP_SECONDS,
    DialogueTurnService,
    TurnContext,
    _ReplyDelivery,
    _Sequence,
)
from app.modules.model_adapter.domain.errors import ModelOutputError, ModelTimeoutError
from app.modules.temporal.services.context_builder import TemporalContext
from app.modules.model_adapter.domain.messages import TextCompletion
from app.modules.model_adapter.services.model_adapter import ModelCallScope
from app.shared.database.session import dispose_engine, get_engine


def test_decision_prompt_omits_relationship_scores_and_does_not_invent_memories() -> None:
    messages = decision_messages(
        mbti_type="INFJ",
        core_traits={"title": "内在连贯"},
        communication_preferences={"pace": "slow"},
        emotion_primary="calm",
        emotion_cause="状态初始化",
        relationship_summary="状态初始化",
        interaction_mode="available",
        proactive_allowed=False,
        recent_messages=[{"sender_type": "user", "content": "今天先这样"}],
        repair=True,
    )
    body = messages[1].content
    parsed = json.loads(body)
    # 不把旧的关系总分当作可见好感度塞进决策上下文。
    assert "closeness" not in parsed["state"]
    assert "trust" not in parsed["state"]
    assert "attachment" not in parsed["state"]
    assert "attachment_state" in parsed["state"]
    assert "summary" in parsed["state"]["emotion"]
    assert parsed["acquired_memories"] == []
    assert "陪伴者" in body
    assert "interaction_energy" in body
    assert "current_local_time" in messages[0].content or "current_local_time" in body
    assert "Dialogue Policy" in messages[0].content
    assert "quiet_usage" in messages[0].content or "不得选择 Quiet" in messages[0].content
    assert "fact_check" in messages[0].content
    assert "今天先这样" in body
    assert "上一次输出不符合结构" in messages[2].content
    assert "invalid output" not in messages[2].content


def test_not_sending_becomes_quiet() -> None:
    suggestion = _suggestion(DialogueAction.RESPOND, should_send=False)
    action, should_send = final_send(suggestion)
    assert action == DialogueAction.QUIET
    assert should_send is False
    quiet, send = final_send(_suggestion(DialogueAction.QUIET, should_send=True))
    assert quiet == DialogueAction.QUIET
    assert send is False


def test_sse_frame_names_the_event_and_keeps_data_on_one_line() -> None:
    frame = encode_sse(
        TurnStarted(
            turn_id=uuid.UUID("11111111-1111-1111-1111-111111111111"),
            conversation_id=uuid.UUID("22222222-2222-2222-2222-222222222222"),
            sequence=0,
        )
    )
    assert frame.startswith("id: 0\nevent: turn.started\ndata:")
    assert frame.endswith("\n\n")
    assert "\n{" not in frame


class _Adapter:
    def __init__(self, decisions: list[object], text: str = "我在。", fail_text: bool = False) -> None:
        self._decisions = list(decisions)
        self._text = text
        self._fail_text = fail_text
        self.calls: list[tuple[str, list[object]]] = []

    async def complete_structured(self, task: object, messages: list[object], result_type: object, scope: object) -> object:
        del task, result_type, scope
        self.calls.append(("structured", messages))
        item = self._decisions.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    async def complete_text(self, task: object, messages: list[object], scope: object, *, json_object: bool = False) -> TextCompletion:
        del task, scope, json_object
        self.calls.append(("text", messages))
        if self._fail_text:
            raise ModelTimeoutError("表达模型超时")
        return TextCompletion(
            content=self._text,
            model_name="configured-model",
            finish_reason="stop",
            input_tokens=None,
            output_tokens=None,
        )


class _PartialStream(_Adapter):
    async def stream_text(self, task: object, messages: list[object], scope: object):
        del task, scope
        self.calls.append(("stream", messages))
        yield "半句"
        raise ModelTimeoutError("表达模型超时")


class _ScriptedStream:
    def __init__(self, chunks: list[str], *, fail_after: bool = False) -> None:
        self._chunks = chunks
        self._fail_after = fail_after

    async def stream_text(self, *_args: object):
        for chunk in self._chunks:
            yield chunk
        if self._fail_after:
            raise ModelTimeoutError("表达模型超时")


def _suggestion(action: DialogueAction, should_send: bool, secondary: list[DialogueAction] | None = None) -> ModelDecisionSuggestion:
    return ModelDecisionSuggestion(
        should_send=should_send,
        primary_action=action,
        secondary_actions=secondary or [],
        motivation=DecisionMotivation(primary="回应用户当前表达"),
        user_need=UserNeed(summary="用户在说当前的感受"),
        self_motivation=SelfMotivation(
            interest="没有必须接上的个人兴趣",
            viewpoint="先接住这句话",
            desire_to_express="回应，不追加问题",
        ),
        topic=DecisionTopic(transition=TopicTransition.CONTINUE),
        confidence=Decimal("0.500"),
        reasoning_summary="先确定行为，再决定是否发送",
    )


@pytest.fixture
async def database_ready():
    await dispose_engine()
    try:
        async with get_engine().connect() as connection:
            await connection.execute(text("SELECT 1"))
    except Exception as exc:
        await dispose_engine()
        pytest.skip(f"PostgreSQL 不可用，跳过集成测试: {exc}")
    try:
        yield
    finally:
        await dispose_engine()


async def _prepare(client: AsyncClient) -> SimpleNamespace:
    user = await client.post("/api/users", json={"display_name": "回合测试用户"})
    user_id = user.json()["id"]
    companion = await client.post(f"/api/users/{user_id}/companions", json={"name": "回合陪伴"})
    companion_id = companion.json()["id"]
    conversation = await client.post(
        f"/api/users/{user_id}/companions/{companion_id}/conversations",
        json={"title": "回合会话"},
    )
    conversation_id = conversation.json()["id"]
    state = await client.post(f"/api/users/{user_id}/companions/{companion_id}/state", json={})
    assert state.status_code == 201
    persona = await client.post(
        f"/api/users/{user_id}/companions/{companion_id}/persona",
        json={"mbti_type": "INFJ"},
    )
    assert persona.status_code == 201
    return SimpleNamespace(
        user_id=user_id,
        companion_id=companion_id,
        conversation_id=conversation_id,
        turns=f"/api/users/{user_id}/companions/{companion_id}/conversations/{conversation_id}/turns",
        proactive=f"/api/users/{user_id}/companions/{companion_id}/proactive-turns",
        messages=f"/api/users/{user_id}/companions/{companion_id}/conversations/{conversation_id}/messages",
        decisions=f"/api/users/{user_id}/companions/{companion_id}/decisions",
        state=f"/api/users/{user_id}/companions/{companion_id}/state",
    )


def _events(response: object) -> list[tuple[str, dict[str, object]]]:
    status_code = getattr(response, "status_code")
    headers = getattr(response, "headers")
    text = getattr(response, "text")
    assert status_code == 200
    assert str(headers["content-type"]).startswith("text/event-stream")
    events: list[tuple[str, dict[str, object]]] = []
    for block in str(text).split("\n\n"):
        if not block.strip():
            continue
        name = ""
        data: dict[str, object] = {}
        for line in block.splitlines():
            if line.startswith("event:"):
                name = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                parsed = json.loads(line.split(":", 1)[1].strip())
                assert isinstance(parsed, dict)
                data = parsed
        events.append((name, data))
    assert [int(item[1]["sequence"]) for item in events] == list(range(len(events)))
    return events


def _client(adapter: _Adapter) -> AsyncClient:
    app = create_app()
    app.dependency_overrides[get_turn_service] = lambda: DialogueTurnService(adapter=adapter)
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


@pytest.mark.asyncio
async def test_quiet_does_not_generate_a_message(database_ready: None) -> None:
    adapter = _Adapter([_suggestion(DialogueAction.QUIET, False)])
    async with _client(adapter) as client:
        scope = await _prepare(client)
        response = await client.post(scope.turns, json={"content": "我先安静一会儿"})
        events = _events(response)
        assert [name for name, _data in events] == ["turn.started", "turn.completed"]
        assert events[-1][1]["outcome"] == "quiet"
        decision = await client.get(f"{scope.decisions}/{events[0][1]['turn_id']}")
        assert decision.status_code == 200
        assert decision.json()["primary_action"] == "quiet"
        assert decision.json()["status"] == "completed"
        assert decision.json()["result_message_id"] is None
        messages = await client.get(scope.messages)
        body = messages.json()
        assert [item["sender_type"] for item in body] == ["user"]
        boundary = body[0]["metadata"]["user_boundary"]
        assert boundary["reply_limit"] == "this_turn_quiet"
        assert boundary["contact_change"] == "temporary"
        state = await client.get(scope.state)
        assert state.json()["interaction"]["outreach_hold"] == "temporary"
        assert state.json()["interaction"]["last_companion_message_at"] is None
        assert state.json()["relationship"]["closeness"] == 0
        history = await client.get(f"{scope.state}/events")
        assert history.status_code == 200
        received = [item for item in history.json() if item["source_type"] == "user_message"]
        assert received
        assert received[0]["message_id"] == body[0]["id"]
        assert all(item["source_type"] != "system" for item in received)
    assert adapter.calls == []


@pytest.mark.asyncio
async def test_respond_keeps_the_decided_action_and_uses_the_realization(database_ready: None) -> None:
    adapter = _Adapter([_suggestion(DialogueAction.RESPOND, True, [DialogueAction.REACT])], text="今天辛苦了。")
    async with _client(adapter) as client:
        scope = await _prepare(client)
        response = await client.post(scope.turns, json={"content": "今天有点累"})
        events = _events(response)
        assert [name for name, _data in events] == [
            "turn.started",
            "message.started",
            "message.delta",
            "message.completed",
            "turn.completed",
        ]
        assert events[-1][1]["outcome"] == "replied"
        assert events[2][1]["delta"] == "今天辛苦了"
        decision = await client.get(f"{scope.decisions}/{events[0][1]['turn_id']}")
        assert decision.json()["primary_action"] == "respond"
        assert decision.json()["secondary_actions"] == ["react"]
        messages = await client.get(scope.messages)
        assert messages.json()[1]["content"] == "今天辛苦了"
        assert messages.json()[1]["status"] == "completed"
        assert messages.json()[1]["id"] == events[1][1]["message_id"]
        state = await client.get(scope.state)
        body = state.json()
        assert body["version"] == 2
        assert body["emotion"]["primary"] == "专注"
        assert body["emotion"]["cause_summary"] == "这一轮在听用户说话"
        assert body["motivation"]["primary"] == "listen"
        assert body["motivation"]["secondary"] == ["connect"]
        assert body["interaction"]["waiting_for_user"] is True
        assert body["interaction"]["consecutive_unanswered_messages"] == 1
        assert body["interaction"]["last_user_response_at"] is not None
        assert body["interaction"]["last_companion_message_at"] is not None
        assert body["interaction"]["proactive_allowed"] is True
        assert body["relationship"]["closeness"] == 0
        assert body["relationship"]["attachment_strength"] >= 0
        assert body["relationship"]["summary"]
        assert "初识" in body["relationship"]["summary"] or "熟悉" in body["relationship"]["summary"] or "交流" in body["relationship"]["summary"]
        events_response = await client.get(f"{scope.state}/events")
        assert events_response.status_code == 200
        recorded = [item for item in events_response.json() if item["source_type"] == "dialogue_decision"]
        assert len(recorded) == 1
        assert recorded[0]["dialogue_decision_id"] == events[0][1]["turn_id"]
    assert [name for name, _messages in adapter.calls] == ["structured", "text"]
    sent = adapter.calls[0][1][1].content
    sent_body = json.loads(sent)
    assert "closeness" not in sent_body["state"]
    assert "trust" not in sent_body["state"]
    assert sent_body["acquired_memories"] == []
    assert "陪伴者" in sent
    assert '"source": "current_message"' in sent
    assert "今天有点累" in sent


@pytest.mark.asyncio
async def test_a_longer_reply_is_sent_as_consecutive_messages(database_ready: None) -> None:
    reply = "就着锅吃也挺自在的。热气要是散了就有点可惜。"
    adapter = _Adapter([_suggestion(DialogueAction.RESPOND, True)], text=reply)
    async with _client(adapter) as client:
        scope = await _prepare(client)
        response = await client.post(scope.turns, json={"content": "锅里的面还热着"})
        events = _events(response)
        assert [name for name, _data in events] == [
            "turn.started",
            "message.started",
            "message.delta",
            "message.completed",
            "message.started",
            "message.delta",
            "message.completed",
            "turn.completed",
        ]
        deltas = [data["delta"] for name, data in events if name == "message.delta"]
        assert deltas == ["就着锅吃也挺自在的", "热气要是散了就有点可惜"]
        messages = await client.get(scope.messages)
        companion = [item for item in messages.json() if item["sender_type"] == "companion"]
        assert [item["content"] for item in companion] == deltas
        assert companion[0]["metadata"]["delivery_group"] == companion[1]["metadata"]["delivery_group"]
        decision = await client.get(f"{scope.decisions}/{events[0][1]['turn_id']}")
        assert decision.json()["result_message_id"] == companion[0]["id"]


@pytest.mark.asyncio
async def test_first_bubble_is_recorded_and_sent_while_model_is_still_generating() -> None:
    allow_second_sentence = asyncio.Event()

    class GatedStream(_Adapter):
        async def stream_text(self, *_args):
            yield "就着锅吃也挺自在的。"
            await allow_second_sentence.wait()
            yield "热气要是散了就有点可惜。"

    record = AsyncMock()
    service = DialogueTurnService(dialogue=SimpleNamespace(record_sent_message=record), adapter=GatedStream([]))
    context = TurnContext(
        mbti_type="INFJ", core_traits={}, communication_preferences={}, emotion_primary="calm",
        emotion_cause="", relationship_summary="", interaction_mode="available", proactive_allowed=True,
        recent_messages=[{"sender_type": "user", "content": "锅里的面还热着"}], memories=[], immediate_facts=[],
    )
    bubbles = service._realize_bubbles(
        _suggestion(DialogueAction.RESPOND, True), context, ModelCallScope(trace_id=uuid.uuid4()),
    )
    delivery = _ReplyDelivery(first_message_id=uuid.uuid4())
    async with aclosing(service._deliver_reply(
        object(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), _Sequence(), delivery, bubbles,
    )) as events:
        async with asyncio.timeout(1):
            first = [await anext(events) for _ in range(3)]
        assert isinstance(first[1], MessageDelta)
        assert first[1].delta == "就着锅吃也挺自在的"
        assert isinstance(first[2], MessageCompleted)
        assert record.await_count == 1
        assert record.await_args.kwargs == {"message_id": delivery.first_message_id, "content": first[1].delta}
        first_sent_at = delivery.last_sent_at
        allow_second_sentence.set()
        second = [event async for event in events]

    assert isinstance(second[1], MessageDelta)
    assert second[1].delta == "热气要是散了就有点可惜"
    assert isinstance(second[2], MessageCompleted)
    assert record.await_count == 2
    assert delivery.last_sent_at - first_sent_at >= _MIN_MESSAGE_GAP_SECONDS - 0.01


def _turn_context(text: str, temporal: TemporalContext | None = None) -> TurnContext:
    return TurnContext(
        mbti_type="INFJ",
        core_traits={},
        communication_preferences={},
        emotion_primary="calm",
        emotion_cause="",
        relationship_summary="",
        interaction_mode="available",
        proactive_allowed=True,
        recent_messages=[{"sender_type": "user", "content": text}],
        memories=[],
        immediate_facts=[],
        temporal=temporal,
    )


async def _realized(service: DialogueTurnService, suggestion: ModelDecisionSuggestion, context: TurnContext) -> list[str]:
    return [
        item async for item in service._realize_bubbles(
            suggestion, context, ModelCallScope(trace_id=uuid.uuid4()), user_triggered=True,
        )
    ]


@pytest.mark.asyncio
async def test_failed_speech_check_does_not_deliver() -> None:
    from datetime import UTC, datetime

    from app.modules.temporal.domain.clock import ContinuityState, DayPart
    from app.modules.temporal.domain.routine import RoutineSegment

    unmarked = DialogueTurnService(adapter=_ScriptedStream(["这样好不好。"]))
    with pytest.raises(ModelOutputError):
        await _realized(unmarked, _suggestion(DialogueAction.RESPOND, True), _turn_context("锅里的面还热着"))

    closing = DialogueTurnService(adapter=_ScriptedStream(["我跟着哼了一段。"]))
    with pytest.raises(ModelOutputError):
        await _realized(closing, _suggestion(DialogueAction.RESPOND, True), _turn_context("今天就这样，我先睡了"))

    conflict = _suggestion(DialogueAction.RESPOND, True).model_copy(update={
        "fact_check": FactCheckResult(
            has_conflict=True,
            conflict_summary="间隔已经很久，不是刚刚",
            should_correct=True,
        ),
    })
    temporal = TemporalContext(
        now=datetime(2026, 12, 12, 1, tzinfo=UTC),
        timezone="Asia/Shanghai",
        routine_timezone="Asia/Shanghai",
        weekday=4,
        daypart=DayPart.LATE_NIGHT,
        last_user_message_at=None,
        last_assistant_message_at=None,
        last_interaction_at=None,
        last_proactive_message_at=None,
        elapsed_since_last_interaction=None,
        gap_phrase=None,
        continuity=ContinuityState(active=False, short_gap=False, long_gap=True, new_day=True),
        crossed_midnight=True,
        current_routine_segment=RoutineSegment.LATE_NIGHT,
        activity_tendency=0.2,
        routine_confidence=Decimal("0.5"),
    )
    factual = DialogueTurnService(adapter=_ScriptedStream(["我们刚刚还聊过这件事。"]))
    with pytest.raises(ModelOutputError):
        await _realized(
            factual, conflict, _turn_context("锅里的面还热着", temporal=temporal),
        )


@pytest.mark.asyncio
async def test_timeout_does_not_leak_a_cached_first_bubble() -> None:
    service = DialogueTurnService(adapter=_ScriptedStream(["好，那就安心睡吧。"], fail_after=True))
    with pytest.raises(ModelTimeoutError):
        await _realized(service, _suggestion(DialogueAction.RESPOND, True), _turn_context("今天就这样，我先睡了"))


@pytest.mark.asyncio
async def test_disconnected_sse_closes_turn_between_events() -> None:
    closed = False

    async def stream():
        nonlocal closed
        try:
            yield TurnStarted(turn_id=uuid.uuid4(), sequence=0)
        finally:
            closed = True

    response = await _event_response(stream())

    async def send(message):
        if message["type"] == "http.response.body":
            raise OSError("client disconnected")

    with pytest.raises(OSError):
        await response.stream_response(send)
    assert closed


@pytest.mark.asyncio
async def test_failed_continuation_keeps_completed_bubble(database_ready: None) -> None:
    class FailedContinuation(_Adapter):
        async def stream_text(self, *_args):
            yield "就着锅吃也挺自在的。热"
            raise ModelTimeoutError("表达模型超时")

    adapter = FailedContinuation([_suggestion(DialogueAction.RESPOND, True)])
    async with _client(adapter) as client:
        scope = await _prepare(client)
        response = await client.post(scope.turns, json={"content": "锅里的面还热着"})
        events = _events(response)
        assert [name for name, _data in events] == [
            "turn.started", "message.started", "message.delta", "message.completed", "turn.failed",
        ]
        messages = await client.get(scope.messages)
        companion = [item for item in messages.json() if item["sender_type"] == "companion"]
        assert [(item["content"], item["status"]) for item in companion] == [("就着锅吃也挺自在的", "completed")]
        decision = await client.get(f"{scope.decisions}/{events[0][1]['turn_id']}")
        assert decision.json()["status"] == "failed"
        assert decision.json()["result_message_id"] == companion[0]["id"]


@pytest.mark.asyncio
async def test_decision_failure_uses_one_repair_then_a_plain_fallback(database_ready: None) -> None:
    adapter = _Adapter(
        [
            ModelOutputError("模型输出不符合结构"),
            ModelOutputError("模型输出不符合结构"),
        ]
    )
    async with _client(adapter) as client:
        scope = await _prepare(client)
        response = await client.post(scope.turns, json={"content": "在吗"})
        events = _events(response)
        assert events[-1][1]["outcome"] == "replied"
        decision = await client.get(f"{scope.decisions}/{events[0][1]['turn_id']}")
        assert decision.json()["primary_action"] == "respond"
        assert decision.json()["reasoning_summary"] == "决策模型不可用，改为简短回应"
        messages = await client.get(scope.messages)
        assert messages.json()[1]["content"] == "我暂时无法完成这次回复"
    assert [name for name, _messages in adapter.calls] == ["structured", "structured"]


@pytest.mark.asyncio
async def test_one_schema_repair_then_realization(database_ready: None) -> None:
    adapter = _Adapter(
        [ModelOutputError("模型输出不符合结构"), _suggestion(DialogueAction.ASK, True)],
        text="你想先说哪一件？",
    )
    async with _client(adapter) as client:
        scope = await _prepare(client)
        response = await client.post(scope.turns, json={"content": "有两件事"})
        events = _events(response)
        decision = await client.get(f"{scope.decisions}/{events[0][1]['turn_id']}")
        assert decision.json()["primary_action"] == "ask"
        messages = await client.get(scope.messages)
        assert messages.json()[1]["content"] == "你想先说哪一件？"
    assert [name for name, _messages in adapter.calls] == ["structured", "structured", "text"]


@pytest.mark.asyncio
async def test_user_realization_failure_keeps_respond_and_uses_the_fallback_sentence(database_ready: None) -> None:
    adapter = _Adapter([_suggestion(DialogueAction.RESPOND, True)], fail_text=True)
    async with _client(adapter) as client:
        scope = await _prepare(client)
        response = await client.post(scope.turns, json={"content": "说完了"})
        events = _events(response)
        assert "message.completed" in [name for name, _data in events]
        assert events[-1][1]["outcome"] == "replied"
        decision = await client.get(f"{scope.decisions}/{events[0][1]['turn_id']}")
        assert decision.json()["primary_action"] == "respond"
        messages = await client.get(scope.messages)
        assert messages.json()[1]["content"] == "我暂时无法完成这次回复"


@pytest.mark.asyncio
async def test_duplicate_client_message_calls_the_model_once(database_ready: None) -> None:
    adapter = _Adapter([_suggestion(DialogueAction.RESPOND, True)], text="第一次。")
    client_message_id = str(uuid.uuid4())
    async with _client(adapter) as client:
        scope = await _prepare(client)
        first = await client.post(scope.turns, json={"content": "同一句", "client_message_id": client_message_id})
        second = await client.post(scope.turns, json={"content": "同一句", "client_message_id": client_message_id})
        first_events = _events(first)
        second_events = _events(second)
        assert second_events[0][1]["turn_id"] == first_events[0][1]["turn_id"]
        assert second_events[-1][1]["outcome"] == "replied"
        messages = await client.get(scope.messages)
        assert len(messages.json()) == 2
    assert [name for name, _messages in adapter.calls] == ["structured", "text"]


async def _set_proactive_allowed(client: AsyncClient, state_url: str, *, allowed: bool) -> None:
    current = await client.get(state_url)
    assert current.status_code == 200
    body = current.json()
    interaction = dict(body["interaction"])
    if interaction.get("proactive_allowed") is allowed:
        return
    interaction["proactive_allowed"] = allowed
    changed = await client.post(
        f"{state_url}/changes",
        json={
            "expected_version": body["version"],
            "source_type": "system",
            "reason": "调试中打开主动交流" if allowed else "调试中关闭主动交流",
            "interaction": interaction,
        },
    )
    assert changed.status_code == 200


@pytest.mark.asyncio
async def test_blocked_proactive_does_not_call_the_model(database_ready: None) -> None:
    adapter = _Adapter([_suggestion(DialogueAction.SHARE, True)])
    async with _client(adapter) as client:
        scope = await _prepare(client)
        await _set_proactive_allowed(client, scope.state, allowed=False)
        response = await client.post(scope.proactive, json={"conversation_id": scope.conversation_id})
        events = _events(response)
        assert [name for name, _data in events] == ["turn.started", "turn.completed"]
        assert events[-1][1]["outcome"] == "quiet"
        decision = await client.get(f"{scope.decisions}/{events[0][1]['turn_id']}")
        assert decision.json()["primary_action"] == "quiet"
        assert decision.json()["reasoning_summary"] == "当前不允许主动交流"
        assert decision.json()["result_message_id"] is None
        messages = await client.get(scope.messages)
        assert messages.json() == []
    assert adapter.calls == []


@pytest.mark.asyncio
async def test_proactive_model_failure_stays_quiet(database_ready: None) -> None:
    adapter = _Adapter([ModelTimeoutError("决策模型超时")])
    async with _client(adapter) as client:
        scope = await _prepare(client)
        response = await client.post(scope.proactive, json={"conversation_id": scope.conversation_id})
        events = _events(response)
        assert [name for name, _data in events] == ["turn.started", "turn.completed"]
        assert events[-1][1]["outcome"] == "quiet"
        decision = await client.get(f"{scope.decisions}/{events[0][1]['turn_id']}")
        assert decision.json()["primary_action"] == "quiet"
        assert decision.json()["result_message_id"] is None
        assert decision.json()["reasoning_summary"] == "决策模型不可用，不主动发送"
    assert [name for name, _messages in adapter.calls] == ["structured"]


@pytest.mark.asyncio
async def test_proactive_realization_failure_does_not_send(database_ready: None) -> None:
    adapter = _Adapter([_suggestion(DialogueAction.SHARE, True)], fail_text=True)
    async with _client(adapter) as client:
        scope = await _prepare(client)
        response = await client.post(scope.proactive, json={"conversation_id": scope.conversation_id})
        events = _events(response)
        assert [name for name, _data in events] == ["turn.started", "turn.completed"]
        assert events[-1][1]["outcome"] == "quiet"
        decision = await client.get(f"{scope.decisions}/{events[0][1]['turn_id']}")
        assert decision.json()["primary_action"] == "quiet"
        assert decision.json()["status"] == "completed"
        assert decision.json()["result_message_id"] is None
        messages = await client.get(scope.messages)
        assert messages.json() == []


@pytest.mark.asyncio
async def test_partial_realization_failure_does_not_complete_the_message(database_ready: None) -> None:
    adapter = _PartialStream([_suggestion(DialogueAction.RESPOND, True)])
    async with _client(adapter) as client:
        scope = await _prepare(client)
        response = await client.post(scope.turns, json={"content": "说到一半"})
        events = _events(response)
        names = [name for name, _data in events]
        assert "message.delta" in names
        assert "message.completed" not in names
        assert names[-1] == "turn.failed"
        assert events[-1][1]["error"] == {
            "code": "MODEL_TIMEOUT",
            "message": "模型服务暂时不可用",
            "retryable": True,
        }
        decision = await client.get(f"{scope.decisions}/{events[0][1]['turn_id']}")
        assert decision.json()["status"] == "failed"
        messages = await client.get(scope.messages)
        assert messages.json()[1]["content"] == "半句"
        assert messages.json()[1]["status"] == "failed"
        assert messages.json()[1]["id"] == events[1][1]["message_id"]


@pytest.mark.asyncio
async def test_proactive_reply_streams_one_message(database_ready: None) -> None:
    adapter = _Adapter([_suggestion(DialogueAction.SHARE, True)], text="我来找你。")
    async with _client(adapter) as client:
        scope = await _prepare(client)
        response = await client.post(scope.proactive, json={"conversation_id": scope.conversation_id})
        events = _events(response)
        assert [name for name, _data in events] == [
            "turn.started",
            "message.started",
            "message.delta",
            "message.completed",
            "turn.completed",
        ]
        assert events[2][1]["delta"] == "我来找你"
        assert events[-1][1]["outcome"] == "replied"
        messages = await client.get(scope.messages)
        assert len(messages.json()) == 1
        assert messages.json()[0]["sender_type"] == "companion"
        assert messages.json()[0]["status"] == "completed"
        assert messages.json()[0]["id"] == events[1][1]["message_id"]
    assert [name for name, _messages in adapter.calls] == ["structured", "text"]


@pytest.mark.asyncio
async def test_partial_proactive_failure_does_not_complete_the_message(database_ready: None) -> None:
    adapter = _PartialStream([_suggestion(DialogueAction.SHARE, True)])
    async with _client(adapter) as client:
        scope = await _prepare(client)
        response = await client.post(scope.proactive, json={"conversation_id": scope.conversation_id})
        events = _events(response)
        names = [name for name, _data in events]
        assert "message.completed" not in names
        assert names[-1] == "turn.failed"
        decision = await client.get(f"{scope.decisions}/{events[0][1]['turn_id']}")
        assert decision.json()["status"] == "failed"
        messages = await client.get(scope.messages)
        assert messages.json()[0]["content"] == "半句"
        assert messages.json()[0]["status"] == "failed"

