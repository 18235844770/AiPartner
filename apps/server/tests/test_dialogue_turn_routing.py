from app.modules.dialogue.domain.turn_routing import TurnProcessingMode, relationship_exchange_guidance, route_user_turn


def _route(message: str) -> TurnProcessingMode:
    return route_user_turn(
        message,
        memory_evidence=[],
        interaction_mode="available",
        relationship_detail=None,
        emotion_detail=None,
    )


def test_casual_chat_uses_direct_mode() -> None:
    assert _route("今晚吃了火锅，好撑") == TurnProcessingMode.DIRECT


def test_user_closing_uses_deep_mode() -> None:
    assert _route("晚安，我先睡了") == TurnProcessingMode.DEEP


def test_companion_feedback_uses_deep_mode() -> None:
    assert _route("你说话好生硬啊") == TurnProcessingMode.DEEP


def test_fact_correction_uses_deep_mode() -> None:
    assert _route("刚才说错了，我其实不喜欢咖啡") == TurnProcessingMode.DEEP


def test_memory_conflict_evidence_uses_deep_mode() -> None:
    mode = route_user_turn(
        "随便聊聊",
        memory_evidence=[{"status": "conflict", "content": "名字不一致"}],
        interaction_mode="available",
        relationship_detail=None,
        emotion_detail=None,
    )
    assert mode == TurnProcessingMode.DEEP


def test_silence_request_stays_direct_without_substance() -> None:
    assert _route("先别回我") == TurnProcessingMode.DIRECT


def test_cooperative_relationship_exchanges_identify_the_actual_need() -> None:
    messages = {
        "突然发现这两天没怎么好好聊天，还有点想你": "affection",
        "那你有多想我？": "affection",
        "我忙的时候可能几天都顾不上来，你别因为这个给我压力": "reassurance",
        "你偶尔说话还是有点像在讲道理，咱俩随便聊就好嘛": "communication_preference",
    }
    for message, kind in messages.items():
        assert relationship_exchange_guidance(message)["kind"] == kind


def test_relationship_guidance_does_not_hide_real_conflict_or_unrelated_topics() -> None:
    for message in ("你别矫情，少管我", "以后别联系我", "我想你帮我核对文件", "你喜欢我家团团吗", "我们同事喜欢讲道理", "工作给我压力"):
        assert relationship_exchange_guidance(message) is None
    assert _route("那你有多想我？") == TurnProcessingMode.DIRECT
    assert _route("你偶尔说话还是有点像在讲道理，咱俩随便聊就好嘛") == TurnProcessingMode.DEEP
