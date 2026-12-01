"""独立实验执行。请求里的供应商和型号不写回生产模型配置。"""

import json
import time
from pathlib import Path
from typing import Protocol

from app.modules.model_adapter.domain.messages import ChatMessage, build_chat_payload
from app.modules.model_bench.domain.cases import BenchCase, cases_by_id
from app.modules.model_bench.domain.report import BenchCall, blind_label, export_report, new_suite_id


class BenchTransport(Protocol):
    async def complete(
        self,
        *,
        provider: str,
        model_name: str,
        payload: dict[str, object],
    ) -> tuple[str, int | None, int | None]: ...


class RecordingTransport:
    """测试用。不访问网络，也不读取生产路由。"""

    def __init__(self, text: str = "收到") -> None:
        self.text = text
        self.payloads: list[dict[str, object]] = []

    async def complete(
        self,
        *,
        provider: str,
        model_name: str,
        payload: dict[str, object],
    ) -> tuple[str, int | None, int | None]:
        del provider, model_name
        self.payloads.append(payload)
        return self.text, 12, 3


class BenchService:
    def __init__(self, transport: BenchTransport, directory: Path) -> None:
        self._transport = transport
        self._directory = directory

    async def run(
        self,
        *,
        provider: str,
        model_name: str,
        case_ids: list[str] | None = None,
        repeats: int = 1,
        temperature: float = 0.0,
    ) -> list[BenchCall]:
        if repeats < 1 or repeats > 5:
            raise ValueError("重复次数必须在 1 到 5 之间")
        suite_id = new_suite_id()
        label = blind_label(suite_id, provider, model_name)
        calls: list[BenchCall] = []
        for case in cases_by_id(case_ids):
            for repeat_index in range(repeats):
                calls.append(
                    await self._one(
                        suite_id=suite_id,
                        label=label,
                        provider=provider,
                        model_name=model_name,
                        case=case,
                        repeat_index=repeat_index,
                        temperature=temperature,
                    )
                )
        self._write(suite_id, calls)
        return calls

    def report(self, suite_id: str, *, reveal: bool) -> dict[str, object]:
        path = self._directory / f"{suite_id}.json"
        raw = json.loads(path.read_text(encoding="utf-8"))
        calls = [BenchCall(**item) for item in raw]
        return export_report(calls, reveal=reveal)

    async def _one(
        self,
        *,
        suite_id: str,
        label: str,
        provider: str,
        model_name: str,
        case: BenchCase,
        repeat_index: int,
        temperature: float,
    ) -> BenchCall:
        messages = [ChatMessage(role=item.role, content=item.content) for item in case.messages]  # type: ignore[arg-type]
        payload = build_chat_payload(
            model_name,
            messages,
            {"temperature": temperature},
            json_object=False,
            stream=False,
        )
        started = time.perf_counter()
        status = "success"
        error: str | None = None
        text = ""
        input_tokens: int | None = None
        output_tokens: int | None = None
        try:
            text, input_tokens, output_tokens = await self._transport.complete(
                provider=provider,
                model_name=model_name,
                payload=payload,
            )
        except Exception as exc:
            status = "failed"
            error = str(exc)
        return BenchCall(
            suite_id=suite_id,
            case_id=case.case_id,
            repeat_index=repeat_index,
            blind_label=label,
            provider=provider,
            model_name=model_name,
            request=payload,
            response_text=text,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            latency_ms=int((time.perf_counter() - started) * 1000),
            status=status,
            error=error,
        )

    def _write(self, suite_id: str, calls: list[BenchCall]) -> None:
        self._directory.mkdir(parents=True, exist_ok=True)
        payload = [
            {
                "suite_id": item.suite_id,
                "case_id": item.case_id,
                "repeat_index": item.repeat_index,
                "blind_label": item.blind_label,
                "provider": item.provider,
                "model_name": item.model_name,
                "request": item.request,
                "response_text": item.response_text,
                "input_tokens": item.input_tokens,
                "output_tokens": item.output_tokens,
                "latency_ms": item.latency_ms,
                "status": item.status,
                "error": item.error,
            }
            for item in calls
        ]
        (self._directory / f"{suite_id}.json").write_text(
            json.dumps(payload, ensure_ascii=False),
            encoding="utf-8",
        )
