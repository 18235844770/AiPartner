from enum import StrEnum


class InteractionMode(StrEnum):
    AVAILABLE = "available"
    WAITING = "waiting"
    QUIET = "quiet"
    PAUSED = "paused"


class OutreachHold(StrEnum):
    """用户明确表达的主动联系意愿。普通沉默不是其中任何一种。"""

    NONE = "none"
    TEMPORARY = "temporary"
    REST_OF_DAY = "rest_of_day"
    STOP_CONTACT = "stop_contact"


class InteractionEnergy(StrEnum):
    """交流活跃度。与 InteractionMode、关系状态分开；默认不得是 Quiet。"""

    HIGH = "high"
    NORMAL = "normal"
    LOW = "low"
    QUIET = "quiet"


class MotivationKind(StrEnum):
    CONNECT = "connect"
    SHARE = "share"
    LISTEN = "listen"
    COMFORT = "comfort"
    UNDERSTAND = "understand"
    PLAY = "play"
    RESOLVE_CONFLICT = "resolve_conflict"
    REST = "rest"


class StateEventType(StrEnum):
    EMOTION_CHANGED = "emotion_changed"
    RELATIONSHIP_CHANGED = "relationship_changed"
    INTERACTION_CHANGED = "interaction_changed"
    MOTIVATION_CHANGED = "motivation_changed"
    MULTIPLE_CHANGED = "multiple_changed"
    STATE_INITIALIZED = "state_initialized"
    STATE_RECOVERED = "state_recovered"


class StateSourceType(StrEnum):
    USER_MESSAGE = "user_message"
    COMPANION_ACTION = "companion_action"
    DIALOGUE_DECISION = "dialogue_decision"
    BACKGROUND_TASK = "background_task"
    SYSTEM = "system"


_DIMENSION_EVENTS = {
    "emotion": StateEventType.EMOTION_CHANGED,
    "relationship": StateEventType.RELATIONSHIP_CHANGED,
    "interaction": StateEventType.INTERACTION_CHANGED,
    "motivation": StateEventType.MOTIVATION_CHANGED,
}


def event_type_for(dimensions: list[str]) -> StateEventType:
    if len(dimensions) == 1:
        return _DIMENSION_EVENTS[dimensions[0]]
    return StateEventType.MULTIPLE_CHANGED
