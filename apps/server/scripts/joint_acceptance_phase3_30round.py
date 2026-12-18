"""阶段三：30 轮同剧本对照与指标汇总。

用法：
  # 仅汇总已有基线产物（无需 API）
  uv run python scripts/joint_acceptance_phase3_30round.py --analyze-baseline

  # 在新会话跑优化档（API/Worker 须已启用双开关）
  uv run python scripts/joint_acceptance_phase3_30round.py --run-optimized

基线 JSONL：log/艺/艺-INTJ-本地30轮日常对话-20261218.jsonl
基线模型日志：log/艺/艺-INTJ-本地30轮模型调用记录-20261218.json
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
import uuid
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib import error, request

_SERVER_ROOT = Path(__file__).resolve().parents[1]
ROOT = _SERVER_ROOT.parents[1]
LOG_YI = ROOT / "log" / "艺"
BASELINE_JSONL = LOG_YI / "艺-INTJ-本地30轮日常对话-20261218.jsonl"
BASELINE_CALLS = LOG_YI / "艺-INTJ-本地30轮模型调用记录-20261218.json"

BASE = "http://127.0.0.1:8000/api"


def _http(method: str, path: str, body: dict[str, Any] | None = None, *, timeout: int = 300) -> Any:
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    headers = {"Accept": "application/json"}
    if body is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = request.Request(BASE + path, data=data, headers=headers, method=method)
    with request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8")
        return json.loads(raw) if raw else None


def post_sse(path: str, body: dict[str, Any]) -> tuple[list[dict[str, Any]], float]:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = request.Request(
        BASE + path,
        data=data,
        headers={"Content-Type": "application/json; charset=utf-8", "Accept": "text/event-stream"},
        method="POST",
    )
    started = time.perf_counter()
    events: list[dict[str, Any]] = []
    with request.urlopen(req, timeout=300) as resp:
        pending = ""
        for raw in resp:
            line = raw.decode("utf-8").rstrip("\n").rstrip("\r")
            if line.startswith("event:"):
                pending = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                payload = json.loads(line.split(":", 1)[1].strip())
                payload["_event"] = pending
                events.append(payload)
                pending = ""
    elapsed_ms = (time.perf_counter() - started) * 1000
    return events, elapsed_ms


def load_script_from_jsonl(path: Path) -> list[dict[str, str]]:
    rounds: list[dict[str, str]] = []
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            row = json.loads(line)
            if row.get("type") == "round":
                rounds.append(
                    {
                        "round": str(row["round"]),
                        "scene": str(row.get("scene", "")),
                        "content": str(row["user"]),
                    }
                )
    return rounds


def p95(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = max(0, int(len(ordered) * 0.95) - 1)
    return ordered[min(index, len(ordered) - 1)]


def summarize_calls(rows: list[dict[str, Any]], *, success_only: bool = False) -> dict[str, Any]:
    filtered = [row for row in rows if row.get("status") == "success"] if success_only else rows
    by_task: Counter[str] = Counter()
    tokens_in = tokens_out = 0
    latencies: list[float] = []
    for row in filtered:
        task = str(row.get("usage_task") or row.get("task_type") or "unknown")
        by_task[task] += 1
        if row.get("input_tokens") is not None:
            tokens_in += int(row["input_tokens"])
        if row.get("output_tokens") is not None:
            tokens_out += int(row["output_tokens"])
        if row.get("latency_ms") is not None:
            latencies.append(float(row["latency_ms"]))
    return {
        "attempts": len(filtered),
        "by_task": dict(by_task),
        "input_tokens": tokens_in,
        "output_tokens": tokens_out,
        "avg_latency_ms": statistics.mean(latencies) if latencies else 0.0,
        "p95_latency_ms": p95(latencies),
    }


def summarize_jsonl_rounds(path: Path) -> dict[str, Any]:
    latencies: list[float] = []
    replied = failed = 0
    for line in path.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        if row.get("type") != "round":
            continue
        if row.get("status") == "replied":
            replied += 1
            latencies.append(float(row.get("elapsed_ms", 0)))
        else:
            failed += 1
    return {
        "rounds": replied + failed,
        "replied": replied,
        "failed": failed,
        "avg_elapsed_ms": statistics.mean(latencies) if latencies else 0.0,
        "p95_elapsed_ms": p95(latencies),
    }


def analyze_baseline() -> dict[str, Any]:
    if not BASELINE_JSONL.is_file() or not BASELINE_CALLS.is_file():
        raise FileNotFoundError("缺少基线 JSONL 或模型调用 JSON，无法分析")
    calls_raw = json.loads(BASELINE_CALLS.read_text(encoding="utf-8"))
    all_attempts = summarize_calls(calls_raw, success_only=False)
    success_attempts = summarize_calls(calls_raw, success_only=True)
    rounds = summarize_jsonl_rounds(BASELINE_JSONL)
    text_tasks = {
        "conversation_decision",
        "conversation_response",
        "memory_extraction",
        "memory_evaluation",
        "memory_relation",
        "memory_summary",
    }
    text_total = sum(all_attempts["by_task"].get(task, 0) for task in text_tasks)
    return {
        "label": "baseline_deep_memory_per_turn",
        "round_metrics": rounds,
        "model_calls_all_attempts": all_attempts,
        "model_calls_success_only": success_attempts,
        "external_text_attempts": text_total,
    }


def run_optimized(script: list[dict[str, str]], *, mbti: str = "INTJ") -> dict[str, Any]:
    user = _http("POST", "/users", {"display_name": "阶段三对照用户"})
    user_id = str(user["id"])
    companion = _http("POST", f"/users/{user_id}/companions", {"name": "阶段三艺"})
    companion_id = str(companion["id"])
    _http("POST", f"/users/{user_id}/companions/{companion_id}/persona", {"mbti_type": mbti})
    _http("POST", f"/users/{user_id}/companions/{companion_id}/state", {})
    conv = _http("POST", f"/users/{user_id}/companions/{companion_id}/conversations", {})
    conversation_id = str(conv["id"])
    path = f"/users/{user_id}/companions/{companion_id}/conversations/{conversation_id}/turns"

    out_path = LOG_YI / f"艺-INTJ-阶段三优化档30轮-{datetime.now(UTC).strftime('%Y%m%d')}.jsonl"
    latencies: list[float] = []
    replied = failed = 0
    with out_path.open("w", encoding="utf-8") as handle:
        handle.write(
            json.dumps(
                {
                    "type": "start",
                    "mode": "optimized",
                    "user_id": user_id,
                    "companion_id": companion_id,
                    "created_at": datetime.now(UTC).isoformat(),
                },
                ensure_ascii=False,
            )
            + "\n"
        )
        for item in script:
            body = {"content": item["content"], "client_message_id": str(uuid.uuid4())}
            status = "replied"
            try:
                events, elapsed_ms = post_sse(path, body)
            except error.HTTPError as exc:
                failed += 1
                status = "failed"
                elapsed_ms = 0.0
                events = [{"_event": "turn.failed", "error": exc.read().decode("utf-8", errors="replace")}]
            except error.URLError as exc:
                raise SystemExit(f"API 不可用 ({BASE})：{exc}") from exc

            outcome = None
            for event in events:
                if event.get("_event") == "turn.completed":
                    outcome = event.get("outcome")
                if event.get("_event") == "turn.failed":
                    status = "failed"
            if status == "replied" and outcome not in (None, "quiet", "replied"):
                if str(outcome).startswith("failed"):
                    status = "failed"
            if status == "replied":
                replied += 1
                latencies.append(elapsed_ms)
            else:
                failed += 1

            handle.write(
                json.dumps(
                    {
                        "type": "round",
                        "round": item["round"],
                        "scene": item["scene"],
                        "user": item["content"],
                        "status": status,
                        "elapsed_ms": round(elapsed_ms),
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
        handle.write(
            json.dumps({"type": "complete", "replied": replied, "failed": failed}, ensure_ascii=False) + "\n"
        )

    return {
        "label": "optimized_direct_batch",
        "artifact": str(out_path),
        "user_id": user_id,
        "companion_id": companion_id,
        "round_metrics": {
            "rounds": len(script),
            "replied": replied,
            "failed": failed,
            "avg_elapsed_ms": statistics.mean(latencies) if latencies else 0.0,
            "p95_elapsed_ms": p95(latencies),
        },
        "note": "模型调用次数请在 maintenance 队列清空后，按 user_id 查询 model_call_logs 汇总。",
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--analyze-baseline", action="store_true")
    parser.add_argument("--run-optimized", action="store_true")
    args = parser.parse_args()
    if not args.analyze_baseline and not args.run_optimized:
        args.analyze_baseline = True

    report: dict[str, Any] = {"generated_at": datetime.now(UTC).isoformat()}
    if args.analyze_baseline:
        report["baseline"] = analyze_baseline()
    if args.run_optimized:
        script = load_script_from_jsonl(BASELINE_JSONL)
        report["optimized_run"] = run_optimized(script)

    out = LOG_YI / f"艺-INTJ-阶段三指标汇总-{datetime.now(UTC).strftime('%Y%m%d')}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"\nWrote {out}")


if __name__ == "__main__":
    main()