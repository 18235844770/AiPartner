from datetime import UTC, datetime, timedelta

from app.modules.dialogue.domain.outreach_hold import (
    TEMPORARY_HOLD,
    classify_outreach_hold,
    end_of_local_day,
    outreach_block,
)
from app.modules.dialogue.domain.turn_state import plan_turn_state
from app.modules.dialogue.domain.enums import DialogueAction
from app.modules.state.domain.enums import InteractionMode, OutreachHold
from app.modules.state.domain.snapshots import InteractionState
from tests.test_turn_state import _emotion, _interaction, _motivation, _relationship


NOW = datetime(2026, 12, 1, 6, 0, tzinfo=UTC)


def _plan(text: str, *, interaction: InteractionState | None = None, should_send: bool = True):
    return plan_turn_state(
        action=DialogueAction.RESPOND,
        secondary_actions=[],
        should_send=should_send,
        fallback=False,
        blocked=False,
        confidence=0.8,
        emotion=_emotion(),
        relationship=_relationship(),
        interaction=interaction or _interaction(InteractionMode.AVAILABLE).model_copy(update={"proactive_allowed": True}),
        motivation=_motivation(),
        user_spoke=True,
        user_message=text,
        now=NOW,
    )


def test_explicit_quiet_requests_are_distinct_and_silence_is_not() -> None:
    temporary = classify_outreach_hold("我想自己安静一会儿", NOW)
    assert temporary.kind == OutreachHold.TEMPORARY
    assert temporary.until == NOW + TEMPORARY_HOLD
    today = classify_outreach_hold("今天不想聊天", NOW)
    assert today.kind == OutreachHold.REST_OF_DAY
    assert today.until == end_of_local_day(NOW)
    stopped = classify_outreach_hold("先别理我", NOW)
    assert stopped.kind == OutreachHold.STOP_CONTACT
    assert stopped.until is None
    assert classify_outreach_hold("我去倒杯水", NOW).kind == OutreachHold.NONE
    assert classify_outreach_hold("先这样放着也行，不勉强自己今晚写完。", NOW).kind == OutreachHold.NONE
    assert classify_outreach_hold("", NOW).kind == OutreachHold.NONE
    assert classify_outreach_hold(None, NOW).kind == OutreachHold.NONE


def test_quiet_wish_blocks_later_outreach_until_the_user_speaks() -> None:
    asked = _plan("我想自己安静一会儿")
    assert asked is not None and asked.interaction is not None
    assert asked.interaction.outreach_hold == OutreachHold.TEMPORARY
    assert asked.interaction.mode == InteractionMode.QUIET
    assert outreach_block(asked.interaction, NOW + timedelta(minutes=61)) == "outreach_hold_temporary"
    assert outreach_block(asked.interaction, NOW + TEMPORARY_HOLD + timedelta(minutes=1)) is None

    today = _plan("今天不想聊天")
    assert today is not None and today.interaction is not None
    assert outreach_block(today.interaction, NOW + timedelta(hours=2)) == "outreach_hold_rest_of_day"

    stopped = _plan("先别理我")
    assert stopped is not None and stopped.interaction is not None
    assert outreach_block(stopped.interaction, NOW + timedelta(days=2)) == "outreach_hold_stop_contact"

    resumed = _plan("我回来了", interaction=stopped.interaction)
    assert resumed is not None and resumed.interaction is not None
    assert resumed.interaction.outreach_hold == OutreachHold.NONE
    assert resumed.interaction.mode == InteractionMode.AVAILABLE
    assert outreach_block(resumed.interaction, NOW + timedelta(hours=2)) is None
    assert "恢复主动联系" in resumed.reason


def test_stepping_away_and_plain_silence_do_not_block_outreach() -> None:
    left = _plan("今天就先聊到这儿，我去倒杯水。")
    assert left is not None and left.interaction is not None
    assert left.interaction.outreach_hold == OutreachHold.NONE
    assert left.interaction.mode == InteractionMode.AVAILABLE
    assert outreach_block(left.interaction, NOW + timedelta(minutes=61)) is None

    silent = plan_turn_state(
        action=DialogueAction.SHARE,
        secondary_actions=[],
        should_send=True,
        fallback=False,
        blocked=False,
        confidence=0.8,
        emotion=_emotion(),
        relationship=_relationship(),
        interaction=_interaction().model_copy(update={"proactive_allowed": True}),
        motivation=_motivation(),
        user_spoke=False,
        now=NOW + timedelta(minutes=61),
    )
    assert silent is not None and silent.interaction is not None
    assert silent.interaction.outreach_hold == OutreachHold.NONE
