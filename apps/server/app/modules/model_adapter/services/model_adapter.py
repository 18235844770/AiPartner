import logging
import time
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TypeVar

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config.settings import Settings, get_settings
from app.modules.infrastructure.api.schemas import RecordModelCallRequest
from app.modules.infrastructure.domain.enums import CONFIG_TASK_TYPES, ModelCallStatus, ModelConfigKey, ModelProvider, ModelUsageTask
from app.modules.infrastructure.repositories.infrastructure_repository import ModelConfigRepository
from app.modules.infrastructure.services.model_call_log_service import CallDetail, ModelCallLogService
from app.modules.model_adapter.domain.embedding import EMBEDDING_DIMENSIONS, LOCAL_EMBEDDING_MODEL, EmbeddingResult, TextEmbedder
from app.modules.model_adapter.domain.errors import (
    ModelAdapterError,
    ModelCapabilityError,
    ModelHttpError,
    ModelOutputError,
    ModelTimeoutError,
)
from app.modules.model_adapter.domain.messages import (
    ChatMessage,
    TextCompletion,
    build_chat_payload,
    image_payload_stats,
    messages_have_images,
    plain_text,
    snapshot_message,
)
from app.modules.model_adapter.domain.usage import ProviderUsage, estimate_call_cost, parse_provider_usage
from app.modules.model_adapter.services.deepseek_client import DeepSeekHttpClient
from app.shared.database.session import get_session_factory
from app.shared.exceptions.errors import NotFoundError

logger = logging.getLogger(__name__)
# 后台任务第几次执行。同一次执行里的 HTTP 重试再往上加。
call_attempt_offset: ContextVar[int] = ContextVar("model_call_attempt_offset", default=0)

T = TypeVar("T", bound=BaseModel)
_RETRYABLE_HTTP = {429, 500, 502, 503, 504}
_CHAT_TASKS = {ModelConfigKey.CONVERSATION, ModelConfigKey.DECISION, ModelConfigKey.MEMORY}
CHATANYWHERE_BASE_URL = "https://api.chatanywhere.tech/v1"


class ModelCallScope(BaseModel):
    trace_id: uuid.UUID
    user_id: uuid.UUID | None = None
    companion_id: uuid.UUID | None = None
    conversation_id: uuid.UUID | None = None
    dialogue_decision_id: uuid.UUID | None = None
    background_task_id: uuid.UUID | None = None
    embedding_query: bool = False
    usage_task: ModelUsageTask | None = None
    context_versions: dict[str, str] = Field(default_factory=dict)


@dataclass
class _Attempt:
    messages: list[ChatMessage]
    payload: dict[str, object]
    response: dict[str, object] | None = None
    text: str | None = None
    returned_model: str | None = None


def _intended_vision_target(settings: object) -> tuple[str | None, ModelProvider | None]:
    """失败发生在真正发出请求之前时，日志记录原本会选择的多模态模型。"""
    explicit_model = str(getattr(settings, "multimodal_model", "")).strip()
    explicit_provider = str(getattr(settings, "multimodal_provider", "")).strip().lower()
    chatanywhere_model = str(getattr(settings, "chatanywhere_model", "")).strip()
    if getattr(settings, "chatanywhere_only", False) or str(getattr(settings, "app_env", "")).lower() == "production":
        return (explicit_model or chatanywhere_model or None), ModelProvider.CHATANYWHERE
    deepseek_vision_model = str(getattr(settings, "deepseek_vision_model", "")).strip()
    chatanywhere_key = getattr(settings, "chatanywhere_api_key", None)
    chatanywhere_secret = ""
    if chatanywhere_key is not None and hasattr(chatanywhere_key, "get_secret_value"):
        chatanywhere_secret = str(chatanywhere_key.get_secret_value()).strip()
    if explicit_provider not in {"", "chatanywhere", "deepseek"}:
        return explicit_model or None, None
    if explicit_provider == "deepseek":
        return (explicit_model or deepseek_vision_model or None), ModelProvider.DEEPSEEK
    prefers_chatanywhere = (
        explicit_provider == "chatanywhere"
        or bool(chatanywhere_model)
        or bool(explicit_model and chatanywhere_secret)
    )
    if prefers_chatanywhere:
        return (explicit_model or chatanywhere_model or None), ModelProvider.CHATANYWHERE
    return (explicit_model or deepseek_vision_model or None), ModelProvider.DEEPSEEK


class ModelAdapter:
    def __init__(
        self,
        client: DeepSeekHttpClient | None = None,
        settings: Settings | None = None,
        configs: ModelConfigRepository | None = None,
        logs: ModelCallLogService | None = None,
        session_factory: Callable[[], AbstractAsyncContextManager[AsyncSession]] | None = None,
        embedder: TextEmbedder | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._client = client or DeepSeekHttpClient(
            base_url=self._settings.deepseek_base_url,
            api_key=self._settings.deepseek_api_key,
        )
        self._chatanywhere_client = DeepSeekHttpClient(
            base_url=CHATANYWHERE_BASE_URL,
            api_key=self._settings.chatanywhere_api_key.get_secret_value(),
        )
        self._configs = configs or ModelConfigRepository()
        self._logs = logs or ModelCallLogService()
        self._session_factory = session_factory or get_session_factory()
        self._embedder = embedder

    async def complete_text(
        self,
        task: ModelConfigKey,
        messages: list[ChatMessage],
        scope: ModelCallScope,
        *,
        json_object: bool = False,
    ) -> TextCompletion:
        self._require_chat_task(task)
        client, config, model_name, provider, parameters = await self._prepare_chat(task, messages, scope)
        payload = build_chat_payload(
            model_name,
            messages,
            parameters,
            json_object=json_object,
            stream=False,
        )
        body = await self._complete_with_retry(
            client, messages, payload, config, task, scope, called_model=model_name, called_provider=provider,
        )
        content, finish_reason, usage = _read_completion(body)
        return TextCompletion(
            content=content,
            model_name=str(body.get("model") or model_name),
            finish_reason=finish_reason,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
        )

    async def complete_structured(
        self,
        task: ModelConfigKey,
        messages: list[ChatMessage],
        result_type: type[T],
        scope: ModelCallScope,
    ) -> T:
        completion = await self.complete_text(task, messages, scope, json_object=True)
        try:
            return result_type.model_validate_json(completion.content)
        except ValidationError as exc:
            fields = ", ".join(_invalid_locations(exc))
            detail = f"模型输出不符合结构: {fields}" if fields else "模型输出不符合结构"
            raise ModelOutputError(detail) from exc

    async def stream_text(
        self,
        task: ModelConfigKey,
        messages: list[ChatMessage],
        scope: ModelCallScope,
    ) -> AsyncIterator[str]:
        self._require_chat_task(task)
        client, config, model_name, provider, parameters = await self._prepare_chat(task, messages, scope)
        payload = build_chat_payload(
            model_name, messages, parameters, json_object=False, stream=True,
        )
        started = time.perf_counter()
        created_at = datetime.now(UTC)
        observed = ProviderUsage()
        produced = False
        pieces: list[str] = []
        returned_model: str | None = None
        called_model = model_name
        attempt = _Attempt(messages=messages, payload=payload)
        try:
            async for chunk in client.stream(payload, self._settings.deepseek_timeout_seconds):
                chunk_model = chunk.get("model")
                if isinstance(chunk_model, str) and chunk_model.strip():
                    returned_model = chunk_model.strip()
                observed = _merge_stream_usage(observed, chunk)
                piece = _stream_piece(chunk)
                if piece:
                    produced = True
                    pieces.append(piece)
                    yield piece
        except GeneratorExit:
            attempt.text = "".join(pieces)
            attempt.returned_model = returned_model
            await self._log(
                config,
                task,
                scope,
                status=ModelCallStatus.CANCELLED,
                latency_ms=_latency(started),
                error_code="cancelled",
                error_message="调用已取消",
                created_at=created_at,
                usage=observed,
                attempt=attempt,
                called_model=called_model,
                called_provider=provider,
            )
            raise
        except (ModelTimeoutError, ModelHttpError, ModelAdapterError) as exc:
            attempt.text = "".join(pieces)
            attempt.returned_model = returned_model
            await self._log_exception(
                config, task, scope, exc, started, created_at, attempt,
                called_model=called_model, called_provider=provider,
            )
            raise
        attempt.text = "".join(pieces)
        attempt.returned_model = returned_model
        if not produced:
            await self._log(
                config,
                task,
                scope,
                status=ModelCallStatus.FAILED,
                latency_ms=_latency(started),
                error_code="empty_content",
                error_message="模型没有返回文本",
                created_at=created_at,
                usage=observed,
                attempt=attempt,
                called_model=called_model,
                called_provider=provider,
            )
            raise ModelOutputError("模型没有返回文本")
        await self._log(
            config,
            task,
            scope,
            status=ModelCallStatus.SUCCESS,
            latency_ms=_latency(started),
            created_at=created_at,
            usage=observed,
            attempt=attempt,
            called_model=called_model,
            called_provider=provider,
        )

    async def embed(self, task: ModelConfigKey, texts: list[str], scope: ModelCallScope) -> EmbeddingResult:
        if task != ModelConfigKey.EMBEDDING:
            raise ModelCapabilityError("这个任务不生成向量")
        cleaned = [text.strip() for text in texts]
        if not cleaned or any(not text for text in cleaned):
            raise ModelOutputError("没有可向量化的文本")
        config = await self._load_config(task)
        provider = _provider(config)
        model_name = str(_config_attr(config, "model_name"))
        embedding_attempt = _Attempt(
            messages=[ChatMessage(role="user", content=text) for text in cleaned],
            payload={"model": model_name, "input_count": len(cleaned)},
            returned_model=model_name,
        )
        started = time.perf_counter()
        created_at = datetime.now(UTC)
        if provider != ModelProvider.LOCAL:
            await self._log(
                config,
                task,
                scope,
                status=ModelCallStatus.FAILED,
                latency_ms=_latency(started),
                error_code="model_capability",
                error_message="Embedding 使用本地模型，不能调用 DeepSeek",
                created_at=created_at,
                attempt=embedding_attempt,
            )
            raise ModelCapabilityError("Embedding 使用本地模型，不能调用 DeepSeek")
        if len(model_name) > 64:
            await self._log(
                config,
                task,
                scope,
                status=ModelCallStatus.FAILED,
                latency_ms=_latency(started),
                error_code="model_capability",
                error_message="Embedding 模型名称过长",
                created_at=created_at,
                attempt=embedding_attempt,
            )
            raise ModelCapabilityError("Embedding 模型名称过长")
        backend = self._embedder or _default_embedder()
        inputs = cleaned
        if model_name == LOCAL_EMBEDDING_MODEL and scope.embedding_query:
            inputs = [f"Instruct: Retrieve memories relevant to this conversation.\nQuery:{text}" for text in cleaned]
        try:
            vectors = await backend.embed(model_name, inputs)
        except ModelAdapterError as exc:
            await self._log_exception(config, task, scope, exc, started, created_at, embedding_attempt)
            raise
        if len(vectors) != len(cleaned) or any(len(vector) != EMBEDDING_DIMENSIONS for vector in vectors):
            embedding_attempt.response = {"vector_count": len(vectors), "error": "invalid_dimensions"}
            await self._log(
                config,
                task,
                scope,
                status=ModelCallStatus.FAILED,
                latency_ms=_latency(started),
                error_code="invalid_embedding",
                error_message="向量维度不正确",
                created_at=created_at,
                attempt=embedding_attempt,
            )
            raise ModelOutputError("向量维度不正确")
        embedding_attempt.response = {"vector_count": len(vectors), "dimensions": EMBEDDING_DIMENSIONS}
        await self._log(
            config,
            task,
            scope,
            status=ModelCallStatus.SUCCESS,
            latency_ms=_latency(started),
            created_at=created_at,
            attempt=embedding_attempt,
        )
        return EmbeddingResult(model_name=model_name, vectors=vectors)

    async def _complete_with_retry(
        self,
        client: DeepSeekHttpClient,
        messages: list[ChatMessage],
        payload: dict[str, object],
        config: object,
        task: ModelConfigKey,
        scope: ModelCallScope,
        *,
        called_model: str,
        called_provider: ModelProvider,
    ) -> dict[str, object]:
        attempts = self._settings.deepseek_max_retries + 1
        last_error: ModelAdapterError | None = None
        for attempt_index in range(attempts):
            started = time.perf_counter()
            created_at = datetime.now(UTC)
            captured = _Attempt(messages=messages, payload=payload)
            try:
                body = await client.complete(payload, self._settings.deepseek_timeout_seconds)
            except (ModelTimeoutError, ModelHttpError) as exc:
                retryable = isinstance(exc, ModelTimeoutError) or (
                    isinstance(exc, ModelHttpError) and exc.http_status in _RETRYABLE_HTTP
                )
                await self._log_exception(
                    config, task, scope, exc, started, created_at, captured, retry_index=attempt_index,
                    called_model=called_model, called_provider=called_provider,
                )
                last_error = exc
                if retryable and attempt_index < attempts - 1:
                    continue
                raise
            content, _, usage = _read_completion(body)
            returned = body.get("model")
            captured.response = body
            captured.text = content
            captured.returned_model = returned.strip() if isinstance(returned, str) else None
            if not content.strip():
                await self._log(
                    config,
                    task,
                    scope,
                    status=ModelCallStatus.FAILED,
                    latency_ms=_latency(started),
                    error_code="empty_content",
                    error_message="模型没有返回文本",
                    created_at=created_at,
                    usage=usage,
                    retry_index=attempt_index,
                    attempt=captured,
                    called_model=called_model,
                    called_provider=called_provider,
                )
                raise ModelOutputError("模型没有返回文本")
            await self._log(
                config,
                task,
                scope,
                status=ModelCallStatus.SUCCESS,
                latency_ms=_latency(started),
                created_at=created_at,
                usage=usage,
                retry_index=attempt_index,
                attempt=captured,
                called_model=called_model,
                called_provider=called_provider,
            )
            return body
        if last_error is not None:
            raise last_error
        raise ModelAdapterError("模型服务不可用")

    def _require_chat_task(self, task: ModelConfigKey) -> None:
        if task not in _CHAT_TASKS:
            raise ModelCapabilityError("这个任务不使用文本生成")

    async def _prepare_chat(
        self,
        task: ModelConfigKey,
        messages: list[ChatMessage],
        scope: ModelCallScope,
    ) -> tuple[DeepSeekHttpClient, object, str, ModelProvider, dict[str, object]]:
        self._require_chat_task(task)
        config = await self._load_config(task)
        if not messages_have_images(messages):
            provider = _provider(config)
            return (
                self._chat_client(config, task),
                config,
                str(_config_attr(config, "model_name")),
                provider,
                _chat_parameters(config),
            )
        try:
            client, provider, model_name = self._vision_route()
        except ModelAdapterError as exc:
            intended_model, intended_provider = _intended_vision_target(self._settings)
            await self._log(
                config,
                task,
                scope,
                status=ModelCallStatus.FAILED,
                latency_ms=0,
                error_code=exc.code,
                error_message=exc.message,
                attempt=_Attempt(messages=messages, payload={"images": image_payload_stats(messages)[0]}),
                called_model=intended_model,
                called_provider=intended_provider,
            )
            raise
        return client, config, model_name, provider, _vision_parameters(config, provider)

    def _vision_route(self) -> tuple[DeepSeekHttpClient, ModelProvider, str]:
        settings = self._settings
        explicit_model = settings.multimodal_model.strip()
        explicit_provider = settings.multimodal_provider.strip().lower()
        chatanywhere_model = settings.chatanywhere_model.strip()
        chatanywhere_key = settings.chatanywhere_api_key.get_secret_value().strip()
        deepseek_key = settings.deepseek_api_key.strip()
        if self._settings.chatanywhere_only or self._settings.app_env.lower() == "production":
            if explicit_provider not in {"", "chatanywhere"} or not chatanywhere_key:
                raise ModelCapabilityError("需要 ChatAnywhere 多模态配置")
            model_name = explicit_model or chatanywhere_model
            if not model_name or model_name.lower().startswith("deepseek"):
                raise ModelCapabilityError("未配置可用的 ChatAnywhere 多模态模型")
            return self._chatanywhere_client, ModelProvider.CHATANYWHERE, model_name
        if explicit_provider not in {"", "chatanywhere", "deepseek"}:
            raise ModelCapabilityError("未配置可用的多模态模型")
        if explicit_provider == "chatanywhere":
            use_chatanywhere = True
        elif explicit_provider == "deepseek":
            use_chatanywhere = False
        elif chatanywhere_model or (explicit_model and chatanywhere_key):
            if not chatanywhere_key:
                raise ModelCapabilityError("未配置可用的多模态模型")
            use_chatanywhere = True
        else:
            use_chatanywhere = False
        if use_chatanywhere:
            model_name = explicit_model or chatanywhere_model
            if not model_name or not chatanywhere_key:
                raise ModelCapabilityError("未配置可用的多模态模型")
            return self._chatanywhere_client, ModelProvider.CHATANYWHERE, model_name
        model_name = explicit_model or settings.deepseek_vision_model.strip()
        if not model_name or not deepseek_key:
            raise ModelCapabilityError("未配置可用的多模态模型")
        return self._client, ModelProvider.DEEPSEEK, model_name

    def _chat_client(self, config: object, task: ModelConfigKey) -> DeepSeekHttpClient:
        provider = _provider(config)
        if (self._settings.chatanywhere_only or self._settings.app_env.lower() == "production") and (
            provider != ModelProvider.CHATANYWHERE or str(_config_attr(config, "model_name")).lower().startswith("deepseek")
        ):
            raise ModelCapabilityError("对话任务仅使用已配置的 ChatAnywhere 模型")
        if provider == ModelProvider.CHATANYWHERE and task in _CHAT_TASKS:
            if not self._settings.chatanywhere_api_key.get_secret_value().strip():
                raise ModelAdapterError("未配置 ChatAnywhere API Key")
            return self._chatanywhere_client
        if provider == ModelProvider.DEEPSEEK:
            if not self._settings.deepseek_api_key.strip():
                raise ModelAdapterError("未配置 DeepSeek API Key")
            return self._client
        raise ModelCapabilityError("该模型任务不支持指定的供应商")

    async def _load_config(self, task: ModelConfigKey) -> object:
        async with self._session_factory() as session:
            async with session.begin():
                config = await self._configs.get_default(session, CONFIG_TASK_TYPES[task].value)
        if config is None:
            raise NotFoundError("模型配置不存在")
        return config

    async def _log_exception(
        self,
        config: object,
        task: ModelConfigKey,
        scope: ModelCallScope,
        exc: ModelAdapterError,
        started: float,
        created_at: datetime,
        attempt: _Attempt | None = None,
        retry_index: int = 0,
        called_model: str | None = None,
        called_provider: ModelProvider | None = None,
    ) -> None:
        if isinstance(exc, ModelTimeoutError):
            status = ModelCallStatus.TIMEOUT
            error_code = "timeout"
            error_message = "模型调用超时"
        elif isinstance(exc, ModelHttpError):
            status = ModelCallStatus.FAILED
            error_code = f"http_{exc.http_status}"
            error_message = "模型服务不可用"
        else:
            status = ModelCallStatus.FAILED
            error_code = exc.code
            error_message = exc.message
        await self._log(
            config,
            task,
            scope,
            status=status,
            latency_ms=_latency(started),
            error_code=error_code,
            error_message=error_message,
            created_at=created_at,
            retry_index=retry_index,
            attempt=attempt,
            called_model=called_model,
            called_provider=called_provider,
        )

    async def _log(
        self,
        config: object,
        task: ModelConfigKey,
        scope: ModelCallScope,
        *,
        status: ModelCallStatus,
        latency_ms: int,
        created_at: datetime | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        usage: ProviderUsage | None = None,
        retry_index: int = 0,
        attempt: _Attempt | None = None,
        called_model: str | None = None,
        called_provider: ModelProvider | None = None,
    ) -> None:
        started_at = created_at or datetime.now(UTC)
        completed_at = datetime.now(UTC)
        if completed_at < started_at:
            completed_at = started_at
        observed = usage or ProviderUsage()
        provider = called_provider or _provider(config)
        model_name = called_model or str(_config_attr(config, "model_name"))
        returned_name = None if attempt is None else attempt.returned_model
        estimate = estimate_call_cost(
            provider=provider,
            configured_model_name=model_name,
            returned_model_name=returned_name,
            at=started_at,
            usage=observed,
        )
        try:
            request = RecordModelCallRequest(
                user_id=scope.user_id,
                companion_id=scope.companion_id,
                conversation_id=scope.conversation_id,
                dialogue_decision_id=scope.dialogue_decision_id,
                background_task_id=scope.background_task_id,
                config_id=_uuid_attr(config, "id"),
                trace_id=scope.trace_id,
                task_type=CONFIG_TASK_TYPES[task],
                usage_task=scope.usage_task,
                provider=provider,
                model_name=model_name,
                status=status,
                latency_ms=latency_ms,
                input_tokens=observed.input_tokens,
                output_tokens=observed.output_tokens,
                cache_read_tokens=observed.cache_read_tokens,
                cache_write_tokens=observed.cache_write_tokens,
                reasoning_tokens=observed.reasoning_tokens,
                estimated_cost=estimate.amount,
                actual_cost=None,
                pricing_model_name=estimate.pricing_model_name,
                price_version=estimate.price_version,
                provider_request_id=observed.provider_request_id,
                retry_index=call_attempt_offset.get() + retry_index,
                error_code=error_code,
                error_message=error_message,
                created_at=started_at,
                completed_at=completed_at,
            )
            async with self._session_factory() as session:
                await self._logs.record(session, request, _call_detail(attempt, scope))
        except Exception:
            logger.exception("model call log failed task=%s status=%s", task.value, status.value)
            return
        image_count, image_bytes = image_payload_stats(attempt.messages) if attempt is not None else (0, 0)
        logger.info(
            "model call task=%s usage=%s status=%s latency_ms=%s retry=%s images=%s image_bytes=%s",
            task.value,
            None if scope.usage_task is None else scope.usage_task.value,
            status.value,
            latency_ms,
            retry_index,
            image_count,
            image_bytes,
        )


def _call_detail(attempt: _Attempt | None, scope: ModelCallScope) -> CallDetail | None:
    if attempt is None:
        return None
    parameters = {key: value for key, value in attempt.payload.items() if key != "messages"}
    messages = [snapshot_message(item) for item in attempt.messages]
    prompt = "\n\n".join(plain_text(item) for item in attempt.messages if item.role == "system")
    response: dict[str, object]
    if attempt.response is not None:
        response = dict(attempt.response)
        if attempt.text:
            response["content"] = attempt.text
    elif attempt.text is not None:
        response = {"content": attempt.text}
    else:
        response = {}
    returned = attempt.returned_model
    return CallDetail(
        returned_model_name=returned,
        parameters=parameters,
        prompt_snapshot=prompt or None,
        messages_snapshot=messages,
        response_snapshot=response or None,
        context_versions=dict(scope.context_versions),
    )


def _read_completion(body: dict[str, object]) -> tuple[str, str | None, ProviderUsage]:
    usage = parse_provider_usage(body)
    choices = body.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        return "", None, usage
    message = choices[0].get("message")
    content = ""
    if isinstance(message, dict) and isinstance(message.get("content"), str):
        content = message["content"]
    finish_reason = choices[0].get("finish_reason")
    reason = finish_reason if isinstance(finish_reason, str) else None
    return content, reason, usage


def _merge_stream_usage(current: ProviderUsage, chunk: dict[str, object]) -> ProviderUsage:
    request_id = chunk.get("id")
    identifier = request_id.strip()[:128] if isinstance(request_id, str) and request_id.strip() else current.provider_request_id
    usage = chunk.get("usage")
    if not isinstance(usage, dict):
        if identifier == current.provider_request_id:
            return current
        return ProviderUsage(
            input_tokens=current.input_tokens,
            output_tokens=current.output_tokens,
            cache_read_tokens=current.cache_read_tokens,
            cache_write_tokens=current.cache_write_tokens,
            cache_miss_tokens=current.cache_miss_tokens,
            reasoning_tokens=current.reasoning_tokens,
            provider_request_id=identifier,
        )
    parsed = parse_provider_usage({"id": identifier, "usage": usage})
    return parsed


def _stream_piece(chunk: dict[str, object]) -> str:
    choices = chunk.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        return ""
    delta = choices[0].get("delta")
    if not isinstance(delta, dict):
        return ""
    content = delta.get("content")
    return content if isinstance(content, str) else ""


def _invalid_locations(exc: ValidationError) -> list[str]:
    locations: list[str] = []
    for err in exc.errors()[:6]:
        loc = err.get("loc", ())
        path = ".".join(str(part) for part in loc) if isinstance(loc, tuple) else ""
        kind = str(err.get("type", "invalid"))
        locations.append(f"{path or 'root'}:{kind}")
    return locations


def _latency(started: float) -> int:
    return max(0, int((time.perf_counter() - started) * 1000))


def _config_attr(config: object, name: str) -> object:
    return getattr(config, name)


def _uuid_attr(config: object, name: str) -> uuid.UUID | None:
    value = getattr(config, name, None)
    return value if isinstance(value, uuid.UUID) else None


def _vision_parameters(config: object, provider: ModelProvider) -> dict[str, object]:
    parameters = dict(getattr(config, "parameters", {}) or {})
    if provider == ModelProvider.CHATANYWHERE:
        parameters.pop("thinking", None)
    return parameters


def _chat_parameters(config: object) -> dict[str, object]:
    parameters = dict(getattr(config, "parameters", {}) or {})
    if _provider(config) == ModelProvider.CHATANYWHERE:
        parameters.pop("thinking", None)
    return parameters


def _provider(config: object) -> ModelProvider:
    raw = getattr(config, "provider", ModelProvider.DEEPSEEK.value)
    if isinstance(raw, ModelProvider):
        return raw
    return ModelProvider(str(raw))


def _default_embedder() -> TextEmbedder:
    from app.modules.model_adapter.services.local_embedder import FastEmbedBackend

    return FastEmbedBackend()
