from datetime import datetime, timedelta
from unicodedata import normalize

from app.modules.memory.domain.retrieval import topic_fragments


def semantic_key(label: str) -> str:
    return "".join(char for char in normalize("NFKC", label).casefold() if char.isalnum())


def same_topic(left: str, right: str) -> bool:
    first, second = semantic_key(left), semantic_key(right)
    if not first or not second:
        return False
    if first == second:
        return True
    a, b = topic_fragments(left), topic_fragments(right)
    return bool(a and b and len(a & b) >= 2 and len(a & b) / len(a | b) >= 0.65)


def transition_topics(
    states: list[dict[str, object]], previous: str | None, current: str | None,
    transition: str | None, now: datetime, *, user_spoke: bool = False,
    rejected: bool = False, permanent: bool = False,
) -> list[dict[str, object]]:
    rows = {str(row["semantic_key"]): dict(row) for row in states if "semantic_key" in row}
    for row in rows.values():
        timestamp = row.get("last_transition_at")
        if row.get("status") in {"dormant", "closed"} and isinstance(timestamp, str):
            if now - datetime.fromisoformat(timestamp) > timedelta(days=30):
                row["status"] = "archived"
    # A follow-up like “以后也不要再提” often arrives after the first close cleared current_topic.
    if rejected and permanent and not previous:
        last = max(rows.values(), key=lambda row: str(row.get("last_transition_at", "")), default=None)
        if last and last.get("status") in {"closed", "rejected"}:
            last.update(status="rejected", permanent=True, last_transition_at=now.isoformat())
    if previous and (transition == "close" or previous != current):
        status = "rejected" if rejected else "closed" if transition == "close" else "dormant"
        key = semantic_key(previous)
        if rows.get(key, {}).get("permanent"):
            status = "rejected"
        rows[key] = {
            **rows.get(key, {}), "summary": previous, "semantic_key": key,
            "permanent": bool(rows.get(key, {}).get("permanent") or (rejected and permanent)),
            "status": status, "last_transition_at": now.isoformat(),
        }
    if current:
        key = semantic_key(current)
        row = rows.get(key, {})
        if row.get("status") != "rejected" or (user_spoke and not row.get("permanent")):
            rows[key] = {
                **row, "summary": current, "semantic_key": key, "status": "active",
                "last_transition_at": now.isoformat(),
                "mention_count": int(row.get("mention_count", 0)) + 1,
                ("last_user_engagement_at" if user_spoke else "last_companion_mention_at"): now.isoformat(),
            }
    # A conversation boundary must survive normal working-memory eviction.
    ordered = sorted(rows.values(), key=lambda row: str(row.get("last_transition_at", "")))
    protected = [row for row in ordered if row.get("permanent")]
    return protected + [row for row in ordered if not row.get("permanent")][-32:]
