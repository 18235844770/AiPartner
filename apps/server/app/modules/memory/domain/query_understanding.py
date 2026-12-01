"""把问句拆成主体、时间和事件词。只使用规则，不调用模型。"""

import re
from dataclasses import dataclass

_CALLED = re.compile(r"叫([\u4e00-\u9fff]{1,4})")
_ACTOR = re.compile(
    r"([\u4e00-\u9fff]{2,3})(?=一直|昨天|今天|上午|下午|早上|晚上|比|会|喜欢|觉得|上周|这学期|在家|在楼下|在门口|在沙发|在窗)"
)
_PRONOUNS = ("它", "他", "她", "这个", "那件事", "上次说的", "前面提到的")
_PARTICLE_PREFIX = set("的了在是有和就也都很太更最会要想让给从到对跟去来过着哪午天今昨上下早晚友家")
_SINGLE_SKIP = set("的了吗呢吧啊呀哦在是有和与或被把就也都很太更最会要想让给从到对跟去来过着叫不没而及或它他她")

TIME_WORDS = frozenset({
    "今天", "昨天", "明天", "上午", "下午", "晚上", "早上", "最近", "近期",
    "之前", "以前", "以后", "上周", "本周", "下周", "上个月", "去年", "现在",
    "今晚", "昨夜", "昨晚",
})
GENERIC_WORDS = TIME_WORDS | frozenset({
    "用户", "事情", "什么", "怎么", "为什么", "这个", "那个", "一下", "还是",
    "觉得", "有点", "一直", "没有", "不是", "可以", "自己", "我们", "你们",
    "他们", "时候", "已经", "然后", "因为", "所以", "如果", "但是", "一个",
    "里面", "外面", "那里", "这里", "知道", "记得", "说过", "提到", "发生",
    "干嘛", "干什么", "做什么", "怎么样", "怎样", "哪天", "哪里", "哪个",
    "哪些", "多少", "会不会", "有没有", "是不是", "什么时候", "怎么了",
})
ACTIONS = ("趴", "躺", "吃", "喝", "看", "睡", "跑", "玩", "听", "读", "浇", "追", "跳", "怕", "住", "加班", "开会")
_SYNONYMS = (frozenset({"来", "到"}),)
_DAY = frozenset({"今天", "昨天", "明天", "上周", "上个月", "去年", "以前", "现在", "最近"})


@dataclass(frozen=True)
class ParsedQuery:
    subjects: frozenset[str]
    time_labels: frozenset[str]
    terms: frozenset[str]
    intent: str
    reference_unresolved: bool


def memory_names(content: str, stored_subject: str | None = None) -> set[str]:
    """从正文里找出明确出现的主体。认不出时不补一个猜测的名字。"""
    names: set[str] = set()
    if stored_subject and stored_subject.strip():
        names.add(stored_subject.strip())
    if "用户" in content:
        names.add("用户")
    for kinship in ("妈妈", "爸爸", "哥哥", "妹妹", "朋友"):
        if kinship in content:
            names.add(kinship)
    for match in _CALLED.finditer(content):
        called = match.group(1)
        if called.startswith(("什么", "谁", "哪", "咋")):
            continue
        names.add(called)
    for match in _ACTOR.finditer(content):
        token = _clean_actor(match.group(1))
        if len(token) >= 2 and token not in GENERIC_WORDS and "一直" not in token and not any(action in token for action in ACTIONS):
            names.add(token)
    return names


def time_labels(text: str) -> set[str]:
    found = {token for token in TIME_WORDS if token in text}
    if "今天下午" in text or "今天早上" in text or "今天上午" in text:
        found.add("今天")
    if "昨天下午" in text or "昨天上午" in text or "昨晚" in text:
        found.add("昨天")
    return found


def specific_terms(text: str) -> set[str]:
    """保留名字、动作，以及去掉通用词之后的二字片段。"""
    terms = {name for name in memory_names(text) if name != "用户"}
    cleaned = text
    for word in sorted(GENERIC_WORDS, key=len, reverse=True):
        cleaned = cleaned.replace(word, " ")
    for piece in re.findall(r"[\u4e00-\u9fff]{2,}", cleaned):
        if piece in GENERIC_WORDS or piece in terms:
            continue
        if len(piece) == 2 and not _glued(piece):
            terms.add(piece)
            continue
        for index in range(len(piece) - 1):
            gram = piece[index : index + 2]
            if gram not in GENERIC_WORDS and not _glued(gram):
                terms.add(gram)
    for action in ACTIONS:
        if action in text:
            terms.add(action)
    return terms


def terms_overlap(left: set[str], right: set[str]) -> bool:
    if left & right:
        return True
    return any(_synonym_hit(group, left) and _synonym_hit(group, right) for group in _SYNONYMS)


def _synonym_hit(group: frozenset[str], terms: set[str]) -> bool:
    for term in terms:
        for word in group:
            if word == "来" and "过来" in term:
                continue
            if word in term:
                return True
    return False


def parse_query(
    query: str,
    known_names: set[str],
    context_texts: list[str] | None = None,
    memory_texts: list[str] | None = None,
) -> ParsedQuery:
    subjects: set[str] = set()
    for name in sorted(known_names, key=len, reverse=True):
        if name != "用户" and name and name in query:
            subjects.add(name)
    if re.search(r"我|我们|我家", query):
        subjects.add("用户")
    called = _called_person(query, memory_texts or [])
    if called:
        subjects.add(called)
    reference = _resolve_pronoun(query, known_names, context_texts or [], memory_texts or [])
    has_pronoun = any(token in query for token in _PRONOUNS)
    if reference:
        subjects.add(reference)
    terms = specific_terms(query)
    if reference:
        terms.add(reference)
    return ParsedQuery(
        subjects=frozenset(subjects),
        time_labels=frozenset(time_labels(query)),
        terms=frozenset(terms),
        intent=_intent(query),
        reference_unresolved=has_pronoun and reference is None and not (subjects - {"用户"}),
    )


def time_alignment(query_times: set[str], memory_times: set[str], episodic_hit: bool) -> tuple[float, bool]:
    """没有时间限制时给中性分。两边都写了不同的日期才算冲突。"""
    if episodic_hit:
        return 1.0, False
    if not query_times:
        return 0.5, False
    if not memory_times:
        return 0.4, False
    query_days = query_times & _DAY
    memory_days = memory_times & _DAY
    if query_days and memory_days and not (query_days & memory_days):
        if query_days <= {"最近"} or memory_days <= {"最近"}:
            return 0.6, False
        return 0.0, True
    if not query_days and memory_days & {"昨天", "上周", "上个月", "去年", "以前"}:
        return 0.35, False
    if query_times & memory_times:
        return 1.0, False
    return 0.4, False


def subject_alignment(query_subjects: set[str], memory_subjects: set[str]) -> tuple[float, bool]:
    """一边没有主体时保持未知，不把未知记成冲突。"""
    if not query_subjects or not memory_subjects:
        return 0.5, False
    shared = query_subjects & memory_subjects
    if not shared:
        return 0.0, True
    specific = shared - {"用户"}
    if specific or "用户" not in query_subjects:
        return 1.0, False
    if query_subjects - {"用户"}:
        return 0.45, False
    return 1.0, False


def _called_person(query: str, memory_texts: list[str]) -> str | None:
    kind = next((word for word in ("猫", "狗", "妹妹", "妈妈", "哥哥") if word in query), None)
    if kind is None:
        return None
    called = {
        match.group(1)
        for text in memory_texts
        if kind in text
        for match in _CALLED.finditer(text)
        if not match.group(1).startswith(("什么", "谁", "哪", "咋"))
    }
    if len(called) == 1:
        return next(iter(called))
    return None


def _resolve_pronoun(
    query: str,
    known_names: set[str],
    context_texts: list[str],
    memory_texts: list[str],
) -> str | None:
    if not any(token in query for token in _PRONOUNS):
        return None
    named = [name for name in known_names if name != "用户" and name in query]
    if len(set(named)) == 1:
        return named[0]
    if len(set(named)) > 1:
        return None
    species = next((word for word in ("猫", "狗", "妹妹", "妈妈", "哥哥") if word in query), None)
    if species is not None:
        called = {
            match.group(1)
            for text in memory_texts
            if species in text
            for match in _CALLED.finditer(text)
        }
        if len(called) == 1:
            return next(iter(called))
        return None
    for text in reversed(context_texts):
        hits = {name for name in known_names if name != "用户" and name in text}
        if len(hits) == 1:
            return next(iter(hits))
        if len(hits) > 1:
            return None
    return None


def _intent(query: str) -> str:
    identity = any(token in query for token in ("叫什么", "名字", "是谁", "谁"))
    event = any(token in query for token in ("在干", "干什么", "做什么", "做了", "发生", "在做", "干嘛"))
    if identity and event:
        return "general"
    if identity:
        return "identity"
    if any(token in query for token in ("喜欢", "最爱", "偏好", "怕", "不吃")):
        return "preference"
    if event:
        return "event"
    return "general"


def _glued(token: str) -> bool:
    if any(word in token for word in ("来", "到", "叫")):
        return False
    return any(char in "的了在是有和就也都很" for char in token)


def _clean_actor(token: str) -> str:
    while len(token) > 2 and token[0] in _PARTICLE_PREFIX:
        token = token[1:]
    return token
