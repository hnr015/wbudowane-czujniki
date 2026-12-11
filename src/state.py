"""System state: normal / warning / error.

The state of each reading comes from two sources:

- faults from validation and storage: a warning code (E04, E06) gives at least
  warning, an error code (E01, E02, E03, E05) gives error,
- comfort thresholds from config/config.yaml (state.thresholds): a value outside
  the warning range gives warning, outside the critical range gives error.

Thresholds have hysteresis: once a value has crossed a threshold, it has to come
back inside by `hysteresis` before the level drops. A value sitting right on a
threshold then does not flip the state every reading.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from enum import IntEnum
from typing import TYPE_CHECKING

from src.config import ConfigError
from src.validation import QUANTITIES, Fault, Severity

if TYPE_CHECKING:
    from src.sensors import Reading

log = logging.getLogger("climate.state")


class State(IntEnum):
    """Stored in InfluxDB as an integer (field `state`), higher is worse."""

    NORMAL = 0
    WARNING = 1
    ERROR = 2

    @property
    def label(self) -> str:
        return self.name.lower()


# Name of the threshold that gives each state
THRESHOLD_NAMES = {State.WARNING: "warning", State.ERROR: "critical"}

LOG_LEVELS = {State.NORMAL: logging.INFO, State.WARNING: logging.WARNING, State.ERROR: logging.ERROR}


@dataclass(frozen=True)
class Threshold:
    warning: tuple[float, float]
    critical: tuple[float, float]
    hysteresis: float

    def range_for(self, state: State) -> tuple[float, float]:
        return self.warning if state is State.WARNING else self.critical


@dataclass(frozen=True)
class Status:
    """Result of evaluating one reading."""

    state: State
    # Human-readable reasons, e.g. "E04 ..." or "temperature 26.4 outside warning range 18..26"
    reasons: tuple[str, ...] = ()
    # What caused the state, without values: a change here is logged
    causes: frozenset[str] = frozenset()
    # Threshold level of each quantity, kept for hysteresis
    levels: dict[str, State] = field(default_factory=dict)


def parse_thresholds(cfg: dict) -> dict[str, Threshold]:
    thresholds = {}
    for name, th in (cfg.get("thresholds") or {}).items():
        if name not in QUANTITIES:
            raise ConfigError(f"state.thresholds.{name}: unknown quantity, use one of {', '.join(QUANTITIES)}")
        try:
            warning = tuple(float(v) for v in th["warning"])
            critical = tuple(float(v) for v in th["critical"])
            hysteresis = float(th.get("hysteresis", 0))
        except (KeyError, TypeError, ValueError) as exc:
            raise ConfigError(f"state.thresholds.{name}: needs warning: [min, max], critical: [min, max]") from exc
        if len(warning) != 2 or len(critical) != 2:
            raise ConfigError(f"state.thresholds.{name}: warning and critical must be [min, max]")
        if not critical[0] <= warning[0] < warning[1] <= critical[1]:
            raise ConfigError(
                f"state.thresholds.{name}: the warning range must lie inside the critical range "
                f"(got warning {warning}, critical {critical})"
            )
        if not 0 <= hysteresis < (warning[1] - warning[0]) / 2:
            raise ConfigError(f"state.thresholds.{name}: hysteresis must be >= 0 and smaller than half the warning range")
        thresholds[name] = Threshold(warning, critical, hysteresis)
    return thresholds


class StateMachine:
    """Turns faults and threshold checks into the system state and logs its changes.

    evaluate() only computes the state, so it can be called again in the same loop
    iteration (e.g. after an E05 from storage). apply() makes it the current state.
    """

    def __init__(self, cfg: dict) -> None:
        self._thresholds = parse_thresholds(cfg)
        self._levels = {name: State.NORMAL for name in self._thresholds}
        self.current: Status | None = None

    @property
    def state(self) -> State | None:
        return self.current.state if self.current else None

    def evaluate(self, reading: Reading | None, faults: list[Fault]) -> Status:
        state = State.NORMAL
        reasons: list[str] = []
        causes: set[str] = set()

        for fault in faults:
            fault_state = State.ERROR if fault.error.severity is Severity.ERROR else State.WARNING
            state = max(state, fault_state)
            reasons.append(str(fault))
            causes.add(fault.error.code)

        levels: dict[str, State] = {}
        for name, th in self._thresholds.items():
            value = getattr(reading, name, None) if reading is not None else None
            if value is None or not math.isfinite(value):
                levels[name] = State.NORMAL  # no value: E01 already covers it
                continue
            level = self._level(value, th, self._levels[name])
            levels[name] = level
            if level is not State.NORMAL:
                state = max(state, level)
                lo, hi = th.range_for(level)
                kind = THRESHOLD_NAMES[level]
                reasons.append(f"{name} {value:.1f} outside {kind} range {lo:g}..{hi:g}")
                causes.add(f"{name}:{kind}")

        return Status(State(state), tuple(reasons), frozenset(causes), levels)

    @staticmethod
    def _level(value: float, th: Threshold, previous: State) -> State:
        level = State.NORMAL
        for candidate in (State.WARNING, State.ERROR):
            lo, hi = th.range_for(candidate)
            # Already at this level: stay until the value is back inside by the hysteresis
            margin = th.hysteresis if previous >= candidate else 0.0
            if value < lo + margin or value > hi - margin:
                level = candidate
        return level

    def apply(self, status: Status) -> None:
        """Make status the current state. Logs when the state or its causes change."""
        previous = self.current
        self.current = status
        self._levels.update(status.levels)
        if previous is not None and previous.state == status.state and previous.causes == status.causes:
            return
        reasons = "; ".join(status.reasons) or "all readings OK"
        if previous is None or previous.state == status.state:
            log.log(LOG_LEVELS[status.state], "State %s: %s", status.state.label, reasons)
        else:
            log.log(LOG_LEVELS[status.state], "State %s -> %s: %s", previous.state.label, status.state.label, reasons)
