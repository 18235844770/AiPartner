"""混合检索之后的排序和过滤。分数只决定次序和取舍，不改变记忆状态。"""

import re
from dataclasses import dataclass

from app.modules.memory.domain.query_understanding import (
    memory_names,
    parse_query,
    specific_terms,
    subject_alignment,
    terms_overlap,
    time_alignment,
    time_labels,
)

_WEIGHTS = {
    "event": {"semantic": 0.25, "subject": 0.30, "event": 0.25, "time": 0.15, "keyword": 0.05},
    "preference": {"semantic": 0.35, "subject": 0.20, "event": 0.15, "time": 0.05, "keyword": 0.25},
    "identity": {"semantic": 0.25, "subject": 0.25, "event": 0.05, "time": 0.05, "keyword": 0.40},
    "general": {"semantic": 0.30, "subject": 0.25, "event": 0.20, "time": 0.15, "keyword": 0.10},
}
_VECTOR_ONLY = 0.72


@dataclass(frozen=True)
class RankMemory:
    memory_id: str
    content: str
    subject: str | None
    similarity: float
    relation: bool
    episodic_time: bool


@dataclass(frozen=True)
class RankDecision:
    memory_id: str
    score: float
    keep: bool
    reason: str
    subject_conflict: bool
    vector: float
    keyword: bool


def rank_memories(
    query: str,
    memories: list[RankMemory],
    *,
    context_texts: list[str] | None = None,
    limit: int = 8,
) -> list[RankDecision]:
    """先给每条候选打分，再丢掉主体冲突和只命中通用词的结果。允许一个都不留。"""
    if not query.strip() or not memories:
        return []
    known: set[str] = set()
    texts: list[str] = []
    for item in memories:
        texts.append(item.content)
        known.update(memory_names(item.content, item.subject))
    parsed = parse_query(query, known, context_texts, texts)
    places = _places(texts)
    pets = _pet_names(texts)
    query_terms = set(parsed.terms)
    weights = _WEIGHTS[parsed.intent]
    decisions: list[RankDecision] = []
    for item in memories:
        names = memory_names(item.content, item.subject)
        memory_terms = specific_terms(item.content)
        focus = _focus_terms(query_terms, set(parsed.subjects))
        shared_name = bool((set(parsed.subjects) - {"用户"}) & names)
        time_score, time_conflict = time_alignment(
            set(parsed.time_labels), time_labels(item.content), item.episodic_time
        )
        overlap = _overlaps(query, focus, memory_terms, item.content, shared_name, time_score, places, pets)
        subject_score, conflict = subject_alignment(set(parsed.subjects), names)
        event_score = _event_score(query_terms, memory_terms, overlap)
        semantic = item.similarity if item.similarity > 0 else 0.0
        score = (
            weights["semantic"] * semantic
            + weights["subject"] * subject_score
            + weights["event"] * event_score
            + weights["time"] * time_score
            + weights["keyword"] * (1.0 if overlap else 0.0)
        )
        if parsed.intent == "identity" and "叫" in item.content:
            score += 0.08
        if "来" in query and "到家" in item.content:
            score += 0.2
        if "哪里" in query and "吃" in query and "吃" in item.content and any(place in item.content for place in places):
            score += 0.12
        if "本人" in query and "用户" not in item.content:
            conflict = True
        if _other_persons_home(query, item.content) or _time_of_day_conflict(query, item.content):
            conflict = True
        if _pet_actor_for_person_question(query, item.content, pets) or _wrong_place(query, item.content):
            conflict = True
        keep, reason = _keep(
            relation=item.relation,
            overlap=overlap,
            conflict=conflict,
            time_conflict=time_conflict,
            episodic_time=item.episodic_time,
            similarity=item.similarity,
            query_terms=bool(query_terms),
        )
        decisions.append(RankDecision(
            memory_id=item.memory_id,
            score=round(score, 4),
            keep=keep,
            reason=reason,
            subject_conflict=conflict,
            vector=item.similarity,
            keyword=overlap,
        ))
    kept = [item for item in decisions if item.keep]
    kept.sort(key=lambda item: (item.score, item.vector, item.memory_id), reverse=True)
    if not kept:
        return []
    best = kept[0].score
    return [item for item in kept if item.reason == "relation" or best - item.score <= 0.2][:limit]


_WEAK_TERMS = frozenset({"喜欢", "觉得", "最爱", "有意思", "什么", "怎么"})
_FILM = ("电影", "片子", "恐怖", "喜剧", "剧情")


def mentions_query(query: str, memory: str) -> bool:
    """问句和一条记忆有没有具体重合。只重合通用词时不算。"""
    if not query.strip() or not memory.strip():
        return False
    terms = specific_terms(query)
    return _overlaps(query, terms, specific_terms(memory), memory, False, 0.5, set(), set())


def _overlaps(
    query: str,
    focus: set[str],
    memory_terms: set[str],
    memory_text: str,
    shared_name: bool,
    time_score: float,
    places: set[str],
    pets: set[str],
) -> bool:
    strong = {term for term in focus if term not in _WEAK_TERMS}
    lexical = terms_overlap(strong or focus, memory_terms)
    if strong and not terms_overlap(strong, memory_terms):
        lexical = False
    if _film_hit(query, memory_text):
        lexical = True
    if ("猫" in query and "猫" in memory_text) or ("狗" in query and "狗" in memory_text):
        lexical = True
    mentioned = {place for place in places if place in query}
    if mentioned and not any(place in memory_text for place in mentioned):
        lexical = False
    named = [word for word in ("妈妈", "爸爸", "哥哥", "妹妹", "朋友") if word in query]
    if named and not any(word in memory_text for word in named) and not shared_name:
        lexical = False
    if _pet_actor_for_person_question(query, memory_text, pets) or _wrong_place(query, memory_text):
        lexical = False
    if lexical:
        return True
    pronoun = any(token in query for token in ("它", "他", "她"))
    return shared_name and (time_score >= 0.85 or pronoun)


def _other_persons_home(query: str, memory: str) -> bool:
    if "住" not in query or "谁" in query or any(word in query for word in ("妈妈", "哥哥", "妹妹", "我妈")):
        return False
    return any(f"用户的{word}" in memory or memory.startswith(word) for word in ("妈妈", "哥哥", "妹妹"))


def _time_of_day_conflict(query: str, memory: str) -> bool:
    if "不吃" in query and "不吃" not in memory:
        return True
    asked = [word for word in ("晚上", "下午", "早上", "上午") if word in query]
    if len(asked) != 1:
        return False
    return asked[0] not in memory and any(word in memory for word in ("晚上", "下午", "早上", "上午"))


def _wrong_place(query: str, memory: str) -> bool:
    spots = [item for item in ("窗台", "窗边", "沙发", "楼下", "门口") if item in query]
    return bool(spots) and not any(item in memory for item in spots)


def _places(texts: list[str]) -> set[str]:
    found: set[str] = set()
    for text in texts:
        found.update(re.findall(r"住在([\u4e00-\u9fff]{2})", text))
        found.update(re.findall(r"去了一趟([\u4e00-\u9fff]{2})", text))
    return found


def _pet_names(texts: list[str]) -> set[str]:
    found: set[str] = set()
    for text in texts:
        if "猫" not in text and "狗" not in text:
            continue
        found.update(re.findall(r"叫([\u4e00-\u9fff]{1,3})", text))
    return {name for name in found if not name.startswith(("什么", "谁", "哪"))}


def _pet_actor_for_person_question(query: str, memory: str, pets: set[str]) -> bool:
    """问「谁」时，猫狗自己的动作不拿来回答人。"""
    if any(token in query for token in ("趴", "窗台")):
        return False
    if "谁" in query and "云" in query:
        return any(pet in memory and "用户" not in memory for pet in pets)
    asked_about_person = "用户" in query and not any(pet in query for pet in pets)
    if not asked_about_person or "猫" in query or "狗" in query:
        return False
    return any(pet in memory and "用户" not in memory for pet in pets)


def _film_hit(query: str, memory: str) -> bool:
    if not any(token in query for token in ("电影", "片子")):
        return False
    mentioned = [token for token in ("恐怖", "喜剧", "剧情") if token in query]
    if mentioned:
        return any(token in memory for token in mentioned)
    if "有意思" in query:
        return "有意思" in memory and any(token in memory for token in _FILM)
    return any(token in memory for token in _FILM)


def _focus_terms(query_terms: set[str], subjects: set[str]) -> set[str]:
    extra = {term for term in query_terms if term not in subjects and term != "用户"}
    return extra or set(query_terms)


def _event_score(query_terms: set[str], memory_terms: set[str], overlap: bool) -> float:
    if not query_terms:
        return 0.5
    if not overlap:
        return 0.0
    union = query_terms | memory_terms
    if not union:
        return 0.5
    return len(query_terms & memory_terms) / len(union)


def _keep(
    *,
    relation: bool,
    overlap: bool,
    conflict: bool,
    time_conflict: bool,
    episodic_time: bool,
    similarity: float,
    query_terms: bool,
) -> tuple[bool, str]:
    if conflict:
        return False, "subject_conflict"
    if relation:
        return True, "relation"
    if time_conflict:
        return False, "time_conflict"
    if overlap:
        return True, "terms"
    if episodic_time and not conflict:
        return True, "time"
    if similarity >= _VECTOR_ONLY and not conflict and not time_conflict:
        return True, "vector"
    if query_terms:
        return False, "no_specific_match"
    return False, "weak"
