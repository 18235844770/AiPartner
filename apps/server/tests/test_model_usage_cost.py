"""用量解析、牌价估算，以及日志失败不挡住文本结果。"""

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.config.settings import Settings
from app.modules.infrastructure.domain.enums import ModelCallStatus, ModelConfigKey, ModelProvider, ModelUsageTask
from app.modules.model_adapter.domain.errors import ModelTimeoutError
from app.modules.model_adapter.domain.messages import ChatMessage
from app.modules.model_adapter.domain.errors import ModelCapabilityError
from app.modules.model_adapter.domain.usage import (
    ProviderUsage,
    estimate_call_cost,
    is_peak_hour,
    parse_provider_usage,
    price_version,
)
from app.modules.model_adapter.services.local_embedder import FastEmbedBackend
from app.modules.model_adapter.services.model_adapter import ModelAdapter, ModelCallScope, call_attempt_offset


class _Session:
    async def __aenter__(self) -> "_Session":
        return self

    async def __aexit__(self, *args: object) -> bool:
        return False

    def begin(self) -> "_Session":
        return self


class _Logs:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.records: list[object] = []

    async def record(self, session: object, data: object, detail: object | None = None) -> object:
        del session, detail
        if self.fail:
            raise RuntimeError("log down")
        self.records.append(data)
        return data


class _Configs:
    def __init__(self, config: object) -> None:
        self.config = config

    async def get_default(self, session: object, task_type: str) -> object:
        del session, task_type
        return self.config


class _Client:
    def __init__(self, results: list[object]) -> None:
        self._results = list(results)

    async def complete(self, payload: dict[str, object], timeout: float) -> dict[str, object]:
        del payload, timeout
        item = self._results.pop(0)
        if isinstance(item, Exception):
            raise item
        assert isinstance(item, dict)
        return item


def test_usage_reads_cache_and_does_not_invent_cache_writes() -> None:
    usage = parse_provider_usage(
        {
            "id": "chatcmpl-1",
            "usage": {
                "prompt_tokens": 100,
                "completion_tokens": 20,
                "prompt_cache_hit_tokens": 80,
                "prompt_cache_miss_tokens": 20,
                "completion_tokens_details": {"reasoning_tokens": 4},
            },
        }
    )
    assert usage.cache_read_tokens == 80
    assert usage.cache_write_tokens is None
    assert usage.cache_miss_tokens == 20
    assert usage.reasoning_tokens == 4
    assert usage.provider_request_id == "chatcmpl-1"


def test_estimate_uses_published_prices_and_does_not_add_reasoning_again() -> None:
    off_peak = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    peak = datetime(2026, 12, 1, 2, 0, tzinfo=UTC)
    holiday = datetime(2026, 2, 16, 2, 0, tzinfo=UTC)
    makeup = datetime(2026, 1, 4, 2, 0, tzinfo=UTC)
    usage = ProviderUsage(input_tokens=7400, output_tokens=800, reasoning_tokens=100)
    assert is_peak_hour(off_peak) is False
    assert is_peak_hour(peak) is True
    assert is_peak_hour(holiday) is False
    assert is_peak_hour(makeup) is True
    pro = estimate_call_cost(
        provider=ModelProvider.DEEPSEEK,
        configured_model_name="deepseek-v4-pro",
        returned_model_name="deepseek-v4-pro",
        at=off_peak,
        usage=usage,
    )
    assert pro.amount == Decimal("0.00646800")
    assert pro.pricing_model_name == "deepseek-v4-pro"
    assert pro.price_version == price_version()
    cached = ProviderUsage(
        input_tokens=7400,
        output_tokens=800,
        cache_read_tokens=5000,
        cache_miss_tokens=2400,
        reasoning_tokens=100,
    )
    cached_cost = estimate_call_cost(
        provider=ModelProvider.DEEPSEEK,
        configured_model_name="deepseek-v4-pro",
        returned_model_name="deepseek-v4-pro",
        at=off_peak,
        usage=cached,
    )
    assert cached_cost.amount == Decimal("0.00327800")
    peak_cost = estimate_call_cost(
        provider=ModelProvider.DEEPSEEK,
        configured_model_name="deepseek-v4-pro",
        returned_model_name="deepseek-v4-pro",
        at=peak,
        usage=usage,
    )
    assert peak_cost.amount == Decimal("0.01293600")
    local = estimate_call_cost(
        provider=ModelProvider.LOCAL,
        configured_model_name="BAAI/bge-m3",
        returned_model_name=None,
        at=peak,
        usage=usage,
    )
    assert local.amount == Decimal("0")
    assert local.price_version == "local-zero"
    unknown = estimate_call_cost(
        provider=ModelProvider.DEEPSEEK,
        configured_model_name="unknown-model",
        returned_model_name=None,
        at=off_peak,
        usage=usage,
    )
    assert unknown.amount is None
    assert unknown.pricing_model_name is None
    flash = estimate_call_cost(
        provider=ModelProvider.DEEPSEEK,
        configured_model_name="deepseek-chat",
        returned_model_name="deepseek-flash",
        at=off_peak,
        usage=ProviderUsage(input_tokens=10, output_tokens=1, cache_read_tokens=6, cache_miss_tokens=4),
    )
    assert flash.pricing_model_name == "deepseek-flash"
    assert flash.price_version == price_version()
    assert flash.amount == Decimal("0.00000122")
    alias_only = estimate_call_cost(
        provider=ModelProvider.DEEPSEEK,
        configured_model_name="deepseek-chat",
        returned_model_name=None,
        at=off_peak,
        usage=usage,
    )
    assert alias_only.amount is None
    mismatched = estimate_call_cost(
        provider=ModelProvider.DEEPSEEK,
        configured_model_name="deepseek-v4-pro",
        returned_model_name="deepseek-chat",
        at=off_peak,
        usage=usage,
    )
    assert mismatched.amount is None


@pytest.mark.asyncio
async def test_each_retry_is_logged_and_a_log_failure_still_returns_text() -> None:
    body = {
        "id": "req-9",
        "model": "deepseek-flash",
        "choices": [{"message": {"role": "assistant", "content": "在"}, "finish_reason": "stop"}],
        "usage": {
            "prompt_tokens": 10,
            "completion_tokens": 1,
            "prompt_cache_hit_tokens": 6,
            "prompt_cache_miss_tokens": 4,
        },
    }
    config = SimpleNamespace(
        id=uuid.uuid4(),
        model_name="deepseek-flash",
        parameters={"temperature": 0.2},
        task_type="conversation",
        provider=ModelProvider.DEEPSEEK,
    )
    logs = _Logs()
    adapter = ModelAdapter(
        client=_Client([ModelTimeoutError("模型调用超时"), body]),  # type: ignore[arg-type]
        settings=Settings(deepseek_api_key="test-key", deepseek_max_retries=1, deepseek_timeout_seconds=1),
        configs=_Configs(config),  # type: ignore[arg-type]
        logs=logs,  # type: ignore[arg-type]
        session_factory=_Session,  # type: ignore[arg-type]
    )
    scope = ModelCallScope(
        trace_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        companion_id=uuid.uuid4(),
        usage_task=ModelUsageTask.CONVERSATION_RESPONSE,
    )
    result = await adapter.complete_text(ModelConfigKey.CONVERSATION, [ChatMessage(role="user", content="在吗")], scope)
    assert result.content == "在"
    assert [item.retry_index for item in logs.records] == [0, 1]
    assert [item.status for item in logs.records] == [ModelCallStatus.TIMEOUT, ModelCallStatus.SUCCESS]
    success = logs.records[1]
    assert success.usage_task == ModelUsageTask.CONVERSATION_RESPONSE
    assert success.cache_read_tokens == 6
    assert success.cache_write_tokens is None
    assert success.provider_request_id == "req-9"
    assert success.user_id == scope.user_id
    assert success.actual_cost is None
    assert success.pricing_model_name == "deepseek-flash"
    assert success.price_version == price_version()
    assert success.estimated_cost is not None
    assert success.estimated_cost > 0

    broken = ModelAdapter(
        client=_Client([body]),  # type: ignore[arg-type]
        settings=Settings(deepseek_api_key="test-key", deepseek_max_retries=0, deepseek_timeout_seconds=1),
        configs=_Configs(config),  # type: ignore[arg-type]
        logs=_Logs(fail=True),  # type: ignore[arg-type]
        session_factory=_Session,  # type: ignore[arg-type]
    )
    again = await broken.complete_text(ModelConfigKey.CONVERSATION, [ChatMessage(role="user", content="在吗")], scope)
    assert again.content == "在"


@pytest.mark.asyncio
async def test_background_attempt_offset_and_returned_model_price_the_call() -> None:
    body = {
        "id": "req-chat",
        "model": "deepseek-flash",
        "choices": [{"message": {"role": "assistant", "content": "在"}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 1, "prompt_cache_hit_tokens": 6, "prompt_cache_miss_tokens": 4},
    }
    config = SimpleNamespace(
        id=uuid.uuid4(),
        model_name="deepseek-chat",
        parameters={},
        task_type="conversation",
        provider=ModelProvider.DEEPSEEK,
    )
    logs = _Logs()
    adapter = ModelAdapter(
        client=_Client([body]),  # type: ignore[arg-type]
        settings=Settings(deepseek_api_key="test-key", deepseek_max_retries=0, deepseek_timeout_seconds=1),
        configs=_Configs(config),  # type: ignore[arg-type]
        logs=logs,  # type: ignore[arg-type]
        session_factory=_Session,  # type: ignore[arg-type]
    )
    token = call_attempt_offset.set(2)
    try:
        await adapter.complete_text(
            ModelConfigKey.CONVERSATION,
            [ChatMessage(role="user", content="在吗")],
            ModelCallScope(trace_id=uuid.uuid4(), usage_task=ModelUsageTask.CONVERSATION_RESPONSE),
        )
    finally:
        call_attempt_offset.reset(token)
    recorded = logs.records[0]
    assert recorded.retry_index == 2
    assert recorded.model_name == "deepseek-chat"
    assert recorded.pricing_model_name == "deepseek-flash"
    assert recorded.actual_cost is None
    expected_cost = Decimal("0.00000244") if is_peak_hour(recorded.created_at) else Decimal("0.00000122")
    assert recorded.estimated_cost == expected_cost
    assert recorded.cache_write_tokens is None


@pytest.mark.asyncio
async def test_local_embedder_rejects_an_unknown_model_before_loading() -> None:
    with pytest.raises(ModelCapabilityError, match="unknown-embed"):
        await FastEmbedBackend().embed("unknown-embed", ["一段记忆"])
