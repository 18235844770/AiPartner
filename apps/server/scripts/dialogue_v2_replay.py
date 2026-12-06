"""Offline chronological replay and prompt-size smoke test for Dialogue V2."""

import argparse
import json
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from statistics import mean

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.modules.dialogue.domain.proactive import (  # noqa: E402
    ProactiveMessage,
    UnansweredOutreachState,
    unanswered_outreach_state,
)
from app.modules.dialogue.domain.proactive_topics import ProactiveTopicSelectionInput  # noqa: E402
from app.modules.dialogue.domain.suggestion import ModelDecisionSuggestion  # noqa: E402
from app.modules.dialogue.services.proactive_topic_reconcile import candidates_for_prompt  # noqa: E402
from app.modules.dialogue.services.proactive_topic_selection import (  # noqa: E402
    generate_topic_candidates,
    shortlist_candidates,
)

_BLOCKED = {
    UnansweredOutreachState.AWAITING_REPLY,
    UnansweredOutreachState.FOLLOWUP_SENT,
    UnansweredOutreachState.SUSPENDED,
}


def replay(records: list[dict]) -> dict:
    actions = Counter()
    emotions = Counter()
    counts = defaultdict(list)
    usage = defaultdict(list)
    deliveries = defaultdict(list)
    timelines = defaultdict(list)
    eligibility = Counter()
    valid = 0
    candidate_stress = None
    for row in sorted(records, key=lambda item: datetime.fromisoformat(item["turn_at"])):
        decision = row["decision"]
        now = datetime.fromisoformat(row["turn_at"])
        key = row["conversation_id"]
        proposal = decision.get("model_proposal")
        if proposal:
            try:
                ModelDecisionSuggestion.model_validate(proposal)
            except ValueError:
                counts["invalid_legacy_proposals"].append(decision["trigger_type"])
            else:
                valid += 1
        actions[decision["primary_action"]] += 1
        voice = row.get("voice_generation") or []
        for render in voice if isinstance(voice, list) else [voice]:
            expression = render.get("expression") or {}
            if expression.get("primary_emotion"):
                emotions[expression["primary_emotion"]] += 1
        for call in row["model_calls"]:
            if isinstance(call.get("input_tokens"), int):
                usage[(decision["trigger_type"], call["task_type"])].append(call["input_tokens"])
        if decision["trigger_type"] != "proactive":
            trigger = row.get("trigger_message") or {}
            sent_at = datetime.fromisoformat(trigger.get("created_at") or row["turn_at"])
            timelines[key].append(ProactiveMessage("user", sent_at))
            continue
        audit = (decision.get("validation_result") or {}).get("proactive_topic_audit") or {}
        counts["logged_candidates"].append(len(audit.get("candidate_ids") or []))
        state = unanswered_outreach_state(timelines[key], deliveries[key], now)
        eligibility[state.value] += 1
        if state not in _BLOCKED and row.get("reply_message"):
            deliveries[key].append(now)
        candidate_stress = now

    # Candidate contents were not retained in this export. Use equally-sized mock threads
    # to measure payload shape separately from historical model usage.
    stress = {}
    if candidate_stress and counts["logged_candidates"]:
        size = max(counts["logged_candidates"])
        inp = ProactiveTopicSelectionInput(
            now=candidate_stress, mbti_type="INTJ",
            working_memory={"open_threads": [
                {"title": f"Archived fixture{i:04} subject{i:04}", "status": "open"} for i in range(size)
            ]},
        )
        unbounded = generate_topic_candidates(inp)
        old_payload = [
            {**compact, "relevance": item.relevance, "personality_fit": item.personality_fit,
             "conversational_value": item.conversational_value}
            for compact, item in zip(candidates_for_prompt(unbounded), unbounded, strict=True)
        ]
        new_payload = candidates_for_prompt(shortlist_candidates(inp))
        stress = {
            "old_candidate_count": len(old_payload), "new_candidate_count": len(new_payload),
            "old_candidate_json_bytes": len(json.dumps(old_payload, ensure_ascii=False).encode()),
            "new_candidate_json_bytes": len(json.dumps(new_payload, ensure_ascii=False).encode()),
        }

    return {
        "turns": len(records), "legacy_proposals_valid": valid, "actions": dict(actions),
        "historical_voice_primary": dict(emotions),
        "historical_candidate_counts": counts["logged_candidates"],
        "replayed_proactive_states": dict(eligibility),
        "replayed_proactive_blocked": sum(eligibility[state.value] for state in _BLOCKED),
        "historical_input_tokens": {
            "/".join(key): {"calls": len(values), "total": sum(values), "mean": round(mean(values), 1)}
            for key, values in usage.items()
        },
        "synthetic_candidate_payload": stress,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("export", type=Path)
    args = parser.parse_args()
    records = json.loads(args.export.read_text(encoding="utf-8-sig"))["records"]
    print(json.dumps(replay(records), ensure_ascii=False, indent=2))
