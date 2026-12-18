"""开发环境的对照实验入口。不挂到生产模型配置上。"""

from pathlib import Path

from fastapi import APIRouter, HTTPException

from app.config.settings import SERVER_ROOT, get_settings
from app.modules.model_adapter.services.deepseek_client import DeepSeekHttpClient
from app.modules.model_adapter.services.model_adapter import CHATANYWHERE_BASE_URL
from app.modules.model_bench.api.schemas import BenchRunRequest, BenchRunResponse
from app.modules.model_bench.services.bench_service import BenchService, BenchTransport

router = APIRouter(prefix="/experiments/model-bench", tags=["model-bench"])


class _ChatAnywhereTransport:
    def __init__(self) -> None:
        settings = get_settings()
        self._client = DeepSeekHttpClient(base_url=CHATANYWHERE_BASE_URL, api_key=settings.chatanywhere_api_key.get_secret_value())
        self._timeout = settings.deepseek_timeout_seconds

    async def complete(
        self,
        *,
        provider: str,
        model_name: str,
        payload: dict[str, object],
    ) -> tuple[str, int | None, int | None]:
        if provider != "chatanywhere" or model_name.lower().startswith("deepseek"):
            raise ValueError(f"这个实验入口还不能调用 {provider}")
        if not get_settings().chatanywhere_api_key.get_secret_value():
            raise ValueError("没有配置实验用的 API Key")
        body = await self._client.complete(payload, self._timeout)
        choices = body.get("choices")
        text = ""
        if isinstance(choices, list) and choices:
            message = choices[0].get("message") if isinstance(choices[0], dict) else None
            if isinstance(message, dict) and isinstance(message.get("content"), str):
                text = message["content"]
        usage = body.get("usage") if isinstance(body.get("usage"), dict) else {}
        input_tokens = usage.get("prompt_tokens") if isinstance(usage, dict) else None
        output_tokens = usage.get("completion_tokens") if isinstance(usage, dict) else None
        return text, input_tokens if isinstance(input_tokens, int) else None, output_tokens if isinstance(output_tokens, int) else None


def bench_directory() -> Path:
    return SERVER_ROOT / "data" / "model_bench"


def build_bench_service(transport: BenchTransport | None = None) -> BenchService:
    return BenchService(transport or _ChatAnywhereTransport(), bench_directory())


@router.post("/runs", response_model=BenchRunResponse, status_code=201)
async def run_bench(body: BenchRunRequest) -> BenchRunResponse:
    _require_development()
    try:
        calls = await build_bench_service().run(
            provider=body.provider,
            model_name=body.model_name,
            case_ids=body.case_ids,
            repeats=body.repeats,
            temperature=body.temperature,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return BenchRunResponse(suite_id=calls[0].suite_id, calls=len(calls), blind_label=calls[0].blind_label)


@router.get("/runs/{suite_id}")
async def read_bench(suite_id: str, reveal: bool = False) -> dict[str, object]:
    _require_development()
    try:
        return build_bench_service().report(suite_id, reveal=reveal)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="实验记录不存在") from exc


def _require_development() -> None:
    if get_settings().app_env.lower() != "development":
        raise HTTPException(status_code=404, detail="实验入口未开放")
