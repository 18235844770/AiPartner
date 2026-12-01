"""盲测标识和报告。盲测稿不出现供应商和型号。"""

import random
import uuid
from dataclasses import dataclass


@dataclass(frozen=True)
class BenchCall:
    suite_id: str
    case_id: str
    repeat_index: int
    blind_label: str
    provider: str
    model_name: str
    request: dict[str, object]
    response_text: str
    input_tokens: int | None
    output_tokens: int | None
    latency_ms: int
    status: str
    error: str | None = None


def blind_label(suite_id: str, provider: str, model_name: str) -> str:
    seed = f"{suite_id}:{provider}:{model_name}".encode()
    rng = random.Random(seed)
    return f"blind-{rng.randrange(0x1000000):06x}"


def new_suite_id() -> str:
    return uuid.uuid4().hex


def export_report(calls: list[BenchCall], *, reveal: bool) -> dict[str, object]:
    rows: list[dict[str, object]] = []
    for item in calls:
        row: dict[str, object] = {
            "case_id": item.case_id,
            "repeat_index": item.repeat_index,
            "blind_label": item.blind_label,
            "latency_ms": item.latency_ms,
            "input_tokens": item.input_tokens,
            "output_tokens": item.output_tokens,
            "status": item.status,
            "response_text": item.response_text,
            "error": item.error,
        }
        if reveal:
            row["provider"] = item.provider
            row["model_name"] = item.model_name
            row["request"] = item.request
        rows.append(row)
    return {
        "suite_id": calls[0].suite_id if calls else None,
        "calls": len(rows),
        "revealed": reveal,
        "rows": rows,
    }
