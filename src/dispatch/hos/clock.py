"""HosClock: the single state-transition primitive the whole HOS engine
reduces to. Immutable — every transition returns a new instance, which is
what makes "consuming drive time never increases any remaining clock" a
property that holds by construction rather than by convention.

`advance()` constructs new instances directly (`HosClock(...)`) instead of
via `dataclasses.replace()`. This isn't stylistic: at Milestone 4's dispatch-
cycle scale (150 units x 500 loads = 75,000 pairs/cycle, each simulating a
trip that calls `advance()` several times), profiling showed
`dataclasses.replace()`'s generic field-introspection machinery was over a
third of total solver time — see docs/DECISIONS.md.
"""
from dataclasses import dataclass
from datetime import datetime

from dispatch.hos.types import DutyStatus, SleeperSplitState


@dataclass(frozen=True, slots=True)
class HosClock:
    # 49 CFR 395 limits. Cycle default is 70h/8d per the fleet's config choice
    # (docs/DECISIONS.md); overridable per-instance for a 60h/7d driver/fleet.
    DRIVE_LIMIT_SECONDS = 11 * 3600
    WINDOW_LIMIT_SECONDS = 14 * 3600
    BREAK_THRESHOLD_SECONDS = 8 * 3600
    RESET_SECONDS = 10 * 3600
    RESTART_SECONDS = 34 * 3600

    drive_seconds_remaining: int
    window_seconds_remaining: int
    seconds_until_break_required: int
    cycle_seconds_remaining: int
    sleeper_split_state: SleeperSplitState
    current_duty_status: DutyStatus
    as_of: datetime
    cycle_limit_seconds: int = 70 * 3600

    def advance(self, duration_seconds: int, status: DutyStatus) -> "HosClock":
        if status == DutyStatus.D:
            return HosClock(
                drive_seconds_remaining=self.drive_seconds_remaining - duration_seconds,
                window_seconds_remaining=self.window_seconds_remaining - duration_seconds,
                seconds_until_break_required=self.seconds_until_break_required - duration_seconds,
                cycle_seconds_remaining=self.cycle_seconds_remaining - duration_seconds,
                sleeper_split_state=self.sleeper_split_state,
                current_duty_status=status,
                as_of=self.as_of,
                cycle_limit_seconds=self.cycle_limit_seconds,
            )
        if status == DutyStatus.ON:
            break_seconds = (
                self.BREAK_THRESHOLD_SECONDS if duration_seconds >= 1800 else self.seconds_until_break_required
            )
            return HosClock(
                drive_seconds_remaining=self.drive_seconds_remaining,
                window_seconds_remaining=self.window_seconds_remaining - duration_seconds,
                seconds_until_break_required=break_seconds,
                cycle_seconds_remaining=self.cycle_seconds_remaining - duration_seconds,
                sleeper_split_state=self.sleeper_split_state,
                current_duty_status=status,
                as_of=self.as_of,
                cycle_limit_seconds=self.cycle_limit_seconds,
            )
        if status in (DutyStatus.OFF, DutyStatus.SB):
            if duration_seconds >= self.RESTART_SECONDS:
                return HosClock(
                    drive_seconds_remaining=self.DRIVE_LIMIT_SECONDS,
                    window_seconds_remaining=self.WINDOW_LIMIT_SECONDS,
                    seconds_until_break_required=self.BREAK_THRESHOLD_SECONDS,
                    cycle_seconds_remaining=self.cycle_limit_seconds,
                    sleeper_split_state=self.sleeper_split_state,
                    current_duty_status=status,
                    as_of=self.as_of,
                    cycle_limit_seconds=self.cycle_limit_seconds,
                )
            if duration_seconds >= self.RESET_SECONDS:
                return HosClock(
                    drive_seconds_remaining=self.DRIVE_LIMIT_SECONDS,
                    window_seconds_remaining=self.WINDOW_LIMIT_SECONDS,
                    seconds_until_break_required=self.BREAK_THRESHOLD_SECONDS,
                    cycle_seconds_remaining=self.cycle_seconds_remaining,
                    sleeper_split_state=self.sleeper_split_state,
                    current_duty_status=status,
                    as_of=self.as_of,
                    cycle_limit_seconds=self.cycle_limit_seconds,
                )
            break_seconds = (
                self.BREAK_THRESHOLD_SECONDS if duration_seconds >= 1800 else self.seconds_until_break_required
            )
            return HosClock(
                drive_seconds_remaining=self.drive_seconds_remaining,
                window_seconds_remaining=self.window_seconds_remaining - duration_seconds,
                seconds_until_break_required=break_seconds,
                cycle_seconds_remaining=self.cycle_seconds_remaining,
                sleeper_split_state=self.sleeper_split_state,
                current_duty_status=status,
                as_of=self.as_of,
                cycle_limit_seconds=self.cycle_limit_seconds,
            )
        raise ValueError(f"unhandled DutyStatus: {status!r}")  # exhaustive over the 4-member enum; unreachable

    VALID_SPLIT_PAIRS = frozenset({frozenset({8, 2}), frozenset({7, 3})})

    def apply_sleeper_split_pair(self, hours_a: float, hours_b: float) -> "HosClock":
        """Apply a completed 8/2 or 7/3 sleeper-berth split as one atomic
        event. Per FMCSA guidance, the two qualifying periods — and the time
        between them — are excluded from the 14-hour/11-hour calculation,
        which is why this resets drive/window/break exactly like a plain
        qualifying reset. The 60/70-hour cycle is untouched, same as a plain
        10-hour reset (only a 34-hour restart clears the cycle). Scoped to
        exactly these two named pairings — not the fully generalized "any
        >=7h + >=2h summing to >=10h" reading of the regulation, which is
        itself a source of disagreement between ELD vendors (see
        docs/DECISIONS.md)."""
        if frozenset({hours_a, hours_b}) not in self.VALID_SPLIT_PAIRS:
            raise ValueError(f"{hours_a}/{hours_b} is not a valid sleeper-berth split (must be 8/2 or 7/3)")
        return HosClock(
            drive_seconds_remaining=self.DRIVE_LIMIT_SECONDS,
            window_seconds_remaining=self.WINDOW_LIMIT_SECONDS,
            seconds_until_break_required=self.BREAK_THRESHOLD_SECONDS,
            cycle_seconds_remaining=self.cycle_seconds_remaining,
            sleeper_split_state=self.sleeper_split_state,
            current_duty_status=self.current_duty_status,
            as_of=self.as_of,
            cycle_limit_seconds=self.cycle_limit_seconds,
        )
