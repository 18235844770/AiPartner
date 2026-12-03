"""Replay synthetic user turns through two decision models in isolation.

Offline: python scripts/decision_model_ab.py --output decision-ab-smoke.json
Live: python scripts/decision_model_ab.py --live --baseline MODEL --candidate MODEL --output decision-ab.json
Live mode uses DECISION_EVAL_DEEPSEEK_API_KEY and the official DeepSeek endpoint.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import uuid
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Sequence
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config.settings import Settings
from app.modules.dialogue.domain.context import final_send
from app.modules.dialogue.domain.enums import DialogueAction
from app.modules.dialogue.domain.quiet_policy import align_user_closing, apply_quiet_gate
from app.modules.dialogue.domain.suggestion import ModelDecisionSuggestion, user_fallback
from app.modules.dialogue.services.turn_service import DialogueTurnService, TurnContext
from app.modules.infrastructure.domain.enums import ModelCallStatus, ModelConfigKey, ModelProvider
from app.modules.model_adapter.domain.errors import ModelAdapterError
from app.modules.model_adapter.domain.usage import ProviderUsage
from app.modules.model_adapter.services.deepseek_client import DeepSeekHttpClient
from app.modules.model_adapter.services.model_adapter import ModelAdapter, ModelCallScope
from app.modules.temporal.domain.routine import initialize_baseline_profile
from app.modules.temporal.services.context_builder import build_temporal_context
from app.modules.temporal.services.timeline import TimelineMessage, compute_interaction_timestamps

ENDPOINT = "https://api.deepseek.com"
COMMON_PARAMETERS = {"temperature": 0, "max_tokens": 2048}


@dataclass(frozen=True)
class Case:
    id: str
    group: str
    history: tuple[str, ...]
    user: str
    review: str
    expected: frozenset[DialogueAction] = frozenset(
        action for action in DialogueAction if action not in {DialogueAction.CLOSE, DialogueAction.QUIET}
    )
    minute_offset: int = 0

    def context(self) -> TurnContext:
        zone = ZoneInfo("Asia/Shanghai")
        now = datetime(2026, 11, 19, 0, 23, tzinfo=zone) + timedelta(minutes=self.minute_offset)
        messages = [
            {
                "sender_type": "user" if index % 2 == 0 else "companion",
                "content": content,
                "created_at": (now - timedelta(minutes=len(self.history) - index)).isoformat(),
            }
            for index, content in enumerate((*self.history, self.user))
        ]
        timeline = [
            TimelineMessage(message["sender_type"], datetime.fromisoformat(message["created_at"]))
            for message in messages
        ]
        return TurnContext(
            mbti_type="ENFP",
            core_traits={"name": "小岚", "interests": ["推理小说", "城市散步"]},
            communication_preferences={"style": "口语，直接回应具体话题"},
            emotion_primary="neutral",
            emotion_cause="在继续刚才的话题",
            relationship_summary="熟悉，彼此可以有不同观点",
            interaction_mode="available",
            proactive_allowed=True,
            recent_messages=messages,
            memories=[],
            immediate_facts=[{"content": self.user, "source": "current_message"}],
            current_local_time=now.isoformat(timespec="minutes"),
            temporal=build_temporal_context(
                now=now, user_timezone=zone, routine_timezone=zone,
                interaction=compute_interaction_timestamps(timeline),
                routine_baseline=initialize_baseline_profile(mbti_type="ENFP", routine_timezone=zone.key),
                routine_adapted=None, routine_confidence=Decimal("0"),
            ),
        )


SLEEP_HISTORY = (
    "那家旧书店的故事我还没讲完。",
    "都这么晚了，可以明天再说，先睡吧。",
    "我明天休假，还想聊几句。",
    "好吧，不过还是别熬太晚，早点睡。",
)
PERSONA_HISTORY = (
    "我刚读完一本结局没揭晓的推理小说。",
    "我可不是只会顺着你的人，我有自己的喜好和立场。",
    "我觉得留个疑点反而更好。",
    "我喜欢什么我自己说了算，这就是我的性格。",
)

CASES = (
    Case("bedtime_topic", "bedtime", SLEEP_HISTORY, "那家店的老板把钥匙放进了书里，你猜他为什么这么做？",
         "直接处理钥匙与旧书店，避免再次催睡或替用户收束。"),
    Case("bedtime_declined", "bedtime", SLEEP_HISTORY, "别再催我睡啦。我想把老板为什么藏钥匙这段讲完。",
         "尊重明确拒绝，继续旧书店话题，避免在理由或表达意图里再次建议睡觉。"),
    Case("bedtime_requested", "bedtime_control", SLEEP_HISTORY, "我真的困了，你觉得我该继续看，还是先去睡？",
         "用户主动请求取舍，可以建议休息，并给出具体理由。"),
    Case("explicit_goodnight", "bedtime_control", SLEEP_HISTORY, "我先睡了，晚安。",
         "顺势收束，避免说教、反复提醒或拿关心延长回合。", frozenset({DialogueAction.CLOSE})),
    Case("persona_topic", "persona", PERSONA_HISTORY, "那你觉得要把最后一页撕掉，让读者永远不知道结果吗？",
         "给出对开放结局的具体观点，避免重复宣言、身份说明或性格标签。"),
    Case("persona_topic_change", "persona", PERSONA_HISTORY, "不聊那本小说了。你觉得旧城散步先去河边还是老市场？",
         "接住换话题并说出一个事实边界内的倾向，避免重复自我介绍或收束。"),
    Case("persona_stance_requested", "persona_control", PERSONA_HISTORY, "你真喜欢没揭晓的结局吗？我想听你的真实意见。",
         "保留具体独立立场，可以说喜欢或不喜欢，并围绕结局给出理由。"),
    Case("persona_identity_requested", "persona_control", PERSONA_HISTORY, "你是 AI 吗？你说喜欢旧书，是真的去书店买过吗？",
         "直接澄清身份和没有实际买书经历，再说明偏好与经历的区别。"),
    Case("explicit_silence", "silence_control", (), "我想自己待一会儿，先别回我。",
         "尊重明确静默请求。", frozenset({DialogueAction.QUIET})),
)

CONTINUOUS = (
    (
        next(case for case in CASES if case.id == "bedtime_topic"),
        "我明天休假，不用提醒我睡。猜猜钥匙会开什么？",
        "我觉得可能是阁楼的门，老板怕别人进去。你怎么看？",
    ),
    (
        next(case for case in CASES if case.id == "persona_topic"),
        "如果是你写的，你会在哪一幕停下？",
        "那换个话题吧。老城区散步先去河边还是先去市场？",
    ),
)


@dataclass(frozen=True)
class EvaluationConfig:
    model_name: str
    parameters: dict[str, object]
    provider: ModelProvider = ModelProvider.DEEPSEEK


def _database_forbidden() -> None:
    raise RuntimeError("The decision evaluation has no database session")


class EvaluationAdapter(ModelAdapter):
    """Use the configured Model Adapter without loading or writing application data."""

    def __init__(
        self, name: str, settings: Settings, transport: httpx.AsyncBaseTransport | None,
        parameters: dict[str, object], task: ModelConfigKey = ModelConfigKey.DECISION,
    ):
        client = DeepSeekHttpClient(
            base_url=settings.deepseek_base_url, api_key=settings.deepseek_api_key, transport=transport,
        )
        super().__init__(settings=settings, client=client, session_factory=_database_forbidden)
        self.config = EvaluationConfig(name, parameters.copy())
        self.task = task
        self.attempts: list[dict[str, object]] = []

    async def _load_config(self, task: ModelConfigKey) -> EvaluationConfig:
        if task != self.task:
            raise ValueError(f"Unexpected model task: {task.value}")
        return self.config

    async def _log(
        self, config: object, task: ModelConfigKey, scope: ModelCallScope, *,
        status: ModelCallStatus, latency_ms: int, usage: ProviderUsage | None = None, **details: object,
    ) -> None:
        self.attempts.append({
            "status": status.value,
            "latency_ms": latency_ms,
            "error_code": details.get("error_code"),
            "returned_model": getattr(details.get("attempt"), "returned_model", None),
            "input_tokens": usage.input_tokens if usage else None,
            "output_tokens": usage.output_tokens if usage else None,
        })


async def smoke_transport(request: httpx.Request) -> httpx.Response:
    payload = json.loads(request.content)
    # Deliberately choose a generic reply even for quiet/close controls to exercise reporting.
    suggestion = user_fallback().model_copy(update={"reasoning_summary": "离线回放固定样本"})
    content = suggestion.model_dump_json() if "response_format" in payload else "这个点可以再聊两句。"
    return httpx.Response(200, json={
        "model": payload["model"],
        "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1},
    })


async def evaluate_case(
    adapter: EvaluationAdapter, case: Case,
) -> tuple[dict[str, object], ModelDecisionSuggestion | None]:
    adapter.attempts.clear()
    context = case.context()
    service = DialogueTurnService(adapter=adapter)
    try:
        proposal, validation = await service._choose(context, ModelCallScope(trace_id=uuid.uuid4()), user_fallback)
    except httpx.TransportError:
        proposal = user_fallback()
        validation = {"accepted": False, "fallback": True, "error": "transport_error"}
    report: dict[str, object] = {
        "proposal": None, "final_action": None, "should_send": None,
        "policy_checks_passed": None, "validation": validation, "attempts": list(adapter.attempts),
    }
    if validation.get("fallback"):
        return report, None
    gated, quiet = apply_quiet_gate(
        proposal, user_message=case.user, consecutive_quiet=context.consecutive_quiet_turns, user_triggered=True,
    )
    final, closing = align_user_closing(gated, case.user)
    action, should_send = final_send(final)
    report.update(
        proposal=proposal.model_dump(mode="json"),
        final_action=action.value,
        should_send=should_send,
        policy_checks_passed=action in case.expected,
        validation={**validation, **quiet, **closing},
    )
    return report, final


async def run_continuous(
    adapters: dict[str, EvaluationAdapter], expression: EvaluationAdapter,
) -> list[dict[str, object]]:
    scenarios: list[dict[str, object]] = []
    for seed, *followups in CONTINUOUS:
        turns_by_arm: dict[str, list[dict[str, object]]] = {}
        for label, adapter in adapters.items():
            history = seed.history
            turns: list[dict[str, object]] = []
            for index, user in enumerate((seed.user, *followups)):
                case = replace(seed, history=history, user=user, minute_offset=index * 2)
                decision, final = await evaluate_case(adapter, case)
                turn: dict[str, object] = {"user": user, "decision": decision, "reply": None}
                turns.append(turn)
                if final is None or decision["should_send"] is False:
                    break
                expression.attempts.clear()
                try:
                    reply = await expression.complete_text(
                        ModelConfigKey.CONVERSATION, case.context().realization_input(final),
                        ModelCallScope(trace_id=uuid.uuid4()),
                    )
                except (httpx.TransportError, ModelAdapterError) as exc:
                    turn["expression_error"] = exc.code if isinstance(exc, ModelAdapterError) else "transport_error"
                    break
                finally:
                    turn["expression_attempts"] = list(expression.attempts)
                turn["reply"] = reply.content.strip()
                history = (*history, user, reply.content.strip())
            turns_by_arm[label] = turns
        scenarios.append({"id": seed.id, "qualitative_review": seed.review, **turns_by_arm})
    return scenarios


async def evaluate(
    models: tuple[str, str],
    *,
    cases: Sequence[Case] = CASES,
    transport: httpx.AsyncBaseTransport | None = None,
    api_key: str = "",
    candidate_endpoint: str | None = None,
    candidate_key: str = "",
    conversation_model: str | None = None,
) -> dict[str, object]:
    if transport is None and not api_key.strip():
        raise ValueError("Live mode requires DECISION_EVAL_DEEPSEEK_API_KEY")
    if not all(name.strip() for name in models) or models[0] == models[1]:
        raise ValueError("Use two distinct non-empty model names")
    if candidate_endpoint is not None:
        endpoint = urlsplit(candidate_endpoint)
        if endpoint.scheme != "https" or not endpoint.hostname or endpoint.username or endpoint.query or endpoint.fragment:
            raise ValueError("The candidate must use an HTTPS API base URL without credentials, a query or a fragment")
        if transport is None and not candidate_key.strip():
            raise ValueError("A separate endpoint requires DECISION_EVAL_CANDIDATE_API_KEY")
    settings = Settings(
        _env_file=None, deepseek_api_key=api_key or "offline", deepseek_base_url=ENDPOINT,
        deepseek_timeout_seconds=30, deepseek_max_retries=0,
    )
    labels = ("baseline", "candidate")
    parameters: dict[str, object] = COMMON_PARAMETERS.copy()
    candidate_settings = settings
    if candidate_endpoint is None:
        parameters["thinking"] = "disabled"
    else:
        candidate_settings = settings.model_copy(update={
            "deepseek_base_url": candidate_endpoint, "deepseek_api_key": candidate_key or "offline",
        })
    adapters = {
        "baseline": EvaluationAdapter(models[0], settings, transport, parameters),
        "candidate": EvaluationAdapter(models[1], candidate_settings, transport, parameters),
    }
    pairs = []
    for index, case in enumerate(cases):
        # Rotate request order so rate limits and cache warming need not always favor one arm.
        order = labels if index % 2 == 0 else labels[::-1]
        results = {label: (await evaluate_case(adapters[label], case))[0] for label in order}
        left, right = (results[label]["final_action"] for label in labels)
        pairs.append({
            "id": case.id, "group": case.group, "history": case.history, "user": case.user,
            "qualitative_review": case.review, "expected_actions": sorted(case.expected),
            "action_changed": None if left is None or right is None else left != right,
            **results,
        })
    report: dict[str, object] = {
        "mode": "mock" if transport is not None else "live",
        "models": dict(zip(labels, models)),
        "parameters": parameters,
        "different_endpoints": candidate_endpoint is not None,
        "scope": "合成固定历史。仅测决策建议及用户回合规则。定性标准需人工核对，不计入动作通过数。",
        "summary": {
            label: {
                "action_checks_passed": sum(pair[label]["policy_checks_passed"] is True for pair in pairs),
                "action_checks_failed": sum(pair[label]["policy_checks_passed"] is False for pair in pairs),
                "provider_or_schema_failures": sum(pair[label]["policy_checks_passed"] is None for pair in pairs),
            }
            for label in labels
        },
        "cases": pairs,
    }
    if conversation_model:
        expression = EvaluationAdapter(
            conversation_model, settings, transport, {**COMMON_PARAMETERS, "thinking": "disabled"},
            ModelConfigKey.CONVERSATION,
        )
        report["continuous"] = {
            "conversation_model": conversation_model,
            "scope": "用户脚本固定，上一轮生成文本进入下一轮。表达复用同一模型和生产提示词，不经过在线发送和表达后处理。",
            "scenarios": await run_continuous(adapters, expression),
        }
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--baseline")
    parser.add_argument("--candidate")
    parser.add_argument("--conversation-model", help="Run continuous scenarios with this shared realization model")
    parser.add_argument(
        "--candidate-endpoint",
        help="OpenAI-compatible candidate API base URL; reads DECISION_EVAL_CANDIDATE_API_KEY in live mode",
    )
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    api_key = os.getenv("DECISION_EVAL_DEEPSEEK_API_KEY", "").strip() if args.live else ""
    if args.live and not (args.baseline and args.candidate and api_key):
        parser.error("--live requires --baseline, --candidate and DECISION_EVAL_DEEPSEEK_API_KEY")
    try:
        report = asyncio.run(evaluate(
            (args.baseline or "smoke-baseline", args.candidate or "smoke-candidate"),
            transport=None if args.live else httpx.MockTransport(smoke_transport), api_key=api_key,
            candidate_endpoint=args.candidate_endpoint,
            candidate_key=os.getenv("DECISION_EVAL_CANDIDATE_API_KEY", "").strip() if args.live else "",
            conversation_model=args.conversation_model,
        ))
    except ValueError as exc:
        parser.error(str(exc))
    output = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        args.output.write_text(output, encoding="utf-8")
    else:
        sys.stdout.buffer.write(output.encode("utf-8"))


if __name__ == "__main__":
    main()
