"""Sensor calibration: corrections found with a reference thermometer.

The Sense HAT sits on top of the Pi and the CPU warms it, so both chips read too warm
(docs/testing.md > 4, scripts/compare_thermometer.py finds the offsets).

- temperature_offset is added to both temperatures (HTS221 and LPS25HB), so the E04
  check still compares like with like.
- The HTS221 measures relative humidity at its own, warmer, temperature. The same water
  vapour in colder air is a higher relative humidity, so with a temperature offset the
  humidity is recomputed for the corrected temperature (Magnus formula), then
  humidity_offset is added.

Both 0 = the readings are not changed.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from src.config import ConfigError

if TYPE_CHECKING:
    from src.sensors import Reading

# Magnus formula over water, -45..60 °C (WMO): es(T) = 6.112 * exp(B * T / (C + T)) hPa
MAGNUS_B = 17.62
MAGNUS_C = 243.12
# Larger corrections mean something else is wrong (placement, a broken sensor)
MAX_TEMPERATURE_OFFSET = 10.0
MAX_HUMIDITY_OFFSET = 20.0


def saturation_ratio(t_from: float, t_to: float) -> float:
    """es(t_from) / es(t_to): converts relative humidity at t_from to t_to."""
    return math.exp(MAGNUS_B * t_from / (MAGNUS_C + t_from) - MAGNUS_B * t_to / (MAGNUS_C + t_to))


@dataclass(frozen=True)
class Calibration:
    temperature_offset: float = 0.0  # °C, added to both temperatures
    humidity_offset: float = 0.0     # % RH, added after the recompute

    @classmethod
    def from_config(cls, cfg: dict | None) -> Calibration:
        cfg = cfg or {}
        values = {}
        for name, limit in (("temperature_offset", MAX_TEMPERATURE_OFFSET),
                            ("humidity_offset", MAX_HUMIDITY_OFFSET)):
            value = cfg.get(name, 0.0)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ConfigError(f"calibration.{name} must be a number, got {value!r}")
            if abs(value) > limit:
                raise ConfigError(f"calibration.{name} {value} is too large (max ±{limit:g})")
            values[name] = float(value)
        return cls(**values)

    @property
    def active(self) -> bool:
        return self.temperature_offset != 0 or self.humidity_offset != 0

    def humidity(self, humidity: float, temperature: float) -> float:
        """Corrected humidity from the raw humidity and raw HTS221 temperature."""
        ratio = saturation_ratio(temperature, temperature + self.temperature_offset)
        return humidity * ratio + self.humidity_offset

    def apply(self, reading: Reading) -> Reading:
        """The reading with the corrections. Not clamped: a broken sensor still gives E02."""
        if not self.active:
            return reading
        return replace(
            reading,
            temperature=reading.temperature + self.temperature_offset,
            temperature_pressure=reading.temperature_pressure + self.temperature_offset,
            humidity=self.humidity(reading.humidity, reading.temperature),
        )

    def raw(self, temperature: float, humidity: float) -> tuple[float, float]:
        """Inverse of apply(): raw HTS221 temperature and humidity from corrected values."""
        t_raw = temperature - self.temperature_offset
        rh_raw = (humidity - self.humidity_offset) / saturation_ratio(t_raw, temperature)
        return t_raw, rh_raw

    def __str__(self) -> str:
        return f"temperature {self.temperature_offset:+.2f} °C, humidity {self.humidity_offset:+.2f} % RH"
