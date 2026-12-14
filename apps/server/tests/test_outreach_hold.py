import uuid
from datetime import UTC, datetime, timedelta

from app.modules.dialogue.domain.outreach_hold import (
    TEMPORARY_HOLD,
    classify_outreach_hold,
    end_of_local_day,
    outreach_block,
    proactive_status_block,
    project_expired_outreach,
)
from app.modules.dialogue.domain.proactive import frequency_block
from app.modules.dialogue.domain.quiet_policy import (
    ContactChange,
    apply_contact_to_interaction,
    classify_user_boundary,
)
from app.modules.dialogue.domain.turn_state import plan_turn_state
from app.modules.dialogue.domain.enums import DialogueAction
from app.modules.state.domain.enums import InteractionEnergy, InteractionMode, OutreachHold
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
    assert classify_outreach_hold("这条不用回", NOW).kind == OutreachHold.NONE
    assert classify_outreach_hold("先别回", NOW).kind == OutreachHold.NONE


def _with_boundary(text: str) -> InteractionState:
    boundary = classify_user_boundary(text, now=NOW, timezone="Asia/Shanghai")
    updated = apply_contact_to_interaction(
        _interaction(InteractionMode.AVAILABLE),
        boundary,
        message_id=uuid.uuid4(),
        received_at=NOW,
    )
    assert updated is not None
    return updated


def test_quiet_wish_blocks_later_outreach_until_explicit_resume() -> None:
    asked = _with_boundary("我想自己安静一会儿")
    assert asked.outreach_hold == OutreachHold.TEMPORARY
    assert asked.mode == InteractionMode.QUIET
    assert outreach_block(asked, NOW + timedelta(minutes=61)) == "outreach_hold_temporary"
    assert outreach_block(asked, NOW + TEMPORARY_HOLD + timedelta(minutes=1)) is None

    today = _with_boundary("今天不想聊天")
    assert outreach_block(today, NOW + timedelta(hours=2)) == "outreach_hold_rest_of_day"

    stopped = _with_boundary("先别理我")
    assert outreach_block(stopped, NOW + timedelta(days=2)) == "outreach_hold_stop_contact"

    spoken = _plan("我回来了", interaction=stopped)
    assert spoken is not None and spoken.interaction is not None
    assert spoken.interaction.outreach_hold == OutreachHold.STOP_CONTACT
    assert outreach_block(spoken.interaction, NOW + timedelta(hours=2)) == "outreach_hold_stop_contact"

    resumed = apply_contact_to_interaction(
        stopped,
        classify_user_boundary("可以联系我了", now=NOW, timezone="Asia/Shanghai"),
        message_id=uuid.uuid4(),
        received_at=NOW,
    )
    assert resumed is not None
    assert resumed.outreach_hold == OutreachHold.NONE
    assert resumed.mode == InteractionMode.AVAILABLE
    assert outreach_block(resumed, NOW + timedelta(hours=2)) is None


def test_unsent_bubbles_follow_the_latest_boundary() -> None:
    from app.modules.dialogue.domain.send_guard import unsent_bubble_block

    stopped = _with_boundary("先别联系我")
    moment = NOW + timedelta(minutes=5)
    assert unsent_bubble_block(
        stopped, proactive=True, first_bubble=True, other_proactive=False,
        trigger_message_id=None, trigger_at=None, now=moment,
    ) == "outreach_hold_stop_contact"
    assert unsent_bubble_block(
        stopped, proactive=False, first_bubble=True, other_proactive=False,
        trigger_message_id=uuid.uuid4(), trigger_at=moment, now=moment,
    ) is None
    silence = _with_boundary("这条不用回")
    trigger = uuid.uuid4()
    assert unsent_bubble_block(
        silence, proactive=False, first_bubble=True, other_proactive=False,
        trigger_message_id=silence.boundary_message_id, trigger_at=NOW, now=moment,
    ) == "turn_boundary"
    assert unsent_bubble_block(
        silence, proactive=True, first_bubble=False, other_proactive=True,
        trigger_message_id=trigger, trigger_at=NOW - timedelta(minutes=1), now=moment,
    ) == "newer_turn_boundary"
    available = _interaction(InteractionMode.AVAILABLE)
    assert unsent_bubble_block(
        available, proactive=True, first_bubble=False, other_proactive=True,
        trigger_message_id=None, trigger_at=None, now=moment,
    ) is None
    assert unsent_bubble_block(
        available, proactive=True, first_bubble=True, other_proactive=True,
        trigger_message_id=None, trigger_at=None, now=moment,
    ) == "other_proactive_send"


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


def test_proactive_contact_commands_keep_today_and_permanent_apart() -> None:
    later = classify_user_boundary("以后别主动联系我", now=NOW, timezone="Asia/Shanghai")
    assert later.contact_change == ContactChange.STOP_CONTACT
    today = classify_user_boundary("今天别主动联系我", now=NOW, timezone="Asia/Shanghai")
    assert today.contact_change == ContactChange.REST_OF_DAY
    assert today.until == end_of_local_day(NOW)
    for text in (
        "别再主动联系我", "不要主动联系我", "停止主动联系", "别主动找我",
        "别再主动找我", "以后不要再主动找我",
    ):
        assert classify_user_boundary(text, now=NOW, timezone="Asia/Shanghai").contact_change == ContactChange.STOP_CONTACT
    assert classify_user_boundary("今天不要主动找我", now=NOW, timezone="Asia/Shanghai").contact_change == ContactChange.REST_OF_DAY
    assert classify_user_boundary("今天别再主动联系我", now=NOW, timezone="Asia/Shanghai").contact_change == ContactChange.REST_OF_DAY


def test_later_short_hold_does_not_lift_a_permanent_stop() -> None:
    stopped = _with_boundary("以后别主动联系我")
    assert stopped.outreach_hold == OutreachHold.STOP_CONTACT
    for text in ("我想自己安静一会儿", "今天别主动联系我"):
        kept = apply_contact_to_interaction(
            stopped,
            classify_user_boundary(text, now=NOW, timezone="Asia/Shanghai"),
            message_id=uuid.uuid4(),
            received_at=NOW + timedelta(minutes=5),
        )
        assert kept is not None
        assert kept.outreach_hold == OutreachHold.STOP_CONTACT
        assert kept.quiet_until is None
        assert outreach_block(kept, NOW + timedelta(days=1)) == "outreach_hold_stop_contact"
    resumed = apply_contact_to_interaction(
        stopped,
        classify_user_boundary("你可以联系我了", now=NOW, timezone="Asia/Shanghai"),
        message_id=uuid.uuid4(),
        received_at=NOW + timedelta(minutes=6),
    )
    assert resumed is not None
    assert resumed.outreach_hold == OutreachHold.NONE


def test_expired_hold_restores_proactive_eligibility_without_a_new_user_turn() -> None:
    expired = _interaction(InteractionMode.QUIET).model_copy(update={
        "proactive_allowed": True,
        "outreach_hold": OutreachHold.TEMPORARY,
        "quiet_until": NOW - timedelta(minutes=1),
    })
    assert proactive_status_block(expired, NOW) is None
    projected = project_expired_outreach(expired, NOW)
    assert projected.mode == InteractionMode.AVAILABLE
    assert projected.outreach_hold == OutreachHold.NONE
    assert projected.quiet_until is None
    assert expired.mode == InteractionMode.QUIET
    assert expired.outreach_hold == OutreachHold.TEMPORARY

    rest = expired.model_copy(update={"outreach_hold": OutreachHold.REST_OF_DAY})
    assert proactive_status_block(rest, NOW) is None

    still_quiet = _interaction(InteractionMode.QUIET).model_copy(update={"proactive_allowed": True})
    assert proactive_status_block(still_quiet, NOW) == "proactive_not_allowed"

    active = expired.model_copy(update={"quiet_until": NOW + timedelta(hours=1)})
    assert proactive_status_block(active, NOW) == "outreach_hold_temporary"

    stopped = expired.model_copy(update={"outreach_hold": OutreachHold.STOP_CONTACT})
    assert proactive_status_block(stopped, NOW) == "outreach_hold_stop_contact"

    paused = expired.model_copy(update={"mode": InteractionMode.PAUSED})
    assert project_expired_outreach(paused, NOW).mode == InteractionMode.PAUSED
    assert proactive_status_block(paused, NOW) == "proactive_not_allowed"

    denied = expired.model_copy(update={"mode": InteractionMode.AVAILABLE, "proactive_allowed": False})
    assert proactive_status_block(denied, NOW) == "proactive_not_allowed"

    tired = expired.model_copy(update={"energy": InteractionEnergy.QUIET})
    assert proactive_status_block(tired, NOW) is None
    assert frequency_block([], NOW, tired.energy) == "energy_quiet"
