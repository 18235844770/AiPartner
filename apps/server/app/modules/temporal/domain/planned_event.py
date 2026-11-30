"""计划类事件生命周期（时间过去不等于完成）。"""

from __future__ import annotations

from datetime import datetime
from enum import Enum


class PlannedEventLifecycle(str, Enum):
    PLANNED = "planned"
    ONGOING = "ongoing"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    EXPIRED = "expired"
    AWAITING_CONFIRMATION = "awaiting_confirmation"


def classify_planned_event(
    *,
    event_time: datetime,
    now: datetime,
    outcome_known: bool,
    cancelled: bool = False,
) -> PlannedEventLifecycle:
    if cancelled:
        return PlannedEventLifecycle.CANCELLED
    if outcome_known:
        return PlannedEventLifecycle.COMPLETED
    if event_time > now:
        return PlannedEventLifecycle.PLANNED
    return PlannedEventLifecycle.EXPIRED


def lifecycle_at_read(
    *,
    event_time: datetime,
    event_time_end: datetime | None,
    reference_time: datetime | None,
    now: datetime,
    outcome_known: bool,
) -> str:
    _ = reference_time
    anchor_end = event_time_end or event_time
    if outcome_known:
        return PlannedEventLifecycle.COMPLETED.value
    if anchor_end > now:
        return PlannedEventLifecycle.PLANNED.value
    return PlannedEventLifecycle.AWAITING_CONFIRMATION.value