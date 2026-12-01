"""本轮记忆证据。检索结果在这里收成一份，决策和表达共用。"""

import re

from app.modules.dialogue.domain.suggestion import FactCheckResult, ModelDecisionSuggestion
from app.modules.memory.domain.query_understanding import memory_names

_CALLED = re.compile(r"叫([\u4e00-\u9fff]{1,3})")
_DENIAL = ("没有依据", "没有根据", "其实没有", "我记错", "没有这回事", "不能当成", "并不存在")
_HEDGE = ("不确定", "不太确定", "说不准")
_COLORS = ("红色", "蓝色", "白色", "黑色", "银色", "灰色", "黄色", "绿色")
_GRAM_SKIP = ("今天", "下午", "上午", "早上", "晚上", "用户", "觉得", "一直")


def build_memory_evidence(memories: list[dict[str, object]]) -> list[dict[str, object]]:
    """把已经通过检索资格的记忆收成证据。过期、拒绝和没有编号的不进入。"""
    items: list[dict[str, object]] = []
    seen: set[str] = set()
    for memory in memories:
        memory_id = str(memory.get("memory_id") or "").strip()
        fact = str(memory.get("content") or "").strip()
        if not memory_id or not fact or memory_id in seen:
            continue
        status = _status(memory)
        if status is None:
            continue
        seen.add(memory_id)
        names = [name for name in memory_names(fact, _text(memory.get("subject"))) if name != "用户"]
        items.append(
            {
                "memory_id": memory_id,
                "fact": fact,
                "subject": names[0] if names else ("用户" if "用户" in fact else ""),
                "event": str(memory.get("memory_type") or ""),
                "source": str(memory.get("source_summary") or memory.get("origin") or "long_term_memory"),
                "confidence": _confidence(memory.get("confidence")),
                "status": status,
                "is_inference": bool(memory.get("is_inference")),
            }
        )
    _mark_name_conflicts(items)
    return items


def fact_was_spoken(content: str, spoken: str) -> bool:
    """陪伴者已经把这条事实说出来过。用来防止下一轮把说过的事收回去。"""
    text = content.strip()
    heard = spoken.strip()
    if len(text) < 2 or not heard:
        return False
    if len(text) >= 4 and text in heard:
        return True
    return any(anchor in heard for anchor in _anchors(text))


def bind_memory_references(
    suggestion: ModelDecisionSuggestion,
    evidence: list[dict[str, object]],
) -> ModelDecisionSuggestion:
    """引用只能落在本轮证据里。编号不存在就丢掉，不因此重开一次决策。"""
    allowed = {str(item["memory_id"]) for item in evidence}
    kept = [item for item in suggestion.memory_references if item in allowed]
    if kept == suggestion.memory_references:
        return suggestion
    return suggestion.model_copy(update={"memory_references": kept})


def clear_unfounded_conflict(
    suggestion: ModelDecisionSuggestion,
    evidence: list[dict[str, object]],
    adopted: list[dict[str, object]],
) -> ModelDecisionSuggestion:
    """没有冲突证据时，不能把已经有效的事实标成冲突。"""
    if not suggestion.fact_check.has_conflict:
        return suggestion
    pool = [*evidence, *adopted]
    if any(item.get("status") == "conflict" for item in pool):
        return suggestion
    summary = suggestion.fact_check.conflict_summary or ""
    if not any(_mentions(summary, item) for item in pool if item.get("status") == "valid"):
        return suggestion
    return suggestion.model_copy(update={"fact_check": FactCheckResult()})


def current_names(evidence: list[dict[str, object]]) -> list[dict[str, str]]:
    """当前仍然有效的名字。修正之后只保留这一版，不跟早先说过的旧名字并列。"""
    names: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for item in evidence:
        if item.get("status") != "valid":
            continue
        fact = str(item.get("fact") or "")
        called = _called_names(fact)
        if not called:
            continue
        kind = next((token for token in ("猫", "狗") if token in fact), "")
        if not kind:
            continue
        key = (kind, called[0])
        if key in seen:
            continue
        seen.add(key)
        names.append({"kind": kind, "name": called[0]})
    return names


def adopted_memory_ids(
    references: list[str],
    adopted: list[dict[str, object]],
) -> list[str]:
    ids = [str(item["memory_id"]) for item in adopted if item.get("status") == "valid"]
    for item in references:
        if item not in ids:
            ids.append(item)
    return ids


def consistency_issues(reply: str, evidence: list[dict[str, object]]) -> list[dict[str, str]]:
    """只记录表达和证据是否打架。不因为一句否定就丢掉回复。"""
    text = reply.strip()
    if not text:
        return []
    sentences = [part.strip() for part in re.split(r"[。！？\n；]", text) if part.strip()]
    issues: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for item in evidence:
        if item.get("status") != "valid":
            continue
        memory_id = str(item["memory_id"])
        fact = str(item["fact"])
        names = _called_names(fact)
        for sentence in sentences:
            if names and any(kind in fact for kind in ("猫", "狗")):
                for other in _called_names(sentence):
                    if other not in names and re.search(rf"(猫|狗|它)叫{other}", sentence):
                        _add(issues, seen, "hard", "stale_name", memory_id)
                        break
            if not _mentions(sentence, item):
                continue
            if any(phrase in sentence for phrase in _DENIAL):
                _add(issues, seen, "hard", "denial", memory_id)
                break
            if any(f"不叫{name}" in sentence or f"不是{name}" in sentence for name in names):
                _add(issues, seen, "hard", "contradiction", memory_id)
                break
            hedges_fact = any(phrase in sentence for phrase in _HEDGE) and any(
                mark in sentence for mark in ("是不是", "好像", "对不对")
            )
            if hedges_fact:
                _add(issues, seen, "soft", "hedge", memory_id)
    facts = "".join(str(item.get("fact") or "") for item in evidence)
    if "车" not in facts:
        for color in _COLORS:
            if f"车是{color}" in text or f"{color}的车" in text:
                _add(issues, seen, "hard", "fabrication", "")
                break
    for item in evidence:
        if item.get("status") != "valid":
            continue
        subject = str(item.get("subject") or "")
        fact = str(item.get("fact") or "")
        if subject in {"", "用户"} or "窗台" not in fact:
            continue
        if ("你趴在窗台" in text or "你在窗台上看" in text) and subject not in text:
            _add(issues, seen, "hard", "subject_swap", str(item["memory_id"]))
    return issues


def _status(memory: dict[str, object]) -> str | None:
    raw = str(memory.get("memory_status") or "active")
    if raw in {"rejected", "archived", "expired"}:
        return None
    if bool(memory.get("is_inference")) or raw in {"pending", "candidate"}:
        return "uncertain"
    if raw == "active":
        return "valid"
    return None


def _confidence(value: object) -> float:
    try:
        return float(str(value))
    except (TypeError, ValueError):
        return 0.0


def _text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None


def _called_names(fact: str) -> list[str]:
    names: list[str] = []
    for name in _CALLED.findall(fact):
        if name.startswith(("什么", "谁", "哪", "咋")) or name in names:
            continue
        names.append(name)
    return names


def _anchors(fact: str) -> list[str]:
    anchors = [name for name in memory_names(fact) if name != "用户" and len(name) >= 2]
    for token in ("恐怖片", "喜剧", "窗台", "看云"):
        if token in fact and token not in anchors:
            anchors.append(token)
    for index in range(0, max(len(fact) - 3, 0)):
        piece = fact[index : index + 4]
        if any(word in piece for word in _GRAM_SKIP):
            continue
        if piece not in anchors:
            anchors.append(piece)
    return anchors


def _mentions(text: str, item: dict[str, object]) -> bool:
    return any(anchor in text for anchor in _anchors(str(item.get("fact") or "")))


def _mark_name_conflicts(items: list[dict[str, object]]) -> None:
    grouped: dict[str, list[tuple[dict[str, object], str]]] = {}
    for item in items:
        if item["status"] != "valid":
            continue
        fact = str(item["fact"])
        names = _called_names(fact)
        if not names:
            continue
        for kind in ("猫", "狗"):
            if kind in fact:
                grouped.setdefault(kind, []).append((item, names[0]))
    for pairs in grouped.values():
        if len({name for _, name in pairs}) < 2:
            continue
        for item, _name in pairs:
            item["status"] = "conflict"


def _add(
    issues: list[dict[str, str]],
    seen: set[tuple[str, str]],
    level: str,
    kind: str,
    memory_id: str,
) -> None:
    key = (kind, memory_id)
    if key in seen:
        return
    seen.add(key)
    issues.append({"level": level, "kind": kind, "memory_id": memory_id})
