"""Measurement validation and error codes.

E01-E04 are detected here from Sense HAT readings. E05 (InfluxDB write) and
E06 (network / cloud) are defined here too, so all codes live in one place,
and are raised by the storage and cloud modules.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.sensors import Reading


class Severity(str, Enum):
    WARNING = "warning"
    ERROR = "error"


class ErrorCode(Enum):
    NO_RESPONSE = ("E01", "no sensor response", Severity.ERROR)
    OUT_OF_RANGE = ("E02", "value out of sensor range", Severity.ERROR)
    FROZEN = ("E03", "frozen reading", Severity.ERROR)
    TEMP_MISMATCH = ("E04", "temperature sensors disagree", Severity.WARNING)
    STORAGE_WRITE = ("E05", "InfluxDB write failed", Severity.ERROR)
    NETWORK = ("E06", "no network / cloud send failed", Severity.WARNING)

    def __init__(self, code: str, description: str, severity: Severity) -> None:
        self.code = code
        self.description = description
        self.severity = severity


@dataclass(frozen=True)
class Fault:
    error: ErrorCode
    detail: str

    def __str__(self) -> str:
        return f"{self.error.code} {self.error.description}: {self.detail}"


# Reading fields checked against the ranges in config
QUANTITIES = ("temperature", "temperature_pressure", "humidity", "pressure")

# Fields measured by each chip. A frozen chip repeats all of its outputs, so E03
# needs every field of the chip to stay identical. A single field can repeat on a
# healthy sensor in a stable room.
CHIPS = {
    "HTS221": ("temperature", "humidity"),
    "LPS25HB": ("temperature_pressure", "pressure"),
}


class Validator:
    """Checks readings and returns the faults found. Keeps history for E03."""

    def __init__(self, cfg: dict) -> None:
        self._ranges = {name: (float(lo), float(hi)) for name, (lo, hi) in cfg["ranges"].items()}
        self._max_temp_diff = float(cfg["max_temperature_diff"])
        frozen_n = int(cfg["frozen_readings"])
        self._history = {chip: deque(maxlen=frozen_n) for chip in CHIPS}

    def no_response(self, exc: Exception) -> list[Fault]:
        """Fault for a read that raised instead of returning values."""
        return [Fault(ErrorCode.NO_RESPONSE, str(exc))]

    def validate(self, reading: Reading) -> list[Fault]:
        faults: list[Fault] = []
        valid: set[str] = set()

        # E01 / E02: missing values and values outside the sensor range
        for name in QUANTITIES:
            value = getattr(reading, name)
            if value is None or not math.isfinite(value):
                faults.append(Fault(ErrorCode.NO_RESPONSE, f"{name} has no valid value ({value})"))
                continue
            lo, hi = self._ranges[name]
            if not lo <= value <= hi:
                faults.append(Fault(ErrorCode.OUT_OF_RANGE, f"{name}={value:.2f} outside {lo:g}..{hi:g}"))
                continue
            valid.add(name)

        # E03: a chip returns exactly the same values N readings in a row
        for chip, names in CHIPS.items():
            history = self._history[chip]
            history.append(tuple(getattr(reading, n) for n in names))
            if len(history) == history.maxlen and len(set(history)) == 1:
                values = ", ".join(f"{n}={v}" for n, v in zip(names, history[0]))
                faults.append(Fault(ErrorCode.FROZEN, f"{chip} returned {values} for {len(history)} readings in a row"))

        # E04: HTS221 and LPS25HB temperatures disagree (only if both are valid)
        if {"temperature", "temperature_pressure"} <= valid:
            diff = abs(reading.temperature - reading.temperature_pressure)
            if diff > self._max_temp_diff:
                faults.append(
                    Fault(
                        ErrorCode.TEMP_MISMATCH,
                        f"|T(HTS221) - T(LPS25HB)| = {diff:.2f} °C > {self._max_temp_diff:g} °C",
                    )
                )

        return faults
