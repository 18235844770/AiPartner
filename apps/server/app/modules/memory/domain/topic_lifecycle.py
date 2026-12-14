"""话题生命周期与准入。拒绝只按稳定身份解除，模糊相似只能拦截。"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from unicodedata import normalize

from app.modules.memory.domain.retrieval import topic_fragments

_ORDINARY_LIMIT = 32
_HELD = frozenset({"until_resume", "shelved"})
_REJECT_CUES = (
    "以后不要再提", "以后不要再聊", "以后别再提", "以后别再聊",
    "不要再提", "不要再聊", "以后别提", "以后别聊", "别再提", "别再聊", "不要提了", "别提了",
)
_CLOSE_CUES = ("这个话题到此为止", "不聊这个了", "先不聊这个")
_SHELVE_CUES = ("这个先放一放", "先放一放", "暂且不提", "先搁着")
_USER_ONLY_CUES = (
    "等我开口再聊", "等我说了再聊", "等我自己再说", "等我再说", "等我开口", "等我再提",
    "我说了再聊", "我提了再聊", "等我主动说",
)
_RESUME_CUES = ("你可以再提", "可以再提", "你可以再聊", "可以再聊", "恢复这个话题", "继续聊", "再聊聊")
_RESTRICTIVE_POLICIES = frozenset({"user_only", "user_reopen", "explicit_resume"})
_ANSWER_CUES = ("就回答一次", "就答一次", "就这一次", "先回答我")
_REPORTED = ("你说", "他说", "她说", "别人说", "刚才说", "所谓")
_HYPOTHESIS = ("如果", "假如", "要是", "万一", "倘若", "假设", "若是")
_NEGATION = ("不是让你", "不是要你", "我没说", "我没有说", "并不是", "并非", "别理解成", "不要理解成", "不是叫你")


class TopicAuthorization(StrEnum):
    NONE = "none"
    THIS_TURN_ANSWER = "this_turn_answer"
    EXPLICIT_RESUME = "explicit_resume"


@dataclass(frozen=True)
class TopicCommand:
    """明确的话题边界。只保留话题身份和原因码，不保留用户原句。"""

    kind: str
    target: str | None
    authorization: TopicAuthorization
    reason: str

    @property
    def explicit(self) -> bool:
        return self.kind != "none"


@dataclass(frozen=True)
class TopicAdmission:
    allowed: bool
    reason: str
    matched_key: str | None
    authorization: TopicAuthorization
    fuzzy: bool = False

    def public_dict(self) -> dict[str, object]:
        return {
            "allowed": self.allowed,
            "reason": self.reason,
            "matched_key": self.matched_key,
            "authorization": self.authorization.value,
            "fuzzy": self.fuzzy,
        }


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


def classify_topic_command(text: str, *, current_topic: str | None) -> TopicCommand:
    """从用户原文识别拒绝、暂搁、关闭、一次回答或明确恢复。"""
    chosen: TopicCommand | None = None
    answer = False
    for clause in _clauses(text):
        if _skipped(clause):
            continue
        if any(cue in clause and _cue_fits(clause, cue) for cue in _ANSWER_CUES):
            answer = True
        found = _first_cue(clause)
        if found is None:
            continue
        kind, cue = found
        target = _target(clause, cue, current_topic)
        if kind == "reject" and answer:
            chosen = TopicCommand("answer_once", target, TopicAuthorization.THIS_TURN_ANSWER, "answer_once")
        elif kind == "reject":
            chosen = TopicCommand("reject", target, TopicAuthorization.NONE, "reject_until_resume")
        elif kind == "close_topic":
            chosen = TopicCommand("close_topic", target, TopicAuthorization.NONE, "close_topic")
        elif kind == "user_only":
            chosen = TopicCommand("user_only", target, TopicAuthorization.NONE, "user_only")
        elif kind == "shelve":
            chosen = TopicCommand("shelve", target, TopicAuthorization.NONE, "shelve")
        elif kind == "resume":
            chosen = TopicCommand("resume", target, TopicAuthorization.EXPLICIT_RESUME, "explicit_resume")
    if chosen is not None:
        return chosen
    return TopicCommand("none", None, TopicAuthorization.NONE, "none")


def apply_topic_command(
    states: list[dict[str, object]], command: TopicCommand, now: datetime,
) -> list[dict[str, object]]:
    """把明确边界写入话题状态。没有可确定的话题身份时不新增。"""
    if not command.explicit or not command.target:
        return states
    key = semantic_key(command.target)
    if not key:
        return states
    rows = _rows(states)
    current = rows.get(key, {})
    if command.kind == "resume":
        if not current or not _held(current):
            return _trim(rows)
        rows[key] = {
            **current,
            "summary": command.target,
            "semantic_key": key,
            "status": "active",
            "restriction": None,
            "source": "user_boundary",
            "reason": "explicit_resume",
            "resume_policy": "natural",
            "last_transition_at": now.isoformat(),
            "last_user_engagement_at": now.isoformat(),
        }
        return _trim(rows)
    status = {
        "reject": "rejected",
        "answer_once": "rejected",
        "close_topic": "closed",
        "user_only": "dormant",
        "shelve": "dormant",
    }[command.kind]
    restriction = {"reject": "until_resume", "answer_once": "until_resume", "shelve": "shelved"}.get(command.kind)
    policy = {
        "reject": "explicit_resume",
        "answer_once": "explicit_resume",
        "close_topic": "user_reopen",
        "user_only": "user_only",
        "shelve": "explicit_resume",
    }[command.kind]
    rows[key] = {
        **current,
        "summary": command.target,
        "semantic_key": key,
        "status": status,
        "restriction": restriction,
        "resume_policy": policy,
        "source": "user_boundary",
        "reason": command.reason,
        "last_transition_at": now.isoformat(),
        "last_user_engagement_at": now.isoformat(),
        "mention_count": int(current.get("mention_count", 0)) + 1,
    }
    return _trim(rows)


def note_user_mention(
    states: list[dict[str, object]], label: str, now: datetime, *, locked_key: str | None = None,
) -> list[dict[str, object]]:
    """用户点名的已有话题记一次提及。拒绝和暂搁不会因此解除。"""
    key = semantic_key(label)
    rows = _rows(states)
    row = rows.get(key)
    if row is None or key == locked_key:
        return _trim(rows)
    mentioned = {
        **row,
        "mention_count": int(row.get("mention_count", 0)) + 1,
        "last_user_engagement_at": now.isoformat(),
        "last_transition_at": str(row.get("last_transition_at") or now.isoformat()),
    }
    if not _held(row) and (
        row.get("status") in {"dormant", "closed", "archived"}
        or row.get("resume_policy") in {"user_only", "user_reopen"}
    ):
        mentioned["status"] = "active"
        mentioned["restriction"] = None
        mentioned["resume_policy"] = "natural"
        mentioned["last_transition_at"] = now.isoformat()
    rows[key] = mentioned
    return _trim(rows)


def named_topics(text: str, states: list[dict[str, object]], *, skip_key: str | None = None) -> list[str]:
    """只认短句里能够对上的稳定标签，不用模糊重叠发现新话题。"""
    labels = [
        str(row.get("summary"))
        for row in states
        if isinstance(row, dict) and isinstance(row.get("summary"), str) and row.get("semantic_key") != skip_key
    ]
    found: list[str] = []
    for clause in _clauses(text):
        if _skipped(clause):
            continue
        compact = semantic_key(clause)
        for label in labels:
            key = semantic_key(label)
            if not key or key in {semantic_key(item) for item in found}:
                continue
            if compact == key or (label in clause and len(key) * 2 >= len(compact)):
                found.append(label)
    return found


def topic_admission(
    states: list[dict[str, object]],
    topic: str | None,
    *,
    authorization: TopicAuthorization = TopicAuthorization.NONE,
    topic_id: str | None = None,
) -> TopicAdmission:
    """优先用稳定编号、规范标签和已确认别名。模糊相似只拒绝候选，不能解除拒绝。"""
    exact = _exact_match(states, topic, topic_id)
    if exact is None:
        if authorization == TopicAuthorization.NONE and _fuzzy_restricted(states, topic):
            return TopicAdmission(False, "fuzzy_blocked", None, authorization, fuzzy=True)
        return TopicAdmission(True, "clear", None, authorization)
    key = str(exact.get("semantic_key") or "")
    if not _held(exact) and exact.get("status") not in {"closed", "archived"}:
        if exact.get("resume_policy") in {"user_only", "user_reopen"} and authorization != TopicAuthorization.EXPLICIT_RESUME:
            return TopicAdmission(False, str(exact.get("resume_policy")), key or None, authorization)
        if authorization == TopicAuthorization.EXPLICIT_RESUME and exact.get("resume_policy") in _RESTRICTIVE_POLICIES:
            return TopicAdmission(True, "resumed", key or None, authorization)
        return TopicAdmission(True, "clear", key or None, authorization)
    if _until_resume(exact):
        if authorization == TopicAuthorization.EXPLICIT_RESUME:
            return TopicAdmission(True, "resumed", key or None, authorization)
        if authorization == TopicAuthorization.THIS_TURN_ANSWER:
            return TopicAdmission(True, "answer_once", key or None, authorization)
        return TopicAdmission(False, "refused", key or None, authorization)
    if exact.get("restriction") == "shelved":
        if authorization == TopicAuthorization.EXPLICIT_RESUME:
            return TopicAdmission(True, "resumed", key or None, authorization)
        return TopicAdmission(False, "shelved", key or None, authorization)
    if exact.get("status") in {"closed", "archived"}:
        if exact.get("resume_policy") == "natural":
            return TopicAdmission(True, "clear", key or None, authorization)
        if authorization == TopicAuthorization.EXPLICIT_RESUME:
            return TopicAdmission(True, "resumed", key or None, authorization)
        return TopicAdmission(False, str(exact.get("status")), key or None, authorization)
    return TopicAdmission(True, "clear", key or None, authorization)


def restriction_labels(states: list[dict[str, object]] | object) -> list[str]:
    if not isinstance(states, list):
        return []
    labels: list[str] = []
    for row in states:
        if not isinstance(row, dict) or not _limits_prompt(row):
            continue
        label = row.get("summary")
        if isinstance(label, str) and label.strip() and label.strip() not in labels:
            labels.append(label.strip())
    return labels


def evidence_blocked(fact: str, states: list[dict[str, object]], command: TopicCommand) -> bool:
    """本轮引用会重新带出被限制话题时丢掉引用。一次回答只放行点名的那一个。"""
    admission = topic_admission(states, fact, authorization=TopicAuthorization.NONE)
    if admission.allowed:
        return False
    target = semantic_key(command.target or "")
    if command.authorization != TopicAuthorization.NONE and target and target in semantic_key(fact):
        return False
    return True


def explicit_topic_block(
    states: list[dict[str, object]],
    *texts: str | None,
    authorization: TopicAuthorization = TopicAuthorization.NONE,
    authorized_target: str | None = None,
) -> str | None:
    """发送前只阻断明确命中。模糊相似不在这里拒发。授权只放行一个目标。"""
    allowed_key = semantic_key(authorized_target or "")
    for text in texts:
        if not text:
            continue
        pieces = [text, *_clauses(text)]
        for piece in pieces:
            admission = topic_admission(states, piece, authorization=TopicAuthorization.NONE, topic_id=piece)
            if admission.allowed or admission.fuzzy or admission.reason != "refused":
                continue
            if _authorization_covers(states, admission.matched_key, allowed_key, authorization):
                continue
            return "topic_refused"
        for row in states:
            if not isinstance(row, dict) or not _until_resume(row):
                continue
            if not _explicit_name_in(row, text):
                continue
            if _row_authorized(row, allowed_key, authorization):
                continue
            return "topic_refused"
    return None


def _identity_keys(row: dict[str, object]) -> set[str]:
    keys: set[str] = set()
    for raw in (row.get("semantic_key"), row.get("summary")):
        key = semantic_key(str(raw or ""))
        if key:
            keys.add(key)
    aliases = row.get("aliases")
    if isinstance(aliases, list):
        for item in aliases:
            key = semantic_key(str(item))
            if len(key) >= 2:
                keys.add(key)
    return keys


def _explicit_name_in(row: dict[str, object], text: str) -> bool:
    compact = semantic_key(text)
    if len(compact) < 2:
        return False
    return any(key in compact for key in _identity_keys(row) if len(key) >= 2)


def _row_authorized(
    row: dict[str, object],
    allowed_key: str,
    authorization: TopicAuthorization,
) -> bool:
    return authorization != TopicAuthorization.NONE and bool(allowed_key) and allowed_key in _identity_keys(row)


def _authorization_covers(
    states: list[dict[str, object]],
    matched_key: str | None,
    allowed_key: str,
    authorization: TopicAuthorization,
) -> bool:
    if authorization == TopicAuthorization.NONE or not allowed_key or not matched_key:
        return False
    if allowed_key == matched_key:
        return True
    for row in states:
        if isinstance(row, dict) and str(row.get("semantic_key") or "") == matched_key:
            return _row_authorized(row, allowed_key, authorization)
    return False


def topic_expressed(label: str, content: str) -> bool:
    """首泡文本能够明确归入已核准标签时才算表达了这个话题。"""
    key = semantic_key(label)
    if len(key) < 2 or _looks_like_uuid(label):
        return False
    return label in content


def transition_topics(
    states: list[dict[str, object]], previous: str | None, current: str | None,
    transition: str | None, now: datetime, *, user_spoke: bool = False,
    rejected: bool = False, authorization: str = "none",
) -> list[dict[str, object]]:
    rows = _rows(states)
    for row in rows.values():
        if row.get("restriction") in _HELD:
            continue
        timestamp = row.get("last_transition_at")
        if row.get("status") in {"dormant", "closed"} and isinstance(timestamp, str):
            if now - datetime.fromisoformat(timestamp) > timedelta(days=30):
                row["status"] = "archived"
    if previous and (transition == "close" or (current is not None and previous != current)):
        key = semantic_key(previous)
        existing = rows.get(key, {})
        if not _until_resume(existing) and not _keeps_pause(existing):
            status = "rejected" if rejected else "closed" if transition == "close" else "dormant"
            policy = "explicit_resume" if rejected else "user_reopen" if transition == "close" else "natural"
            rows[key] = {
                **existing, "summary": previous, "semantic_key": key,
                "status": status, "resume_policy": policy, "last_transition_at": now.isoformat(),
                **({"restriction": "until_resume", "source": "user_boundary", "reason": "reject_until_resume"} if rejected else {}),
            }
    if current:
        key = semantic_key(current)
        row = rows.get(key, {})
        if _companion_blocked(row) and authorization != TopicAuthorization.EXPLICIT_RESUME.value:
            if user_spoke and _user_can_reopen(row):
                rows[key] = _activate(row, current, key, now, user_spoke=True)
            elif row:
                stamp = "last_user_engagement_at" if user_spoke else "last_companion_mention_at"
                rows[key] = {
                    **row,
                    "mention_count": int(row.get("mention_count", 0)) + (1 if user_spoke else 0),
                    stamp: now.isoformat(),
                }
        else:
            if authorization == TopicAuthorization.EXPLICIT_RESUME.value:
                row = {**row, "restriction": None, "resume_policy": "natural"}
            rows[key] = _activate(row, current, key, now, user_spoke=user_spoke)
    return _trim(rows)


def _rows(states: list[dict[str, object]]) -> dict[str, dict[str, object]]:
    return {str(row["semantic_key"]): dict(row) for row in states if isinstance(row, dict) and row.get("semantic_key")}


def _trim(rows: dict[str, dict[str, object]]) -> list[dict[str, object]]:
    ordered = sorted(rows.values(), key=lambda row: str(row.get("last_transition_at", "")))
    held = [row for row in ordered if _held(row)]
    ordinary = [row for row in ordered if not _held(row)][-_ORDINARY_LIMIT:]
    keep = {str(row.get("semantic_key")) for row in [*held, *ordinary]}
    return [row for row in ordered if str(row.get("semantic_key")) in keep]


def _held(row: dict[str, object]) -> bool:
    return _until_resume(row) or row.get("restriction") == "shelved"


def _until_resume(row: dict[str, object]) -> bool:
    return row.get("status") == "rejected" or row.get("restriction") == "until_resume"


def _exact_match(
    states: list[dict[str, object]], topic: str | None, topic_id: str | None,
) -> dict[str, object] | None:
    wanted_id = (topic_id or "").strip()
    wanted_key = semantic_key(topic or "")
    if wanted_id:
        for row in states:
            if isinstance(row, dict) and str(row.get("topic_id") or "") == wanted_id:
                return row
    if not wanted_key:
        return None
    for row in states:
        if not isinstance(row, dict):
            continue
        if str(row.get("semantic_key") or "") == wanted_key:
            return row
        aliases = row.get("aliases")
        if isinstance(aliases, list) and wanted_key in {str(item) for item in aliases}:
            return row
    return None


def _fuzzy_restricted(states: list[dict[str, object]], topic: str | None) -> bool:
    text = (topic or "").strip()
    key = semantic_key(text)
    if len(key) < 2:
        return False
    for row in states:
        if not isinstance(row, dict) or not _blocks_initiative(row):
            continue
        label = str(row.get("summary") or "")
        label_key = semantic_key(label)
        if not label_key:
            continue
        if label_key != key and (label_key in key or key in label_key or same_topic(text, label)):
            return True
    return False


def _limits_prompt(row: dict[str, object]) -> bool:
    if row.get("status") == "active":
        return False
    if _until_resume(row) or row.get("restriction") == "shelved":
        return True
    if row.get("resume_policy") in {"user_only", "user_reopen"}:
        return True
    return row.get("status") == "closed" or (
        row.get("status") == "archived" and row.get("resume_policy") != "natural"
    )


def _keeps_pause(row: dict[str, object]) -> bool:
    if not row:
        return False
    if row.get("restriction") == "shelved" or row.get("resume_policy") in _RESTRICTIVE_POLICIES:
        return True
    return False


def _companion_blocked(row: dict[str, object]) -> bool:
    if not row:
        return False
    if _held(row) or row.get("resume_policy") in _RESTRICTIVE_POLICIES:
        return True
    return row.get("status") in {"closed", "archived"} and row.get("resume_policy") != "natural"


def _user_can_reopen(row: dict[str, object]) -> bool:
    if not row or _held(row) or row.get("resume_policy") == "explicit_resume":
        return False
    return row.get("resume_policy") in {"user_only", "user_reopen"} or row.get("status") in {
        "closed", "dormant", "archived",
    }


def _activate(
    row: dict[str, object], label: str, key: str, now: datetime, *, user_spoke: bool,
) -> dict[str, object]:
    updated = {
        **row,
        "summary": label,
        "semantic_key": key,
        "status": "active",
        "resume_policy": "natural",
        "last_transition_at": now.isoformat(),
        "mention_count": int(row.get("mention_count", 0)) + 1,
        ("last_user_engagement_at" if user_spoke else "last_companion_mention_at"): now.isoformat(),
    }
    if not _until_resume(row):
        updated["restriction"] = None
    return updated


def _blocks_initiative(row: dict[str, object]) -> bool:
    if row.get("resume_policy") == "natural" and row.get("status") == "archived":
        return False
    if row.get("resume_policy") in _RESTRICTIVE_POLICIES:
        return True
    return _held(row) or row.get("status") in {"closed", "archived"}


def _clauses(text: str) -> list[str]:
    compact = text.strip()
    if not compact:
        return []
    pieces: list[str] = []
    buffer = ""
    for char in compact:
        buffer += char
        if char in "。！？!?；;，,\n":
            piece = buffer.strip(" 。！？!?；;，,\n")
            if piece:
                pieces.append(piece)
            buffer = ""
    tail = buffer.strip(" 。！？!?；;，,\n")
    if tail:
        pieces.append(tail)
    return pieces


def _skipped(clause: str) -> bool:
    for cue in (*_REJECT_CUES, *_CLOSE_CUES, *_USER_ONLY_CUES, *_SHELVE_CUES, *_RESUME_CUES):
        index = clause.find(cue)
        if index < 0:
            continue
        head = clause[:index]
        if any(marker in head for marker in (*_NEGATION, *_HYPOTHESIS, *_REPORTED)):
            return True
    if any(mark in clause for mark in "「」“”\"'"):
        return True
    return False


def _cue_fits(clause: str, cue: str) -> bool:
    compact = semantic_key(clause)
    cue_key = semantic_key(cue)
    return bool(cue_key) and len(cue_key) * 2 >= len(compact)


def _first_cue(clause: str) -> tuple[str, str] | None:
    for kind, cues in (
        ("reject", _REJECT_CUES),
        ("close_topic", _CLOSE_CUES),
        ("user_only", _USER_ONLY_CUES),
        ("shelve", _SHELVE_CUES),
        ("resume", _RESUME_CUES),
    ):
        for cue in cues:
            if cue in clause and _cue_fits(clause, cue):
                return kind, cue
    return None


def _target(clause: str, cue: str, current_topic: str | None) -> str | None:
    remainder = clause.replace(cue, "", 1)
    for suffix in ("这个话题", "这件事", "那件事", "的事", "这个", "那个"):
        remainder = remainder.replace(suffix, "")
    remainder = remainder.strip(" ，,。！？!?的了吧啊呀呢 ")
    key = semantic_key(remainder)
    if len(key) < 2:
        return current_topic.strip() if isinstance(current_topic, str) and current_topic.strip() else None
    if len(key) > 32:
        return None
    return remainder


def _looks_like_uuid(value: str) -> bool:
    text = value.strip()
    if len(text) != 36:
        return False
    return text.count("-") == 4
