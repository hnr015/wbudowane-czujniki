"""Sense HAT reading: HTS221 (humidity + temperature) and LPS25HB (pressure + temperature).

The reading loop is in src/main.py. The corrections from config `calibration`
(src/calibration.py) are applied to every reading.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from src.calibration import Calibration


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

    def __init__(self, calibration: Calibration | None = None) -> None:
        self.calibration = calibration or Calibration()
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
            reading = Reading(
                timestamp=datetime.now(timezone.utc),
                temperature=hat.get_temperature_from_humidity(),
                temperature_pressure=hat.get_temperature_from_pressure(),
                humidity=hat.get_humidity(),
                pressure=hat.get_pressure(),
            )
        except Exception as exc:
            raise SensorError(f"Sense HAT read failed: {exc}") from exc
        return self.calibration.apply(reading)
