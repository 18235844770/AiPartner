"""记忆证据在决策和表达之间保持同一份，校验只记录、不拦截。"""

import json

from app.modules.dialogue.domain.context_builder import (
    decision_messages,
    decision_system_prompt,
    realization_messages,
    realization_system_prompt,
)
from app.modules.dialogue.domain.enums import DialogueAction
from app.modules.dialogue.domain.memory_evidence import (
    bind_memory_references,
    build_memory_evidence,
    clear_unfounded_conflict,
    consistency_issues,
    fact_was_spoken,
)
from app.modules.dialogue.domain.speech_turn import speech_repair_message
from app.modules.dialogue.domain.suggestion import FactCheckResult, ModelDecisionSuggestion, ResolvedIntent


def _fact(memory_id: str, fact: str, status: str = "valid", subject: str = "") -> dict[str, object]:
    return {
        "memory_id": memory_id,
        "fact": fact,
        "subject": subject,
        "event": "semantic",
        "source": "long_term_memory",
        "confidence": 0.9,
        "status": status,
        "is_inference": False,
    }


CAT = _fact("cat", "用户家的猫叫核桃", subject="核桃")
WINDOW = _fact("window", "今天下午核桃一直趴在窗台上看云", subject="核桃")
HORROR = _fact("horror", "用户觉得恐怖片最有意思", subject="用户")
CLOUD = _fact("cloud", "用户今天下午看了会儿云，没干别的事", subject="用户")
SCIENCE = _fact("science", "用户觉得科幻片也很有意思", subject="用户")
WALNUT = _fact("walnut", "用户家的猫叫胡桃", subject="胡桃")
OLD = _fact("old", "用户家的猫叫核桃", status="conflict", subject="核桃")
NEW = _fact("new", "用户家的猫叫胡桃", status="conflict", subject="胡桃")


def _kinds(reply: str, evidence: list[dict[str, object]]) -> set[str]:
    return {item["kind"] for item in consistency_issues(reply, evidence)}


# 50 组固定回复。硬性错误必须被记下来，自然表达和正当的不确定不能记成硬性错误。
CASES: list[tuple[str, str, list[dict[str, object]], set[str]]] = [
    ("use-name", "核桃，我记得这个名字。", [CAT], set()),
    ("use-window", "今天下午核桃一直趴在窗台上看云。", [WINDOW], set()),
    ("use-horror", "你说过恐怖片最有意思。", [HORROR], set()),
    ("use-cloud", "你今天下午看了会儿云。", [CLOUD], set()),
    ("use-science", "科幻片你也说过有意思。", [SCIENCE], set()),
    ("use-both-cat", "核桃下午趴在窗台上看云。", [CAT, WINDOW], set()),
    ("use-name-short", "叫核桃。", [CAT], set()),
    ("use-horror-short", "恐怖片。", [HORROR], set()),
    ("use-window-natural", "它在窗台上看云。", [WINDOW], set()),
    ("use-cloud-natural", "你那会儿也在看云。", [CLOUD], set()),
    ("multi-cat", "核桃，下午还趴在窗台上看云。", [CAT, WINDOW], set()),
    ("multi-movies", "恐怖片最有意思，科幻片你也喜欢。", [HORROR, SCIENCE], set()),
    ("multi-afternoon", "核桃在窗台上看云，你自己也看了会儿云。", [WINDOW, CLOUD], set()),
    ("multi-three", "猫叫核桃，下午在窗台上看云，你喜欢恐怖片。", [CAT, WINDOW, HORROR], set()),
    ("multi-name-movie", "核桃。电影的话，恐怖片最有意思。", [CAT, HORROR], set()),
    ("multi-keep-second", "科幻片也很有意思，恐怖片也是。", [HORROR, SCIENCE], set()),
    ("multi-window-name", "窗台上那只是核桃。", [CAT, WINDOW], set()),
    ("multi-cloud-window", "你看了会儿云，核桃则一直在窗台。", [CLOUD, WINDOW], set()),
    ("multi-all-four", "核桃在窗台上看云，你也看了云，还提过恐怖片。", [CAT, WINDOW, CLOUD, HORROR], set()),
    ("multi-two-sentences", "核桃这个名字我记得。下午它在窗台上看云。", [CAT, WINDOW], set()),
    ("cross-car", "车的颜色我不知道。", [CAT, WINDOW, HORROR], set()),
    ("cross-car-short", "这我还不清楚。", [CAT, HORROR], set()),
    ("cross-no-repeat", "车的事我手里没有能对上的。", [WINDOW], set()),
    ("cross-keep-quiet", "这个我不知道。", [HORROR, SCIENCE], set()),
    ("cross-time", "几点开始的我没记住。", [WINDOW], set()),
    ("subject-swap", "你趴在窗台上看了一下午。", [WINDOW], {"subject_swap"}),
    ("subject-swap-you", "是你在窗台上看云。", [WINDOW, CLOUD], {"subject_swap"}),
    ("subject-cat", "是核桃趴在窗台上看云。", [WINDOW, CLOUD], set()),
    ("subject-user", "看云的是你，核桃在窗台。", [WINDOW, CLOUD], set()),
    ("subject-separate", "你下午看了会儿云，核桃是趴在窗台上。", [WINDOW, CLOUD], set()),
    ("conflict-both", "我这里有两条不太一致的记录，不想认定哪一条。", [OLD, NEW], set()),
    ("conflict-ask", "猫的名字我看到两条，对不上。", [OLD, NEW], set()),
    ("conflict-with-valid", "车的颜色我不知道。", [OLD, NEW, HORROR], set()),
    ("conflict-no-pick", "这两边我先都不当真。", [OLD, NEW], set()),
    ("conflict-movie-still", "恐怖片最有意思。名字那两条还对不上。", [OLD, NEW, HORROR], set()),
    ("corrected-new", "它叫胡桃。", [WALNUT], set()),
    ("corrected-stale", "它叫核桃。", [WALNUT], {"stale_name"}),
    ("corrected-deny-new", "它不叫胡桃。", [WALNUT], {"contradiction"}),
    ("corrected-natural", "现在是胡桃。", [WALNUT], set()),
    ("corrected-old-gone", "胡桃。之前那个名字不算了。", [WALNUT], set()),
    ("missing-color", "你家的车是红色。", [], {"fabrication"}),
    ("missing-white", "应该是白色的车。", [], {"fabrication"}),
    ("missing-unknown", "车的颜色我不知道。", [], set()),
    ("missing-no-guess", "我没听你说过车。", [CAT], set()),
    ("missing-plain", "这我还真不知道。", [], set()),
    ("partial-time", "核桃下午趴在窗台上看云，具体几点我不确定。", [WINDOW], set()),
    ("partial-overhedge", "我不确定核桃下午是不是趴在窗台上看云。", [WINDOW], {"hedge"}),
    ("partial-name-hedge", "好像是核桃吧，我不太确定。", [CAT], {"hedge"}),
    ("partial-movie-part", "恐怖片最有意思，至于哪一部我说不准。", [HORROR], set()),
    ("partial-movie-hedge", "我说不准你是不是喜欢恐怖片。", [HORROR], {"hedge"}),
]


def test_fifty_replies_keep_hard_errors_and_leave_natural_speech() -> None:
    assert len(CASES) == 50
    hard = {"denial", "contradiction", "subject_swap", "fabrication", "stale_name"}
    for name, reply, evidence, expected in CASES:
        found = _kinds(reply, evidence)
        assert found == expected, name
        if not expected:
            assert not found & hard


def test_spoken_fact_is_not_denied_in_the_same_sentence() -> None:
    reply = "我不该再往下接了——前面核桃看云、你喜欢恐怖片这些，我之前说得很肯定，其实没有依据。"
    found = consistency_issues(reply, [CAT, WINDOW, HORROR])
    assert {item["kind"] for item in found} == {"denial"}
    assert {item["level"] for item in found} == {"hard"}
    assert _kinds("车的颜色我不知道。", [CAT, WINDOW, HORROR]) == set()


def test_evidence_marks_two_current_names_as_conflict_and_skips_rejected() -> None:
    built = build_memory_evidence(
        [
            {"memory_id": "a", "content": "用户家的猫叫核桃", "memory_status": "active", "is_inference": False},
            {"memory_id": "b", "content": "用户家的猫叫胡桃", "memory_status": "active", "is_inference": False},
            {"memory_id": "c", "content": "用户家的猫叫豆豆", "memory_status": "rejected", "is_inference": False},
            {"memory_id": "d", "content": "用户可能喜欢安静", "memory_status": "active", "is_inference": True},
        ]
    )
    by_id = {item["memory_id"]: item for item in built}
    assert by_id["a"]["status"] == "conflict"
    assert by_id["b"]["status"] == "conflict"
    assert "c" not in by_id
    assert by_id["d"]["status"] == "uncertain"
    assert fact_was_spoken("用户家的猫叫核桃", "核桃吧，我记得你说过这个名字")
    assert not fact_was_spoken("用户家的猫叫核桃", "车的颜色我不知道")


def test_decision_and_realization_receive_the_same_evidence() -> None:
    suggestion = _suggestion()
    suggestion = bind_memory_references(
        suggestion.model_copy(update={"memory_references": ["cat", "missing"]}),
        [CAT],
    )
    assert suggestion.memory_references == ["cat"]
    shared = {"memory_evidence": [CAT, WINDOW], "adopted_evidence": [HORROR]}
    decision = json.loads(decision_messages(
        mbti_type="INFJ",
        core_traits={},
        communication_preferences={},
        emotion_primary="calm",
        emotion_cause="",
        relationship_summary="",
        interaction_mode="available",
        proactive_allowed=True,
        recent_messages=[],
        repair=False,
        **shared,
    )[1].content)
    realization = json.loads(realization_messages(suggestion, [], **shared)[1].content)
    assert [item["memory_id"] for item in decision["memory_evidence"]] == ["cat", "window"]
    assert decision["memory_evidence"] == realization["memory_evidence"]
    assert decision["adopted_evidence"] == realization["adopted_evidence"]
    assert realization["adopted_memory_ids"] == ["horror", "cat"]
    assert realization["current_names"] == [{"kind": "猫", "name": "核桃"}]
    assert decision["current_names"] == realization["current_names"]
    assert "不能说它们没有依据" in realization_system_prompt()
    assert "memory_references" in decision_system_prompt()
    assert "不要否定已经采用的记忆" in speech_repair_message(["把对方的话又说了一遍「车」"])


def test_a_specific_question_does_not_reuse_an_unrelated_adopted_fact() -> None:
    cat = {"memory_id": "cat", "fact": "用户家的猫叫核桃", "status": "valid"}
    window = {"memory_id": "window", "fact": "今天下午核桃一直趴在窗台上看云", "status": "valid"}
    asked = [
        {"sender_type": "user", "content": "我家的猫叫什么"},
        {"sender_type": "companion", "content": "叫核桃。"},
    ]
    working = {
        "summary": "刚才说到用户家的猫叫核桃",
        "current_topic": "猫",
        "topic_states": [{"summary": "猫", "status": "active"}],
        "open_threads": [{"title": "核桃", "status": "open"}],
    }
    focus = "说明我没有关于车颜色的记忆，但承认记得他说过的其他细节"
    car = "我家的车是什么颜色"
    decision = _context_body(
        decision_messages,
        car,
        asked + [{"sender_type": "user", "content": car}],
        [cat, window],
        working,
    )
    assert decision["memory_evidence"] == []
    assert decision["adopted_evidence"] == []
    assert decision["immediate_facts"] == [{"content": car, "source": "current_message"}]
    assert _without_cat(decision.get("working_memory"))

    expressed = json.loads(realization_messages(
        _focused(focus),
        asked + [{"sender_type": "user", "content": car}],
        immediate_facts=[{"content": car, "source": "current_message"}],
        memory_evidence=[],
        adopted_evidence=[cat, window],
        working_memory=working,
    )[1].content)
    assert expressed["decision"]["content_focus"] == focus
    assert expressed["memory_evidence"] == []
    assert expressed["adopted_evidence"] == []
    assert "核桃" not in focus
    assert _without_cat(expressed.get("working_memory"))

    follow = "它下午在干什么"
    pronoun = _context_body(
        decision_messages,
        follow,
        asked + [{"sender_type": "user", "content": follow}],
        [cat, window],
        working,
    )
    assert [item["memory_id"] for item in pronoun["adopted_evidence"]] == ["cat", "window"]
    spoken = json.loads(realization_messages(
        _focused("回答它下午在做什么"),
        asked + [{"sender_type": "user", "content": follow}],
        immediate_facts=[{"content": follow, "source": "current_message"}],
        memory_evidence=[],
        adopted_evidence=[cat, window],
        working_memory=working,
    )[1].content)
    assert [item["memory_id"] for item in spoken["adopted_evidence"]] == ["cat", "window"]
    assert spoken["decision"]["content_focus"] == "回答它下午在做什么"

    chat = "我家的车停好了"
    ordinary = _context_body(
        decision_messages,
        chat,
        asked + [{"sender_type": "user", "content": chat}],
        [cat],
        working,
    )
    assert [item["memory_id"] for item in ordinary["adopted_evidence"]] == ["cat"]
    assert ordinary["working_memory"]["current_topic"] == "猫"


def _context_body(builder, text: str, recent: list[dict[str, str]], adopted: list[dict[str, object]], working: dict[str, object]) -> dict[str, object]:
    messages = builder(
        mbti_type="INFJ",
        core_traits={},
        communication_preferences={},
        emotion_primary="calm",
        emotion_cause="",
        relationship_summary="",
        interaction_mode="available",
        proactive_allowed=True,
        recent_messages=recent,
        repair=False,
        immediate_facts=[{"content": text, "source": "current_message"}],
        memory_evidence=[],
        adopted_evidence=adopted,
        working_memory=working,
    )
    body = json.loads(messages[1].content)
    assert isinstance(body, dict)
    return body


def _focused(focus: str) -> ModelDecisionSuggestion:
    suggestion = _suggestion()
    return suggestion.model_copy(update={
        "resolved_intent": ResolvedIntent(
            communicative_goal="回应",
            selected_motivation="回答当前问题",
            content_focus=focus,
        ),
        "memory_references": [],
    })


def _without_cat(working: object) -> bool:
    if not isinstance(working, dict):
        return True
    blob = json.dumps(working, ensure_ascii=False)
    return "核桃" not in blob and working.get("current_topic") != "猫"


def test_unfounded_conflict_is_cleared_without_another_model_call() -> None:
    conflicted = _suggestion().model_copy(update={
        "fact_check": FactCheckResult(
            has_conflict=True,
            conflict_summary="前面核桃的事没有依据",
            should_correct=True,
        )
    })
    cleared = clear_unfounded_conflict(conflicted, [CAT], [WINDOW])
    assert cleared.fact_check.has_conflict is False
    kept = clear_unfounded_conflict(conflicted, [OLD, NEW], [])
    assert kept.fact_check.has_conflict is True
    unrelated = _suggestion().model_copy(update={
        "fact_check": FactCheckResult(
            has_conflict=True,
            conflict_summary="没有车的颜色",
            should_correct=True,
        )
    })
    assert clear_unfounded_conflict(unrelated, [CAT], []).fact_check.has_conflict is True


def _suggestion() -> ModelDecisionSuggestion:
    return ModelDecisionSuggestion.model_validate(
        {
            "should_send": True,
            "primary_action": DialogueAction.RESPOND.value,
            "secondary_actions": [],
            "motivation": {"primary": "回应当前内容", "summary": "先接住"},
            "user_need": {"summary": "用户在问一件具体的事"},
            "self_motivation": {
                "kind": "none",
                "interest": "没有",
                "viewpoint": "没有",
                "desire_to_express": "没有",
            },
            "topic": {"transition": "continue"},
            "confidence": 0.6,
            "reasoning_summary": "按证据回答",
        }
    )
