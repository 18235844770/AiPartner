"""主动话题管线与回合接入的集成回归（需 PostgreSQL）。"""

from __future__ import annotations

import json
import uuid
from contextlib import aclosing
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from app.main import create_app
from app.modules.conversation.domain.enums import SenderType
from app.modules.dialogue.domain.decision import DecisionMotivation, DecisionTopic
from app.modules.dialogue.domain.enums import DialogueAction, TopicTransition
from app.modules.dialogue.domain.suggestion import ModelDecisionSuggestion, SelfMotivation, UserNeed
from app.modules.dialogue.services.dialogue_service import DialogueService
from app.modules.dialogue.services.turn_service import DialogueTurnService
from app.modules.model_adapter.domain.errors import ModelOutputError
from app.modules.model_adapter.domain.messages import TextCompletion
from app.shared.database.session import dispose_engine, get_engine


@pytest.fixture
async def database_ready() -> None:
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


def _greeting_candidate_id(messages: list[object]) -> str | None:
    for message in reversed(messages):
        content = getattr(message, "content", None)
        if not isinstance(content, str):
            continue
        try:
            payload = json.loads(content)
        except json.JSONDecodeError:
            continue
        rows = payload.get("proactive_topic_candidates")
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            if row.get("source") == "social_ping" and row.get("expression_intent") == "casual_greeting":
                candidate_id = row.get("candidate_id")
                if isinstance(candidate_id, str) and candidate_id:
                    return candidate_id
    return None


class _Adapter:
    def __init__(
        self,
        decisions: list[object],
        text: str = "嗯。",
        *,
        inject_greeting_id: bool = False,
    ) -> None:
        self._decisions = list(decisions)
        self._text = text
        self._inject_greeting_id = inject_greeting_id
        self.calls: list[str] = []

    async def complete_structured(self, task: object, messages: list[object], result_type: object, scope: object) -> object:
        del task, result_type, scope
        self.calls.append("structured")
        item = self._decisions.pop(0)
        if isinstance(item, Exception):
            raise item
        if self._inject_greeting_id and isinstance(item, ModelDecisionSuggestion):
            candidate_id = _greeting_candidate_id(messages)
            if candidate_id:
                item = item.model_copy(update={"proactive_topic_candidate_id": candidate_id})
        return item

    async def complete_text(self, task: object, messages: list[object], scope: object, *, json_object: bool = False) -> TextCompletion:
        del task, messages, scope, json_object
        self.calls.append("text")
        return TextCompletion(
            content=self._text,
            model_name="configured-model",
            finish_reason="stop",
            input_tokens=None,
            output_tokens=None,
        )


def _close_goodnight() -> ModelDecisionSuggestion:
    return ModelDecisionSuggestion(
        should_send=True,
        primary_action=DialogueAction.CLOSE,
        secondary_actions=[],
        motivation=DecisionMotivation(primary="收束昨夜道别"),
        user_need=UserNeed(summary="没有新的用户输入"),
        self_motivation=SelfMotivation(
            interest="没有",
            viewpoint="昨天已经道别",
            desire_to_express="让用户去睡",
        ),
        topic=DecisionTopic(transition=TopicTransition.CLOSE),
        confidence=Decimal("0.900"),
        reasoning_summary="历史晚安，继续收束",
    )


def _react_ping() -> ModelDecisionSuggestion:
    return ModelDecisionSuggestion(
        should_send=True,
        primary_action=DialogueAction.REACT,
        secondary_actions=[],
        motivation=DecisionMotivation(primary="轻量触达"),
        user_need=UserNeed(summary="没有新的用户输入"),
        self_motivation=SelfMotivation(
            interest="没有",
            viewpoint="冒个泡就好",
            desire_to_express="发个表情",
        ),
        topic=DecisionTopic(transition=TopicTransition.NONE),
        confidence=Decimal("0.600"),
        reasoning_summary="无主题社交触达",
    )


def _share() -> ModelDecisionSuggestion:
    return ModelDecisionSuggestion(
        should_send=True,
        primary_action=DialogueAction.SHARE,
        secondary_actions=[],
        motivation=DecisionMotivation(primary="主动分享"),
        user_need=UserNeed(summary="没有新的用户输入"),
        self_motivation=SelfMotivation(
            interest="有一点小事想说",
            viewpoint="现在说合适",
            desire_to_express="分享一件小事",
        ),
        topic=DecisionTopic(transition=TopicTransition.NEW_TOPIC),
        confidence=Decimal("0.500"),
        reasoning_summary="主动分享",
    )


async def _prepare(name: str) -> dict[str, str]:
    app = create_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # Keep default test users outside quiet hours. Night tests set their own timezone.
        timezone = "Asia/Shanghai" if datetime.now(UTC).hour < 8 else "UTC"
        user = await client.post("/api/users", json={"display_name": name, "timezone": timezone})
        user_id = user.json()["id"]
        companion = await client.post(f"/api/users/{user_id}/companions", json={"name": "话题主动"})
        companion_id = companion.json()["id"]
        conversation = await client.post(
            f"/api/users/{user_id}/companions/{companion_id}/conversations",
            json={"title": "主动话题"},
        )
        assert (await client.post(f"/api/users/{user_id}/companions/{companion_id}/state", json={})).status_code == 201
        persona = await client.post(
            f"/api/users/{user_id}/companions/{companion_id}/persona",
            json={"mbti_type": "INFJ"},
        )
        assert persona.status_code == 201
    return {
        "user_id": user_id,
        "companion_id": companion_id,
        "conversation_id": conversation.json()["id"],
    }


async def _seed_goodnight(scope: dict[str, str], *, hours_ago: float) -> None:
    moment = datetime.now(UTC) - timedelta(hours=hours_ago)
    async with get_engine().begin() as connection:
        for sender, content in (
            (SenderType.USER.value, "今天就这样，我先睡了。"),
            (SenderType.COMPANION.value, "晚安，好梦。"),
        ):
            await connection.execute(
                text(
                    """
                    INSERT INTO messages (
                        id, conversation_id, sender_type, content_type, content,
                        status, sequence_number, created_at
                    )
                    SELECT
                        gen_random_uuid(), :conversation_id, :sender_type, 'text', :content,
                        'completed', COALESCE((SELECT max(sequence_number) FROM messages WHERE conversation_id = :conversation_id), 0) + 1,
                        :created_at
                    """
                ),
                {
                    "conversation_id": scope["conversation_id"],
                    "sender_type": sender,
                    "content": content,
                    "created_at": moment,
                },
            )
        await connection.execute(
            text(
                """
                UPDATE conversations
                SET next_sequence_number = COALESCE(
                        (SELECT MAX(sequence_number) FROM messages WHERE conversation_id = CAST(:conversation_id AS uuid)),
                        0
                    ) + 1,
                    last_message_at = COALESCE(
                        (SELECT MAX(created_at) FROM messages WHERE conversation_id = CAST(:conversation_id AS uuid)),
                        last_message_at
                    ),
                    updated_at = NOW()
                WHERE id = CAST(:conversation_id AS uuid)
                """
            ),
            {"conversation_id": scope["conversation_id"]},
        )
        await connection.execute(
            text(
                """
                INSERT INTO working_memories (
                    id, companion_id, conversation_id, summary, current_topic, open_threads, version, created_at, updated_at
                )
                VALUES (
                    gen_random_uuid(), CAST(:companion_id AS uuid), CAST(:conversation_id AS uuid),
                    '昨晚互道晚安', '道别', '[]'::jsonb, 1, :created_at, :created_at
                )
                ON CONFLICT (conversation_id) DO UPDATE
                SET summary = EXCLUDED.summary,
                    current_topic = EXCLUDED.current_topic,
                    version = working_memories.version + 1,
                    updated_at = EXCLUDED.updated_at
                """
            ),
            {
                "companion_id": scope["companion_id"],
                "conversation_id": scope["conversation_id"],
                "created_at": moment,
            },
        )


async def _decision_validation(decision_id: uuid.UUID) -> dict[str, object]:
    async with get_engine().connect() as connection:
        row = await connection.execute(
            text("SELECT validation_result, primary_action, topic FROM dialogue_decisions WHERE id = :id"),
            {"id": str(decision_id)},
        )
        item = row.mappings().first()
    assert item is not None
    validation = item["validation_result"]
    assert isinstance(validation, dict)
    return validation


@pytest.mark.asyncio
async def test_proactive_waits_for_user_after_a_delivered_message(database_ready: None) -> None:
    from app.modules.conversation.api.schemas import CreateMessageRequest
    from app.modules.conversation.services.conversation_service import ConversationService
    from app.shared.database.session import get_session_factory

    scope = await _prepare("等待回复")
    user_id, companion_id, conversation_id = (
        uuid.UUID(scope[key]) for key in ("user_id", "companion_id", "conversation_id")
    )
    daytime = datetime.now(UTC).replace(hour=13)

    async def run_proactive(now: datetime) -> tuple[uuid.UUID, _Adapter]:
        turn_id = uuid.uuid4()
        adapter = _Adapter([_share()], text="想你了。")
        async with get_session_factory()() as session:
            async with aclosing(DialogueTurnService(adapter=adapter).iter_proactive_turn(
                session, user_id, companion_id, conversation_id, managed_decision_id=turn_id, now=now,
            )) as stream:
                async for _ in stream:
                    pass
        return turn_id, adapter

    first, first_adapter = await run_proactive(daytime)
    blocked, blocked_adapter = await run_proactive(daytime + timedelta(days=2))
    assert first_adapter.calls.count("structured") == 1
    assert blocked_adapter.calls == []
    assert (await _decision_validation(blocked))["blocked"] == "unanswered_outreach"

    async with get_session_factory()() as session:
        await ConversationService().append_message(
            session, user_id, companion_id, conversation_id,
            CreateMessageRequest(sender_type=SenderType.USER, content="我回来啦"),
        )
    resumed, _ = await run_proactive(daytime + timedelta(days=2))
    async with get_session_factory()() as session:
        delivered = await DialogueService().list_recent_proactive_for_turn(
            session, user_id, companion_id, conversation_id=conversation_id,
        )
    assert {row.id for row in delivered} == {first, resumed}


@pytest.mark.asyncio
async def test_proactive_sse_order_starts_before_reply(database_ready: None) -> None:
    from app.modules.dialogue.api.stream_schemas import MessageCompleted, TurnCompleted, TurnStarted

    scope = await _prepare("流式顺序")
    await _seed_goodnight(scope, hours_ago=30)
    adapter = _Adapter([_share()], text="你好。")
    turn_id = uuid.uuid4()
    from app.shared.database.session import get_session_factory

    events: list[object] = []
    async with get_session_factory()() as session:
        async with aclosing(
            DialogueTurnService(adapter=adapter).iter_proactive_turn(
                session,
                uuid.UUID(scope["user_id"]),
                uuid.UUID(scope["companion_id"]),
                uuid.UUID(scope["conversation_id"]),
                managed_decision_id=turn_id,
            )
        ) as stream:
            async for event in stream:
                events.append(event)
    assert any(isinstance(item, TurnStarted) for item in events)
    started_at = next(index for index, item in enumerate(events) if isinstance(item, TurnStarted))
    completed_at = next(index for index, item in enumerate(events) if isinstance(item, TurnCompleted))
    assert started_at < completed_at
    if any(isinstance(item, MessageCompleted) for item in events):
        message_at = next(index for index, item in enumerate(events) if isinstance(item, MessageCompleted))
        assert started_at < message_at < completed_at


@pytest.mark.asyncio
async def test_proactive_turn_records_topic_audit_and_uses_one_decision_call(database_ready: None) -> None:
    scope = await _prepare("主动审计")
    await _seed_goodnight(scope, hours_ago=30)
    adapter = _Adapter([_share()])
    service = DialogueTurnService(adapter=adapter)
    turn_id = uuid.uuid4()
    async with get_engine().connect() as _:
        from app.shared.database.session import get_session_factory

        async with get_session_factory()() as session:
            async with aclosing(
                service.iter_proactive_turn(
                    session,
                    uuid.UUID(scope["user_id"]),
                    uuid.UUID(scope["companion_id"]),
                    uuid.UUID(scope["conversation_id"]),
                    managed_decision_id=turn_id,
                )
            ) as stream:
                async for _event in stream:
                    pass
    assert adapter.calls.count("structured") == 1
    validation = await _decision_validation(turn_id)
    audit = validation.get("proactive_topic_audit")
    assert isinstance(audit, dict)
    assert audit.get("selected_source")
    assert audit.get("expression_intent")
    assert "candidate_sources" in audit
    assert "candidate_ids" in audit


@pytest.mark.asyncio
async def test_stale_goodnight_close_is_reconciled_to_new_topic(database_ready: None) -> None:
    scope = await _prepare("不续晚安")
    await _seed_goodnight(scope, hours_ago=28)
    adapter = _Adapter([_close_goodnight()], text="早上好呀。")
    turn_id = uuid.uuid4()
    from app.shared.database.session import get_session_factory

    async with get_session_factory()() as session:
        async with aclosing(
            DialogueTurnService(adapter=adapter).iter_proactive_turn(
                session,
                uuid.UUID(scope["user_id"]),
                uuid.UUID(scope["companion_id"]),
                uuid.UUID(scope["conversation_id"]),
                managed_decision_id=turn_id,
            )
        ) as stream:
            async for _event in stream:
                pass
    validation = await _decision_validation(turn_id)
    audit = validation["proactive_topic_audit"]
    assert audit.get("previous_topic_rejected") is True
    assert audit.get("blocked_stale_close") or audit.get("corrected_historical_close")
    async with get_engine().connect() as connection:
        action = await connection.scalar(
            text("SELECT primary_action FROM dialogue_decisions WHERE id = :id"),
            {"id": str(turn_id)},
        )
    assert action != DialogueAction.CLOSE.value


@pytest.mark.asyncio
async def test_bare_proactive_can_emit_react_with_audit(database_ready: None) -> None:
    scope = await _prepare("无主题表情")
    adapter = _Adapter([_react_ping()], text="(｡･ω･｡)")
    turn_id = uuid.uuid4()
    from app.shared.database.session import get_session_factory

    async with get_session_factory()() as session:
        async with aclosing(
            DialogueTurnService(adapter=adapter).iter_proactive_turn(
                session,
                uuid.UUID(scope["user_id"]),
                uuid.UUID(scope["companion_id"]),
                uuid.UUID(scope["conversation_id"]),
                managed_decision_id=turn_id,
            )
        ) as stream:
            async for _event in stream:
                pass
    validation = await _decision_validation(turn_id)
    audit = validation["proactive_topic_audit"]
    assert audit.get("selected_source") == "social_ping"
    assert audit.get("expression_intent") == "playful_interaction"
    if audit.get("rule_recommended_source") != "social_ping":
        assert audit.get("inferred_from_action") is True


@pytest.mark.asyncio
async def test_proactive_explicit_social_candidate_id_overrides_rule(database_ready: None) -> None:
    scope = await _prepare("显式社交候选")
    await _seed_goodnight(scope, hours_ago=30)
    adapter = _Adapter([_share()], text="嗨。", inject_greeting_id=True)
    turn_id = uuid.uuid4()
    from app.shared.database.session import get_session_factory

    async with get_session_factory()() as session:
        async with aclosing(
            DialogueTurnService(adapter=adapter).iter_proactive_turn(
                session,
                uuid.UUID(scope["user_id"]),
                uuid.UUID(scope["companion_id"]),
                uuid.UUID(scope["conversation_id"]),
                managed_decision_id=turn_id,
            )
        ) as stream:
            async for _event in stream:
                pass
    validation = await _decision_validation(turn_id)
    audit = validation["proactive_topic_audit"]
    assert audit.get("model_candidate_id")
    assert audit.get("model_selected") is True
    assert audit.get("selected_source") == "social_ping"
    assert audit.get("expression_intent") == "casual_greeting"
    assert audit.get("rule_recommended_source") != "social_ping"


@pytest.mark.asyncio
async def test_decision_model_retry_still_preserves_topic_audit(database_ready: None) -> None:
    scope = await _prepare("决策重试")
    adapter = _Adapter([ModelOutputError("bad json"), _share()])
    turn_id = uuid.uuid4()
    from app.shared.database.session import get_session_factory

    async with get_session_factory()() as session:
        async with aclosing(
            DialogueTurnService(adapter=adapter).iter_proactive_turn(
                session,
                uuid.UUID(scope["user_id"]),
                uuid.UUID(scope["companion_id"]),
                uuid.UUID(scope["conversation_id"]),
                managed_decision_id=turn_id,
            )
        ) as stream:
            async for _event in stream:
                pass
    assert adapter.calls.count("structured") == 2
    validation = await _decision_validation(turn_id)
    assert "proactive_topic_audit" in validation


def _quiet_with_candidate(candidates: list[object]) -> ModelDecisionSuggestion:
    candidate_id = candidates[0].candidate_id if candidates else None  # type: ignore[attr-defined]
    return ModelDecisionSuggestion(
        should_send=False,
        primary_action=DialogueAction.QUIET,
        secondary_actions=[],
        motivation=DecisionMotivation(primary="本轮不说话"),
        user_need=UserNeed(summary="没有新的用户输入"),
        self_motivation=SelfMotivation(
            interest="没有",
            viewpoint="不宜打扰",
            desire_to_express="保持安静",
        ),
        topic=DecisionTopic(transition=TopicTransition.NONE),
        proactive_topic_candidate_id=candidate_id,
        confidence=Decimal("0.900"),
        reasoning_summary="明确选择安静",
    )


@pytest.mark.asyncio
async def test_model_quiet_is_persisted(database_ready: None) -> None:
    scope = await _prepare("模型安静")
    adapter = _Adapter(
        [
            ModelDecisionSuggestion(
                should_send=False,
                primary_action=DialogueAction.QUIET,
                secondary_actions=[],
                motivation=DecisionMotivation(primary="本轮不说话"),
                user_need=UserNeed(summary="没有新的用户输入"),
                self_motivation=SelfMotivation(
                    interest="没有",
                    viewpoint="不宜打扰",
                    desire_to_express="保持安静",
                ),
                topic=DecisionTopic(transition=TopicTransition.NONE),
                confidence=Decimal("0.900"),
                reasoning_summary="明确选择安静",
            )
        ]
    )
    turn_id = uuid.uuid4()
    from app.shared.database.session import get_session_factory

    async with get_session_factory()() as session:
        async with aclosing(
            DialogueTurnService(adapter=adapter).iter_proactive_turn(
                session,
                uuid.UUID(scope["user_id"]),
                uuid.UUID(scope["companion_id"]),
                uuid.UUID(scope["conversation_id"]),
                managed_decision_id=turn_id,
            )
        ) as stream:
            async for _event in stream:
                pass
    validation = await _decision_validation(turn_id)
    assert validation.get("proactive_gate") == "model_quiet"
    async with get_engine().connect() as connection:
        action = await connection.scalar(
            text("SELECT primary_action FROM dialogue_decisions WHERE id = :id"),
            {"id": str(turn_id)},
        )
    assert action == DialogueAction.QUIET.value
    assert adapter.calls.count("text") == 0


@pytest.mark.asyncio
async def test_prior_proactive_quiet_does_not_block_followup_topic(database_ready: None) -> None:
    scope = await _prepare("安静不挡后续")
    from app.shared.database.session import get_session_factory

    quiet_turn = uuid.uuid4()
    quiet_suggestion = ModelDecisionSuggestion(
        should_send=False,
        primary_action=DialogueAction.QUIET,
        secondary_actions=[],
        motivation=DecisionMotivation(primary="本轮不说话"),
        user_need=UserNeed(summary="没有新的用户输入"),
        self_motivation=SelfMotivation(
            interest="没有",
            viewpoint="不宜打扰",
            desire_to_express="保持安静",
        ),
        topic=DecisionTopic(transition=TopicTransition.NONE),
        confidence=Decimal("0.900"),
        reasoning_summary="明确选择安静",
    )
    user_id = uuid.UUID(scope["user_id"])
    companion_id = uuid.UUID(scope["companion_id"])
    conversation_id = uuid.UUID(scope["conversation_id"])
    dialogue = DialogueService()

    async with get_session_factory()() as session:
        async with aclosing(
            DialogueTurnService(adapter=_Adapter([quiet_suggestion])).iter_proactive_turn(
                session,
                user_id,
                companion_id,
                conversation_id,
                managed_decision_id=quiet_turn,
            )
        ) as stream:
            async for _event in stream:
                pass

    async with get_session_factory()() as session:
        audit_rows = await dialogue.list_recent_proactive_decisions(
            session,
            user_id,
            companion_id,
            conversation_id=conversation_id,
        )
        delivered_rows = await dialogue.list_recent_proactive_for_turn(
            session,
            user_id,
            companion_id,
            conversation_id=conversation_id,
        )
    assert any(row.id == quiet_turn for row in audit_rows)
    assert not any(row.id == quiet_turn for row in delivered_rows)

    share_turn = uuid.uuid4()
    share_adapter = _Adapter([_share()], text="接着说一点。")
    async with get_session_factory()() as session:
        async with aclosing(
            DialogueTurnService(adapter=share_adapter).iter_proactive_turn(
                session,
                user_id,
                companion_id,
                conversation_id,
                managed_decision_id=share_turn,
            )
        ) as stream:
            async for _event in stream:
                pass

    async with get_session_factory()() as session:
        audit_rows = await dialogue.list_recent_proactive_decisions(
            session,
            user_id,
            companion_id,
            conversation_id=conversation_id,
        )
        delivered_rows = await dialogue.list_recent_proactive_for_turn(
            session,
            user_id,
            companion_id,
            conversation_id=conversation_id,
        )
    assert any(row.id == quiet_turn for row in audit_rows)
    assert not any(row.id == quiet_turn for row in delivered_rows)
    assert any(row.id == share_turn for row in delivered_rows)

    quiet_validation = await _decision_validation(quiet_turn)
    assert quiet_validation.get("proactive_gate") == "model_quiet"
    assert "proactive_topic_audit" in quiet_validation
    share_validation = await _decision_validation(share_turn)
    audit = share_validation["proactive_topic_audit"]
    assert audit.get("blocked_unanswered_checkin") is not True
    async with get_engine().connect() as connection:
        action = await connection.scalar(
            text("SELECT primary_action FROM dialogue_decisions WHERE id = :id"),
            {"id": str(share_turn)},
        )
    assert action == DialogueAction.SHARE.value
    assert share_adapter.calls.count("text") == 1


@pytest.mark.asyncio
async def test_proactive_fallback_still_writes_topic_audit(database_ready: None) -> None:
    scope = await _prepare("主动静默")
    from app.modules.model_adapter.domain.errors import ModelTimeoutError

    adapter = _Adapter([ModelTimeoutError("timeout")])
    turn_id = uuid.uuid4()
    from app.shared.database.session import get_session_factory

    async with get_session_factory()() as session:
        async with aclosing(
            DialogueTurnService(adapter=adapter).iter_proactive_turn(
                session,
                uuid.UUID(scope["user_id"]),
                uuid.UUID(scope["companion_id"]),
                uuid.UUID(scope["conversation_id"]),
                managed_decision_id=turn_id,
            )
        ) as stream:
            async for _event in stream:
                pass
    assert adapter.calls.count("structured") == 1
    validation = await _decision_validation(turn_id)
    assert validation.get("fallback") is True
    assert "proactive_topic_audit" in validation

@pytest.mark.parametrize("emotion, expected", [("calm", "quiet"), ("sadness", "replied")])
async def test_proactive_turn_applies_late_night_gate(database_ready: None, emotion: str, expected: str) -> None:
    from app.modules.dialogue.api.stream_schemas import TurnCompleted
    from app.shared.database.session import get_session_factory

    scope = await _prepare("深夜规则")
    turn_id = uuid.uuid4()
    async with get_engine().begin() as connection:
        await connection.execute(
            text("UPDATE users SET timezone = 'Asia/Singapore' WHERE id = :id"),
            {"id": scope["user_id"]},
        )
        await connection.execute(
            text("UPDATE companion_states SET emotion = jsonb_set(emotion, '{primary}', to_jsonb(CAST(:emotion AS text))) "
                 "WHERE companion_id = :id"),
            {"id": scope["companion_id"], "emotion": emotion},
        )
    adapter = _Adapter([_share()], text="我刚想起一件小事。")
    async with get_session_factory()() as session:
        events = [
            event async for event in DialogueTurnService(adapter=adapter).iter_proactive_turn(
                session,
                uuid.UUID(scope["user_id"]),
                uuid.UUID(scope["companion_id"]),
                uuid.UUID(scope["conversation_id"]),
                managed_decision_id=turn_id,
                now=datetime(2026, 12, 1, 17, tzinfo=UTC),
            )
        ]
    assert isinstance(events[-1], TurnCompleted)
    assert events[-1].outcome == expected
    if expected == "quiet":
        assert adapter.calls == []
        assert (await _decision_validation(turn_id))["blocked"] == "late_night"
    else:
        assert adapter.calls == ["structured", "text"]


async def test_closed_topic_never_delivers_repeated_question(database_ready: None) -> None:
    from app.modules.dialogue.api.stream_schemas import MessageStarted, TurnCompleted
    from app.shared.database.session import get_session_factory

    scope = await _prepare("结束话题后的问句")
    await _seed_goodnight(scope, hours_ago=2)
    suggestion = _share().model_copy(update={"primary_action": DialogueAction.ASK})
    adapter = _Adapter([suggestion], text="后来那件事处理得怎么样")
    async with get_session_factory()() as session:
        events = [
            event async for event in DialogueTurnService(adapter=adapter).iter_proactive_turn(
                session,
                uuid.UUID(scope["user_id"]),
                uuid.UUID(scope["companion_id"]),
                uuid.UUID(scope["conversation_id"]),
                now=datetime(2026, 12, 1, 9, tzinfo=UTC),
            )
        ]
    assert not any(isinstance(event, MessageStarted) for event in events)
    assert isinstance(events[-1], TurnCompleted)
    assert events[-1].outcome == "quiet"
    assert adapter.calls == ["structured", "text", "text"]

@pytest.mark.asyncio
async def test_permanent_rejection_blocks_proactive_title_after_reload(database_ready: None) -> None:
    from app.modules.dialogue.api.stream_schemas import MessageStarted, TurnCompleted
    from app.modules.memory.services.context_service import MemoryContextService
    from app.shared.database.session import get_session_factory

    scope = await _prepare("长期话题边界")
    ids = tuple(uuid.UUID(scope[key]) for key in ("user_id", "companion_id", "conversation_id"))
    memory = MemoryContextService()
    async with get_session_factory()() as session:
        await memory.record_topic_transition(session, *ids, "new_topic", str(uuid.uuid4()), topic_title="考研")
        await memory.record_topic_transition(session, *ids, "close", None, rejected=True, user_spoke=True)
        await memory.record_topic_transition(session, *ids, "close", None, rejected=True, permanent=True, user_spoke=True)
        await memory.record_topic_transition(session, *ids, "new_topic", "散步", user_spoke=True)
    adapter = _Adapter([_share()], text="上次的考研计划有进展了。")
    async with get_session_factory()() as session:
        events = [event async for event in DialogueTurnService(adapter=adapter).iter_proactive_turn(session, *ids)]
    assert "text" in adapter.calls
    assert not any(isinstance(event, MessageStarted) for event in events)
    assert isinstance(events[-1], TurnCompleted) and events[-1].outcome == "quiet"
