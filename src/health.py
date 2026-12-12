"""System health for the long-run test (docs/testing.md > 3).

Every health.interval_s (60 s) one point goes to InfluxDB, measurement `system`:

    cpu_temp       Pi CPU temperature, °C (it also warms the Sense HAT)
    rss_mb         memory used by the app, MB (a leak shows as steady growth)
    load1          1-minute load average
    disk_free_pct  free space on the disk with the repo (InfluxDB grows on it), %
    throttled      `vcgencmd get_throttled` bits: under-voltage, frequency capped,
                   throttled, soft temperature limit (now: bits 0-3, since boot: 16-19)
    app_uptime_h   hours since the app started (drops to 0 = the app was restarted)
    pi_uptime_h    hours since the Pi booted (drops = the Pi rebooted)

Once an hour the same values go to the log. A value that cannot be read (e.g. on a
PC) is left out. Health never stops the app: a failed write is only logged at DEBUG,
the readings themselves report E05.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

from src.config import REPO_ROOT

log = logging.getLogger("climate.health")

CPU_TEMP_FILE = Path("/sys/class/thermal/thermal_zone0/temp")
PROC_STATUS = Path("/proc/self/status")
PROC_UPTIME = Path("/proc/uptime")
LOG_EVERY_S = 3600

# get_throttled bits: (bit now, text); the same bit + 16 = has happened since boot
THROTTLED_BITS = ((0, "under-voltage"), (1, "frequency capped"), (2, "throttled"),
                  (3, "soft temperature limit"))


def throttled_text(value: int) -> str:
    """Readable get_throttled value, e.g. 'under-voltage since boot'."""
    parts = []
    for bit, text in THROTTLED_BITS:
        if value >> bit & 1:
            parts.append(f"{text} now")
        elif value >> (bit + 16) & 1:
            parts.append(f"{text} since boot")
    return ", ".join(parts) or "none"


def read_cpu_temp() -> float:
    return int(CPU_TEMP_FILE.read_text().strip()) / 1000


def read_rss_mb() -> float:
    for line in PROC_STATUS.read_text().splitlines():
        if line.startswith("VmRSS:"):
            return int(line.split()[1]) / 1024  # kB
    raise ValueError("no VmRSS in /proc/self/status")


def read_disk_free_pct() -> float:
    usage = shutil.disk_usage(REPO_ROOT)
    return 100 * usage.free / usage.total


def read_throttled() -> int:
    out = subprocess.run(["vcgencmd", "get_throttled"], capture_output=True, text=True,
                         timeout=2, check=True).stdout
    return int(out.strip().split("=")[1], 16)  # "throttled=0x50000"


class Health:
    def __init__(self, cfg: dict | None, storage=None) -> None:
        cfg = cfg or {}
        self.interval_s = float(cfg.get("interval_s", 60))
        self.measurement = cfg.get("measurement", "system")
        self._storage = storage
        self._started = time.monotonic()
        self._next_at = self._started  # first sample right away
        self._next_log_at = self._started
        self._failed: set[str] = set()  # values that could not be read, logged once

    def sample(self) -> dict[str, float | int]:
        """Every value that can be read on this machine."""
        readers = {
            "cpu_temp": read_cpu_temp,
            "rss_mb": read_rss_mb,
            "load1": lambda: os.getloadavg()[0],
            "disk_free_pct": read_disk_free_pct,
            "throttled": read_throttled,
            "pi_uptime_h": lambda: float(PROC_UPTIME.read_text().split()[0]) / 3600,
        }
        values: dict[str, float | int] = {}
        for name, reader in readers.items():
            try:
                value = reader()
            except Exception as exc:
                if name not in self._failed:
                    self._failed.add(name)
                    log.debug("Health: cannot read %s: %s: %s", name, type(exc).__name__, exc)
                continue
            values[name] = value if name == "throttled" else round(float(value), 3)
        values["app_uptime_h"] = round((time.monotonic() - self._started) / 3600, 4)
        return values

    def update(self) -> None:
        """Call every reading: samples when the interval has passed."""
        now = time.monotonic()
        if now < self._next_at:
            return
        while self._next_at <= now:  # fixed rate, skips missed samples
            self._next_at += self.interval_s
        values = self.sample()
        if self._storage is not None:
            try:
                self._storage.write_fields(self.measurement, datetime.now(timezone.utc), values)
            except Exception as exc:
                log.debug("Health: write failed: %s: %s", type(exc).__name__, exc)
        if now >= self._next_log_at:
            self._next_log_at = now + LOG_EVERY_S
            log.info("Health: %s", describe(values))


def describe(values: dict) -> str:
    parts = []
    if "cpu_temp" in values:
        parts.append(f"CPU {values['cpu_temp']:.1f} °C")
    if "rss_mb" in values:
        parts.append(f"RAM {values['rss_mb']:.1f} MB")
    if "load1" in values:
        parts.append(f"load {values['load1']:.2f}")
    if "disk_free_pct" in values:
        parts.append(f"disk {values['disk_free_pct']:.0f} % free")
    if "throttled" in values:
        parts.append(f"throttling: {throttled_text(values['throttled'])}")
    parts.append(f"app up {values['app_uptime_h']:.1f} h")
    return ", ".join(parts)
