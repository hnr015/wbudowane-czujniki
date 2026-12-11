"""Sense HAT reading: HTS221 (humidity + temperature) and LPS25HB (pressure + temperature).

Run on the Pi from the repo root to print a validated reading every sampling interval:
    .venv/bin/python -m src.sensors
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import datetime, timezone

from src.config import load_config
from src.validation import Severity, Validator

log = logging.getLogger(__name__)


class SensorError(Exception):
    """The Sense HAT could not be initialised or read."""


@dataclass(frozen=True)
class Reading:
    timestamp: datetime          # UTC
    temperature: float           # °C, HTS221 (±0.5 °C), main temperature value
    temperature_pressure: float  # °C, LPS25HB (±2 °C), cross-check for the HTS221
    humidity: float              # % RH, HTS221
    pressure: float              # hPa, LPS25HB

    def __str__(self) -> str:
        return (
            f"T={self.temperature:.2f} °C (LPS25HB {self.temperature_pressure:.2f} °C), "
            f"RH={self.humidity:.2f} %, p={self.pressure:.2f} hPa"
        )


class SenseHatSensors:
    """Reads both Sense HAT environmental sensors in one call."""

    def __init__(self) -> None:
        try:
            # Imported here so the module also loads on a PC without sense-hat.
            from sense_hat import SenseHat

            self._hat = SenseHat()
            # The first LPS25HB reading after start can be 0, discard it.
            self._hat.get_pressure()
        except Exception as exc:
            raise SensorError(f"Sense HAT init failed: {exc}") from exc

    def read(self) -> Reading:
        try:
            hat = self._hat
            return Reading(
                timestamp=datetime.now(timezone.utc),
                temperature=hat.get_temperature_from_humidity(),
                temperature_pressure=hat.get_temperature_from_pressure(),
                humidity=hat.get_humidity(),
                pressure=hat.get_pressure(),
            )
        except Exception as exc:
            raise SensorError(f"Sense HAT read failed: {exc}") from exc


def run(interval_s: float, validator: Validator) -> None:
    """Read and validate the sensors every interval_s seconds, log readings and faults."""
    sensors = SenseHatSensors()
    log.info("Reading Sense HAT every %s s (Ctrl+C to stop)", interval_s)

    next_at = time.monotonic()
    while True:
        try:
            reading = sensors.read()
        except SensorError as exc:
            faults = validator.no_response(exc)
        else:
            log.info("%s", reading)
            faults = validator.validate(reading)

        for fault in faults:
            level = logging.ERROR if fault.error.severity is Severity.ERROR else logging.WARNING
            log.log(level, "%s", fault)

        # Fixed rate: schedule from the previous slot, not from "now",
        # so the interval does not drift by the time a read takes.
        next_at += interval_s
        now = time.monotonic()
        if next_at < now:  # a read took longer than the interval
            next_at = now
        time.sleep(next_at - now)


def main() -> None:
    cfg = load_config()
    logging.basicConfig(
        level=cfg.get("logging", {}).get("level", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        run(float(cfg["sampling"]["interval_s"]), Validator(cfg["validation"]))
    except KeyboardInterrupt:
        log.info("Stopped")
    except SensorError as exc:
        log.critical("%s", exc)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
