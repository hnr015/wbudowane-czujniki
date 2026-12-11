"""Test mode: inject sensor faults to check validation, states and alarms safely.

The Sense HAT cannot be unplugged or heated safely, so the app can change its
readings instead. The injector wraps the real sensors: after `after_s` seconds
it starts changing the readings for `duration_s` seconds (0 = until stopped),
then the readings are real again, so the recovery is visible too.

    .venv/bin/python -m src.main --inject out-of-range
    .venv/bin/python -m src.main --inject frozen --interval 1     # E03 after 30 s
    .venv/bin/python -m src.main --inject hot --inject-for 0

Everything else runs as usual (state, LCD, buzzer, InfluxDB, ThingSpeak), so the
whole alarm chain can be checked. Points written in test mode carry the InfluxDB
tag test=true, so they can be found or deleted later (docs/testing.md).
"""

from __future__ import annotations

import logging
import math
import time
from dataclasses import replace

from src.sensors import Reading, SenseHatSensors, SensorError

log = logging.getLogger("climate.test")

# mode -> what it does and what the app should report
MODES = {
    "out-of-range": "humidity 120 % and pressure 0 hPa: E02 out of range (error)",
    "frozen": "the same values every reading: E03 frozen after validation.frozen_readings (error)",
    "no-response": "the read fails: E01 no response (error)",
    "nan": "humidity is NaN: E01 missing value (error)",
    "mismatch": "LPS25HB temperature +5 °C: E04 sensors disagree (warning)",
    "warm": "temperature 27 °C: above the warning threshold (warning)",
    "hot": "temperature 31 °C: above the critical threshold (error)",
}


class FaultInjector:
    """Has the same read() as SenseHatSensors, with the fault applied while active."""

    def __init__(self, sensors: SenseHatSensors, mode: str, after_s: float = 30,
                 duration_s: float = 120, clock=time.monotonic) -> None:
        if mode not in MODES:
            raise ValueError(f"unknown fault '{mode}', use one of: {', '.join(MODES)}")
        self._sensors = sensors
        self.mode = mode
        self._clock = clock
        self._start = clock() + after_s
        self._end = self._start + duration_s if duration_s > 0 else math.inf
        self._was_active = False
        self._frozen: Reading | None = None
        until = f"for {duration_s:g} s" if duration_s > 0 else "until stopped"
        log.warning("TEST MODE: fault '%s' (%s) starts in %g s, %s", mode, MODES[mode], after_s, until)

    @property
    def active(self) -> bool:
        return self._start <= self._clock() < self._end

    def read(self) -> Reading:
        active = self.active
        if active != self._was_active:
            if active:
                log.warning("TEST MODE: injecting '%s' now", self.mode)
            else:
                log.warning("TEST MODE: injection of '%s' over, real readings again", self.mode)
            self._was_active = active
        if active and self.mode == "no-response":
            raise SensorError("test mode: injected no response from the Sense HAT")

        reading = self._sensors.read()
        if not active:
            self._frozen = None
            return reading
        return self.apply(reading)

    def apply(self, reading: Reading) -> Reading:
        if self.mode == "out-of-range":
            return replace(reading, humidity=120.0, pressure=0.0)
        if self.mode == "frozen":
            if self._frozen is None:
                self._frozen = reading
            return replace(self._frozen, timestamp=reading.timestamp)
        if self.mode == "nan":
            return replace(reading, humidity=math.nan)
        if self.mode == "mismatch":
            return replace(reading, temperature_pressure=reading.temperature + 5.0)
        if self.mode == "warm":
            return replace(reading, temperature=27.0, temperature_pressure=26.5)
        if self.mode == "hot":
            return replace(reading, temperature=31.0, temperature_pressure=30.5)
        raise AssertionError(self.mode)
