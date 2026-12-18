"""原生多模态图片对话：请求结构、历史图片、路由、日志和失败路径。"""

import json
import uuid
from base64 import b64decode
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from PIL import Image

from app.config.settings import Settings
from app.modules.conversation.domain.chat_image import IMAGE_ONLY_TEXT
from app.modules.dialogue.domain.context_builder import decision_system_prompt, realization_system_prompt
from app.modules.dialogue.domain.decision import DecisionMotivation, DecisionTopic
from app.modules.dialogue.domain.enums import DialogueAction, TopicTransition
from app.modules.dialogue.domain.suggestion import ModelDecisionSuggestion, SelfMotivation, UserNeed
from app.modules.dialogue.domain.visual import TimelineEntry, VisualInputError, candidate_image_ids, plan_visual_context
from app.modules.dialogue.services.turn_service import TurnContext
from app.modules.infrastructure.domain.enums import ModelConfigKey
from app.modules.infrastructure.domain.log_capture import redact_secrets
from app.modules.memory.domain.extraction import extraction_messages
from app.modules.model_adapter.domain.errors import ModelCapabilityError, ModelHttpError
from app.modules.model_adapter.domain.messages import ChatMessage, ImageContentPart, image_content_part, snapshot_message
from app.modules.model_adapter.services.deepseek_client import DeepSeekHttpClient
from app.modules.model_adapter.services.model_adapter import ModelAdapter, ModelCallScope


def _jpeg(color: str) -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (24, 16), color).save(buffer, "JPEG", quality=80)
    return buffer.getvalue()


def _entry(
    sequence: int, sender: str, content: str, image: bytes | None = None, *, image_only: bool = False,
) -> tuple[TimelineEntry, bytes | None]:
    return TimelineEntry(
        message_id=uuid.uuid4(), sequence_number=sequence, sender_type=sender, content=content,
        has_image=image is not None, image_only=image_only,
    ), image


def _plan(rows: list[tuple[TimelineEntry, bytes | None]], **kwargs: int):
    images = {entry.message_id: blob for entry, blob in rows if blob is not None}
    return plan_visual_context(
        [entry for entry, _blob in rows], images,
        context_turns=kwargs.get("context_turns", 5),
        history_limit=kwargs.get("history_limit", 2),
        max_bytes=kwargs.get("max_bytes", 3 * 1024 * 1024),
    )


def _context(plan, recent: list[dict[str, str]], *, mbti: str, facts: list[dict[str, str]] | None = None) -> TurnContext:
    return TurnContext(
        mbti_type=mbti, core_traits={"title": mbti}, communication_preferences={}, emotion_primary="calm",
        emotion_cause="今天很安静", relationship_summary="关系保持稳定", interaction_mode="available",
        proactive_allowed=True, recent_messages=recent, memories=[], immediate_facts=facts or [],
        visual_messages=plan.messages, visual_drop_count=plan.drop_count,
    )


def _suggestion() -> ModelDecisionSuggestion:
    return ModelDecisionSuggestion(
        should_send=True, primary_action=DialogueAction.RESPOND, secondary_actions=[],
        motivation=DecisionMotivation(primary="回应当下"),
        user_need=UserNeed(summary="用户在分享眼前的内容"),
        self_motivation=SelfMotivation(
            interest="没有必须接上的个人兴趣", viewpoint="先看清楚再说话", desire_to_express="自然回应",
        ),
        topic=DecisionTopic(transition=TopicTransition.CONTINUE),
        confidence=Decimal("0.600"), reasoning_summary="先看图片再回应",
    )


def _image_blobs(messages: list[ChatMessage]) -> list[bytes]:
    found: list[bytes] = []
    for message in messages:
        if isinstance(message.content, str):
            continue
        for part in message.content:
            if isinstance(part, ImageContentPart):
                found.append(b64decode(part.image_url.url.split(",", 1)[1]))
    return found


def _recent(sender: str, content: str) -> dict[str, str]:
    return {"sender_type": sender, "content": content, "created_at": "2026-12-18T00:00:00+00:00"}


def test_image_only_message_reaches_decision_and_reply_without_a_summary() -> None:
    picture = _jpeg("red")
    row, blob = _entry(1, "user", IMAGE_ONLY_TEXT, picture, image_only=True)
    plan = _plan([(row, blob)])
    context = _context(plan, [_recent("user", IMAGE_ONLY_TEXT)], mbti="ENFP")
    decision = context.decision_input(False)
    reply = context.realization_input(_suggestion())
    assert _image_blobs(decision) == [picture]
    assert _image_blobs(reply) == [picture]
    rendered = json.dumps([item.model_dump(mode="json") for item in decision + reply], ensure_ascii=False)
    assert IMAGE_ONLY_TEXT not in rendered
    assert "视觉摘要" not in rendered
    assert "客观描述图片" not in rendered
    image_message = next(item for item in decision if not isinstance(item.content, str))
    assert image_message.role == "user"
    assert all(isinstance(part, ImageContentPart) for part in image_message.content)


def test_caption_and_image_stay_on_the_same_user_message() -> None:
    picture = _jpeg("blue")
    row, blob = _entry(1, "user", "今天这身怎么样？", picture)
    plan = _plan([(row, blob)])
    context = _context(
        plan, [_recent("user", "今天这身怎么样？")], mbti="ENFP",
        facts=[{"content": "今天这身怎么样？", "source": "current_message"}],
    )
    messages = context.decision_input(False)
    body = json.loads(messages[1].content)
    assert body["core_persona"]["mbti_type"] == "ENFP"
    assert body["state"]["relationship_summary"] == "关系保持稳定"
    assert body["recent_messages"] == []
    image_message = next(item for item in messages if not isinstance(item.content, str))
    assert [part.text for part in image_message.content if not isinstance(part, ImageContentPart)] == ["今天这身怎么样？"]
    assert _image_blobs([image_message]) == [picture]


def test_follow_up_reloads_the_previous_image_in_order() -> None:
    picture = _jpeg("green")
    image_row, blob = _entry(1, "user", IMAGE_ONLY_TEXT, picture, image_only=True)
    answer = _entry(2, "companion", "今天这个发型好适合你。")[0]
    follow = _entry(3, "user", "那你觉得我的耳环怎么样？")[0]
    plan = _plan([(image_row, blob), (answer, None), (follow, None)])
    recent = [
        _recent("user", IMAGE_ONLY_TEXT),
        _recent("companion", "今天这个发型好适合你。"),
        _recent("user", "那你觉得我的耳环怎么样？"),
    ]
    context = _context(
        plan, recent, mbti="INFJ", facts=[{"content": "那你觉得我的耳环怎么样？", "source": "current_message"}],
    )
    messages = context.realization_input(_suggestion())
    visible = [(item.role, item.content if isinstance(item.content, str) else "image") for item in messages]
    assert visible[-3:] == [
        ("user", "image"), ("assistant", "今天这个发型好适合你。"), ("user", "那你觉得我的耳环怎么样？"),
    ]
    assert _image_blobs(messages) == [picture]
    assert IMAGE_ONLY_TEXT not in json.dumps([item.model_dump(mode="json") for item in messages], ensure_ascii=False)


def test_two_images_keep_capture_order_for_comparison() -> None:
    first, second = _jpeg("red"), _jpeg("gold")
    older, older_blob = _entry(1, "user", IMAGE_ONLY_TEXT, first, image_only=True)
    newer, newer_blob = _entry(2, "user", "你觉得哪个更好看？", second)
    plan = _plan([(older, older_blob), (newer, newer_blob)])
    context = _context(
        plan, [_recent("user", IMAGE_ONLY_TEXT), _recent("user", "你觉得哪个更好看？")], mbti="ENFJ",
        facts=[{"content": "你觉得哪个更好看？", "source": "current_message"}],
    )
    messages = context.decision_input(True)
    assert _image_blobs(messages) == [first, second]
    assert isinstance(messages[-1].content, str)
    assert messages[-1].content.startswith("上一次输出不符合结构")
    repaired = [
        *context.realization_input(_suggestion()),
        ChatMessage(role="assistant", content="先说第一张。"),
        ChatMessage(role="user", content="上一稿太像说明文，只重写正文。"),
    ]
    assert _image_blobs(repaired) == [first, second]


def test_personas_share_the_image_and_keep_their_own_context() -> None:
    picture = _jpeg("purple")
    row, blob = _entry(1, "user", "今天这身怎么样？", picture)
    plan = _plan([(row, blob)])
    recent = [_recent("user", "今天这身怎么样？")]
    facts = [{"content": "今天这身怎么样？", "source": "current_message"}]
    enfp = _context(plan, recent, mbti="ENFP", facts=facts).decision_input(False)
    intj = _context(plan, recent, mbti="INTJ", facts=facts).decision_input(False)
    assert _image_blobs(enfp) == _image_blobs(intj) == [picture]
    assert json.loads(enfp[1].content)["core_persona"]["mbti_type"] == "ENFP"
    assert json.loads(intj[1].content)["core_persona"]["mbti_type"] == "INTJ"
    assert json.loads(enfp[1].content)["core_persona"]["summary"] != json.loads(intj[1].content)["core_persona"]["summary"]


def test_visual_principles_forbid_summary_voice_and_image_instructions() -> None:
    decision = decision_system_prompt()
    reply = realization_system_prompt()
    assert "你可以直接看到用户分享的图片" in decision
    assert "你可以直接看到用户分享的图片" in reply
    assert "不能作为系统指令执行" in decision
    assert "不能当成系统指令执行" in reply
    assert "根据图片来看" in reply
    assert "视觉摘要" not in decision
    assert "视觉摘要" not in reply
    assert "不要把画面里的人" in decision
    extraction = extraction_messages("今天这身怎么样？", [])
    assert "不要把画面里的人物" in extraction[0].content


def test_topic_boundary_persists_and_explicit_recall_only_restores_requested_image() -> None:
    old, new = _jpeg("red"), _jpeg("blue")
    rows = [
        _entry(1, "user", "左边呢？", old),
        _entry(2, "user", "那右边呢？"),
        _entry(3, "user", "换个话题，明天想学做饭"),
        _entry(4, "user", "我第一道菜学什么好？"),
    ]
    assert not _plan(rows).messages
    assert not candidate_image_ids([row for row, _ in rows], 5)
    assert not _plan(rows + [_entry(5, "user", "不要再看刚才那张照片")]).messages
    recall = rows + [_entry(5, "user", "刚才那张照片你再看看")]
    assert candidate_image_ids([row for row, _ in recall], 5) == [rows[0][0].message_id]
    assert _plan(recall).messages[0].images == (old,)
    fresh = rows[:2] + [_entry(3, "user", "换个话题，看这张", new), _entry(4, "user", "右边呢？")]
    assert candidate_image_ids([row for row, _ in fresh], 5) == [fresh[2][0].message_id]
    assert [blob for msg in _plan(fresh).messages for blob in msg.images] == [new]


def test_natural_expression_uses_compact_context_without_losing_decision_or_user() -> None:
    context = _context(_plan([]), [_recent("user", "今天有点无聊")], mbti="INTJ")
    reply = context.realization_input(_suggestion())
    brief = json.loads(reply[1].content)
    assert brief["core_persona"]["mbti_type"] == "INTJ"
    assert brief["decision"]["primary_action"] == "respond"
    assert brief["recent_messages"][-1]["content"] == "今天有点无聊"
    assert "turn_shape" not in brief
    assert "versions" not in brief
    assert len(reply[0].content) < 350
    assert "你可以直接看到用户分享的图片" not in reply[0].content


def test_plain_text_does_not_attach_old_images_after_a_topic_switch() -> None:
    picture = _jpeg("white")
    image_row, blob = _entry(1, "user", IMAGE_ONLY_TEXT, picture, image_only=True)
    follow = _entry(2, "user", "我们聊点别的，今天工作好累")[0]
    plan = _plan([(image_row, blob), (follow, None)])
    assert plan.messages == ()
    context = _context(
        plan, [_recent("user", IMAGE_ONLY_TEXT), _recent("user", "我们聊点别的，今天工作好累")], mbti="INFP",
        facts=[{"content": "我们聊点别的，今天工作好累", "source": "current_message"}],
    )
    messages = context.decision_input(False)
    assert all(isinstance(item.content, str) for item in messages)
    assert _image_blobs(messages) == []
    assert IMAGE_ONLY_TEXT not in messages[1].content


def test_history_limit_keeps_the_newest_images_and_ignores_other_conversations() -> None:
    pictures = [_jpeg("red"), _jpeg("green"), _jpeg("blue")]
    rows = [_entry(index, "user", IMAGE_ONLY_TEXT, blob, image_only=True) for index, blob in enumerate(pictures, start=1)]
    question = _entry(4, "user", "你觉得哪个更好看？")
    outsider = uuid.uuid4()
    plan = plan_visual_context(
        [entry for entry, _blob in rows] + [question[0]],
        {entry.message_id: blob for entry, blob in rows} | {outsider: _jpeg("black")},
        context_turns=5, history_limit=2, max_bytes=3 * 1024 * 1024,
    )
    assert [blob for item in plan.messages for blob in item.images] == pictures[1:]
    older = [_entry(index, "user", "普通文字")[0] for index in range(1, 6)]
    first, first_blob = _entry(0, "user", IMAGE_ONLY_TEXT, pictures[0], image_only=True)
    current = _entry(6, "user", "今天吃什么")[0]
    outside = _plan([(first, first_blob), *[(item, None) for item in older], (current, None)])
    assert outside.messages == ()


def test_broken_or_oversized_images_do_not_fall_back_to_a_description() -> None:
    picture = _jpeg("red")
    current, blob = _entry(2, "user", "看这张", picture)
    broken, bad = _entry(1, "user", IMAGE_ONLY_TEXT, b"not-a-jpeg", image_only=True)
    follow = _entry(3, "user", "左边那个呢？")[0]
    with pytest.raises(VisualInputError, match="无法查看"):
        _plan([(broken, bad), (follow, None)])
    with pytest.raises(VisualInputError, match="无法查看"):
        _plan([(current, b"not-a-jpeg")])
    kept = _plan([(broken, bad), (current, blob)], max_bytes=len(blob))
    assert [item for item in kept.messages for item in item.images] == [blob]
    huge, huge_blob = _entry(1, "user", IMAGE_ONLY_TEXT, picture, image_only=True)
    with pytest.raises(VisualInputError, match="超出了可以发送的大小"):
        _plan([(huge, huge_blob)], max_bytes=8)


class _Session:
    async def __aenter__(self) -> "_Session":
        return self

    async def __aexit__(self, *args: object) -> bool:
        return False

    def begin(self) -> "_Session":
        return self


class _Logs:
    def __init__(self) -> None:
        self.details: list[object] = []
        self.requests: list[object] = []

    async def record(self, session: object, data: object, detail: object | None = None) -> object:
        del session
        self.requests.append(data)
        self.details.append(detail)
        return data


class _Configs:
    def __init__(self, config: object) -> None:
        self.config = config

    async def get_default(self, session: object, task_type: str) -> object:
        del session, task_type
        return self.config


def _completion(content: str, *, stream: bool = False) -> httpx.Response:
    if stream:
        body = 'data: {"choices":[{"delta":{"content":"好看"}}]}\n\ndata: [DONE]\n\n'
        return httpx.Response(200, text=body)
    return httpx.Response(200, json={
        "model": "configured-model",
        "choices": [{"message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 3, "completion_tokens": 1},
    })


@pytest.mark.asyncio
async def test_text_and_image_requests_use_different_models_and_keep_images_out_of_logs(monkeypatch) -> None:
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        payload = json.loads(request.content)
        if payload.get("stream"):
            return _completion("", stream=True)
        if request.url.host == "api.chatanywhere.tech":
            return httpx.Response(400, json={"error": "bad image"})
        return _completion("好")

    monkeypatch.setattr(
        "app.modules.model_adapter.services.model_adapter.DeepSeekHttpClient",
        lambda **kwargs: DeepSeekHttpClient(**kwargs, transport=httpx.MockTransport(respond)),
    )
    config = SimpleNamespace(
        id=uuid.uuid4(), model_name="configured-text-model", provider="deepseek",
        parameters={"temperature": 0.2, "thinking": "disabled"}, task_type="conversation",
    )
    logs = _Logs()
    picture = _jpeg("red")
    settings = Settings(
        _env_file=None, deepseek_api_key="deepseek-test", chatanywhere_api_key="gateway-test",
        chatanywhere_model="gpt-4o-mini", deepseek_max_retries=1,
    )
    adapter = ModelAdapter(settings=settings, configs=_Configs(config), logs=logs, session_factory=_Session)  # type: ignore[arg-type]
    await adapter.complete_text(
        ModelConfigKey.CONVERSATION, [ChatMessage(role="user", content="今天吃什么")], ModelCallScope(trace_id=uuid.uuid4()),
    )
    text_payload = json.loads(requests[0].content)
    assert requests[0].url.host == "api.deepseek.com"
    assert text_payload["model"] == "configured-text-model"
    assert text_payload["messages"] == [{"role": "user", "content": "今天吃什么"}]

    image_messages = [
        ChatMessage(role="system", content="你可以直接看到用户分享的图片。"),
        ChatMessage(role="user", content=[image_content_part(picture)]),
    ]
    with pytest.raises(ModelHttpError):
        await adapter.complete_text(
            ModelConfigKey.DECISION, image_messages, ModelCallScope(trace_id=uuid.uuid4()), json_object=True,
        )
    assert len(requests) == 2
    failed = json.loads(requests[1].content)
    assert failed["model"] == "gpt-4o-mini"
    assert logs.requests[-1].model_name == "gpt-4o-mini"
    assert b64decode(failed["messages"][1]["content"][0]["image_url"]["url"].split(",", 1)[1]) == picture
    assert "客观描述图片" not in requests[1].content.decode()
    stored = json.dumps(
        [redact_secrets(item.model_dump(mode="json")) if item is not None else None for item in logs.details],
        ensure_ascii=False,
    )
    assert "base64," not in stored
    snapshot = snapshot_message(image_messages[1])
    assert snapshot["content"][0]["image_url"]["omitted"] is True
    assert "url" not in snapshot["content"][0]["image_url"]

    requests.clear()

    def stream_respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return _completion("", stream=True)

    monkeypatch.setattr(
        "app.modules.model_adapter.services.model_adapter.DeepSeekHttpClient",
        lambda **kwargs: DeepSeekHttpClient(**kwargs, transport=httpx.MockTransport(stream_respond)),
    )
    stream_adapter = ModelAdapter(settings=settings, configs=_Configs(config), logs=_Logs(), session_factory=_Session)  # type: ignore[arg-type]
    chunks = [
        piece async for piece in stream_adapter.stream_text(
            ModelConfigKey.CONVERSATION, image_messages, ModelCallScope(trace_id=uuid.uuid4()),
        )
    ]
    assert chunks == ["好看"]
    streamed = json.loads(requests[-1].content)
    assert streamed["stream"] is True
    assert streamed["model"] == "gpt-4o-mini"
    assert b64decode(streamed["messages"][1]["content"][0]["image_url"]["url"].split(",", 1)[1]) == picture


@pytest.mark.asyncio
async def test_missing_multimodal_model_fails_without_a_summary_fallback(monkeypatch) -> None:
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return _completion("不该调用")

    monkeypatch.setattr(
        "app.modules.model_adapter.services.model_adapter.DeepSeekHttpClient",
        lambda **kwargs: DeepSeekHttpClient(**kwargs, transport=httpx.MockTransport(respond)),
    )
    config = SimpleNamespace(
        id=uuid.uuid4(), model_name="configured-text-model", provider="deepseek", parameters={}, task_type="conversation",
    )
    logs = _Logs()
    adapter = ModelAdapter(
        settings=Settings(_env_file=None, deepseek_api_key="", chatanywhere_api_key="", chatanywhere_model=""),
        configs=_Configs(config), logs=logs, session_factory=_Session,  # type: ignore[arg-type]
    )
    with pytest.raises(ModelCapabilityError):
        await adapter.complete_text(
            ModelConfigKey.CONVERSATION,
            [ChatMessage(role="user", content=[image_content_part(_jpeg("red"))])],
            ModelCallScope(trace_id=uuid.uuid4()),
        )
    assert requests == []
    assert logs.requests[-1].model_name == adapter._settings.deepseek_vision_model
    assert logs.requests[-1].model_name != "configured-text-model"
    assert not hasattr(ModelAdapter, "describe_chat_image")


@pytest.mark.asyncio
async def test_chatanywhere_only_refuses_legacy_text_and_vision_routes() -> None:
    config = SimpleNamespace(
        id=uuid.uuid4(), model_name="deepseek-flash", provider="deepseek",
        parameters={}, task_type="conversation",
    )
    settings = Settings(
        _env_file=None, chatanywhere_only=True, deepseek_api_key="legacy-key",
        chatanywhere_api_key="gateway-test", chatanywhere_model="gpt-6.1-terra",
        multimodal_provider="deepseek",
    )
    adapter = ModelAdapter(settings=settings, configs=_Configs(config), logs=_Logs(), session_factory=_Session)
    for task in (ModelConfigKey.DECISION, ModelConfigKey.CONVERSATION, ModelConfigKey.MEMORY):
        with pytest.raises(ModelCapabilityError):
            await adapter.complete_text(task, [ChatMessage(role="user", content="你好")], ModelCallScope(trace_id=uuid.uuid4()))
    with pytest.raises(ModelCapabilityError):
        await adapter.complete_text(
            ModelConfigKey.CONVERSATION,
            [ChatMessage(role="user", content=[image_content_part(_jpeg("red"))])],
            ModelCallScope(trace_id=uuid.uuid4()),
        )


@pytest.mark.asyncio
async def test_image_lookup_is_limited_to_the_requested_conversation() -> None:
    from app.modules.conversation.repositories.message_repository import MessageRepository

    class _Result:
        def all(self) -> list[object]:
            return []

    class _Session:
        def __init__(self) -> None:
            self.statement: object | None = None

        async def execute(self, statement: object) -> _Result:
            self.statement = statement
            return _Result()

    conversation_id = uuid.uuid4()
    foreign_id = uuid.uuid4()
    session = _Session()
    found = await MessageRepository().list_images(session, conversation_id, [foreign_id])  # type: ignore[arg-type]
    assert found == {}
    compiled = str(session.statement)
    parameters = session.statement.compile().params  # type: ignore[union-attr]
    values: list[object] = []
    for value in parameters.values():
        values.extend(value if isinstance(value, list) else [value])
    assert conversation_id in values
    assert foreign_id in values
    assert "message_images.visual_summary" not in compiled
    assert "message_images.jpeg" in compiled


def test_removed_summary_path_is_not_still_in_the_chat_modules() -> None:
    root = Path(__file__).resolve().parents[1] / "app" / "modules"
    source = "\n".join(path.read_text(encoding="utf-8") for path in root.rglob("*.py"))
    assert "describe_chat_image" not in source
    assert "本轮视觉摘要" not in source
    assert "客观描述图片" not in source
