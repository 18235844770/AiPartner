"""检索解析和排序不依赖数据库，也不调用向量模型。"""

from app.modules.memory.domain.query_understanding import memory_names, parse_query
from app.modules.memory.domain.ranking import RankMemory, rank_memories

WINDOW = "今天下午核桃一直趴在窗台上看云"
CLOUDS = "用户今天下午看了会儿云，没干别的事"
NAME = "用户家的猫叫核桃"
HORROR = "用户觉得恐怖片最有意思"
TEA = "用户喜欢喝茶"
RUN = "用户每周三晚上跑步"


def _memory(memory_id: str, content: str, similarity: float = 0.0, **kwargs: object) -> RankMemory:
    values = {
        "memory_id": memory_id,
        "content": content,
        "subject": None,
        "similarity": similarity,
        "relation": False,
        "episodic_time": False,
    }
    values.update(kwargs)
    return RankMemory(**values)  # type: ignore[arg-type]


def _ids(query: str, memories: list[RankMemory], context: list[str] | None = None) -> list[str]:
    return [item.memory_id for item in rank_memories(query, memories, context_texts=context)]


def test_cat_afternoon_prefers_the_cat_over_the_user() -> None:
    memories = [
        _memory("clouds", CLOUDS, 0.80),
        _memory("window", WINDOW, 0.70),
        _memory("name", NAME, 0.40),
    ]
    assert _ids("核桃下午在干什么", memories)[0] == "window"
    assert "clouds" not in _ids("核桃下午在干什么", memories)


def test_generic_user_word_does_not_pull_every_memory() -> None:
    memories = [
        _memory("horror", HORROR, 0.74),
        _memory("clouds", CLOUDS, 0.60),
        _memory("run", RUN, 0.58),
        _memory("tea", TEA, 0.57),
    ]
    found = _ids("用户喜欢什么电影", memories)
    assert found[0] == "horror"
    assert "clouds" not in found
    assert "run" not in found


def test_unrelated_question_can_return_nothing() -> None:
    memories = [_memory("name", NAME, 0.61), _memory("horror", HORROR, 0.50)]
    assert _ids("用户的车是什么颜色", memories) == []
    assert _ids("核桃会不会游泳", memories) == []


def test_pronoun_uses_context_and_stays_open_when_ambiguous() -> None:
    memories = [
        _memory("window", WINDOW, 0.66),
        _memory("dog", "今天下午豆豆在楼下追球", 0.66),
    ]
    assert _ids("它下午在干什么", memories, ["今天说到核桃"])[0] == "window"
    assert "dog" not in _ids("它下午在干什么", memories, ["今天说到核桃"])
    found = set(_ids("它下午在干什么", memories, ["核桃和豆豆都出门了"]))
    assert found != {"window"}
    assert found != {"dog"}


def test_names_come_from_the_sentence_without_a_stored_subject() -> None:
    assert "核桃" in memory_names(WINDOW, None)
    assert "用户" in memory_names(CLOUDS, None)
    assert "核桃" in memory_names(NAME, None)
    parsed = parse_query("核桃下午在干什么", {"核桃", "用户"}, None, [WINDOW, CLOUDS])
    assert "核桃" in parsed.subjects
    assert parsed.intent == "event"
    unresolved = parse_query("它趴着看外面", {"核桃"}, None, [WINDOW])
    assert unresolved.reference_unresolved is True
