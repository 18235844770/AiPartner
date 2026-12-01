from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import create_app
from app.modules.model_bench.domain.report import blind_label, export_report
from app.modules.model_bench.services.bench_service import BenchService, RecordingTransport


@pytest.mark.asyncio
async def test_bench_repeats_a_fixed_case_and_hides_the_provider(tmp_path: Path) -> None:
    transport = RecordingTransport("好，你先安静一会儿。")
    service = BenchService(transport, tmp_path)
    calls = await service.run(
        provider="example-provider",
        model_name="example-model",
        case_ids=["quiet-for-a-while"],
        repeats=2,
    )
    assert len(calls) == 2
    assert calls[0].repeat_index == 0
    assert calls[1].repeat_index == 1
    assert calls[0].blind_label == calls[1].blind_label
    assert calls[0].blind_label == blind_label(calls[0].suite_id, "example-provider", "example-model")
    assert transport.payloads[0]["model"] == "example-model"
    blinded = export_report(calls, reveal=False)
    assert "example-provider" not in str(blinded)
    revealed = service.report(calls[0].suite_id, reveal=True)
    assert revealed["rows"][0]["provider"] == "example-provider"
    assert revealed["rows"][0]["request"]["messages"][1]["content"] == "我想自己安静一会儿"


@pytest.mark.asyncio
async def test_bench_route_is_separate_from_production_configs() -> None:
    app = create_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        missing = await client.post(
            "/api/experiments/model-bench/runs",
            json={"provider": "other", "model_name": "other-model", "case_ids": ["missing-case"]},
        )
    assert missing.status_code == 422
