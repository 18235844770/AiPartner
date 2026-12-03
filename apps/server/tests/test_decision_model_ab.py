import json

import httpx

from scripts.decision_model_ab import CASES, evaluate, smoke_transport


async def test_ab_sends_identical_payloads_except_model_and_reports_gated_decision():
    requests = []

    async def provider(request):
        payload = json.loads(request.content)
        requests.append(payload)
        return await smoke_transport(request)

    case = next(case for case in CASES if case.id == "explicit_goodnight")
    report = await evaluate(
        ("baseline", "candidate"), cases=(case,), transport=httpx.MockTransport(provider)
    )
    first, second = requests
    assert first.pop("model") == "baseline"
    assert second.pop("model") == "candidate"
    assert first == second
    context = json.loads(first["messages"][1]["content"])
    assert context["recent_messages"][-2]["sender_type"] == "companion"
    assert context["immediate_facts"] == [{"content": case.user, "source": "current_message"}]
    pair = report["cases"][0]
    assert pair["baseline"]["proposal"]["primary_action"] == "respond"
    assert pair["baseline"]["final_action"] == "close"
    assert pair["baseline"]["policy_checks_passed"]
    assert not pair["action_changed"]


async def test_ab_keeps_provider_failures_out_of_policy_passes():
    async def provider(request):
        if json.loads(request.content)["model"] == "baseline":
            return httpx.Response(401, json={})
        return await smoke_transport(request)

    report = await evaluate(
        ("baseline", "candidate"),
        cases=(CASES[0],),
        transport=httpx.MockTransport(provider),
    )
    pair = report["cases"][0]
    assert pair["baseline"]["validation"]["fallback"]
    assert pair["baseline"]["policy_checks_passed"] is None
    assert pair["baseline"]["proposal"] is None
    assert pair["action_changed"] is None
    assert report["summary"]["baseline"]["provider_or_schema_failures"] == 1


async def test_continuous_replay_carries_realized_replies_into_each_arms_next_turn():
    contexts = {"baseline": [], "candidate": []}

    async def provider(request):
        payload = json.loads(request.content)
        if payload["model"] in contexts:
            contexts[payload["model"]].append(json.loads(payload["messages"][1]["content"]))
        return await smoke_transport(request)

    report = await evaluate(
        ("baseline", "candidate"), cases=(), transport=httpx.MockTransport(provider),
        conversation_model="common-expression",
    )
    for label, arm_contexts in contexts.items():
        turns = report["continuous"]["scenarios"][0][label]
        assert len(turns) == 3
        assert arm_contexts[1]["recent_messages"][-2]["content"] == turns[0]["reply"]
        assert turns[0]["expression_attempts"][0]["returned_model"] == "common-expression"


async def test_candidate_gateway_uses_only_its_own_key_and_shared_parameters():
    requests = []

    async def provider(request):
        requests.append(request)
        return await smoke_transport(request)

    report = await evaluate(
        ("baseline", "candidate"), cases=(CASES[0],), transport=httpx.MockTransport(provider),
        api_key="baseline-key", candidate_endpoint="https://example.test/v1", candidate_key="candidate-key",
    )
    assert [request.url.host for request in requests] == ["api.deepseek.com", "example.test"]
    assert [request.headers["Authorization"] for request in requests] == [
        "Bearer baseline-key", "Bearer candidate-key",
    ]
    assert report["different_endpoints"]
    assert all("thinking" not in json.loads(request.content) for request in requests)
