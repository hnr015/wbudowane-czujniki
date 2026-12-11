#!/usr/bin/env python3
"""Check that the Raspberry Pi is ready for this project.

Run on the Pi after scripts/setup_pi.sh and a reboot:
    .venv/bin/python scripts/check_pi.py

Exits with code 1 if any check fails.
"""

import grp
import importlib
import os
import platform
import sys
from importlib.metadata import version
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

# Python modules the app needs (import name -> pip package for messages)
MODULES = {
    "dotenv": "python-dotenv",
    "yaml": "PyYAML",
    "influxdb_client": "influxdb-client",
    "paho.mqtt.client": "paho-mqtt",
    "requests": "requests",
    "gpiozero": "gpiozero",
    "lgpio": "python3-lgpio (apt)",
    "spidev": "spidev",
    "PIL": "Pillow",
    "luma.lcd": "luma.lcd",
}

failed = 0


def check(name, fn):
    global failed
    try:
        detail = fn()
    except Exception as exc:
        failed += 1
        print(f"[FAIL] {name}: {exc}")
    else:
        print(f"[ OK ] {name}" + (f": {detail}" if detail else ""))


def os_64bit():
    machine = platform.machine()
    if machine != "aarch64":
        raise RuntimeError(f"expected aarch64, got {machine}")
    return machine


def in_venv():
    if sys.prefix == sys.base_prefix:
        raise RuntimeError("not running inside .venv, use .venv/bin/python")
    return sys.prefix


def device(path):
    def fn():
        if not Path(path).exists():
            raise FileNotFoundError(f"{path} missing (interface disabled or no reboot yet)")
    return fn


def groups():
    mine = {grp.getgrgid(g).gr_name for g in os.getgroups()}
    missing = {"gpio", "i2c", "spi"} - mine
    if missing:
        raise RuntimeError(f"not in group(s) {', '.join(sorted(missing))}; log out and back in or reboot")
    return "gpio, i2c, spi"


def modules():
    missing = []
    for module, package in MODULES.items():
        try:
            importlib.import_module(module)
        except ImportError:
            missing.append(package)
    if missing:
        raise ImportError("missing: " + ", ".join(missing))
    return f"{len(MODULES)} modules, gpiozero {version('gpiozero')}"


def sense_hat():
    from sense_hat import SenseHat

    s = SenseHat()
    s.get_pressure()  # first LPS25HB reading after start can be 0
    return (
        f"T(HTS221)={s.get_temperature_from_humidity():.1f} °C, "
        f"T(LPS25HB)={s.get_temperature_from_pressure():.1f} °C, "
        f"RH={s.get_humidity():.1f} %, p={s.get_pressure():.1f} hPa"
    )


def spi_lcd():
    import spidev

    dev = spidev.SpiDev()
    dev.open(0, 1)  # SPI0, CE1 (LCD)
    dev.close()
    return "/dev/spidev0.1 opens"


def env_file():
    env = REPO / ".env"
    if not env.exists():
        raise FileNotFoundError("no .env, run: cp .env.example .env")
    if env.stat().st_mode & 0o077:
        return "exists (tip: chmod 600 .env)"
    return "exists, mode 600"


check("64-bit OS", os_64bit)
check("Python venv", in_venv)
check("I2C enabled", device("/dev/i2c-1"))
check("SPI enabled (LCD on CE1)", device("/dev/spidev0.1"))
check("User groups", groups)
check("Python packages", modules)
check("Sense HAT", sense_hat)
check("SPI device", spi_lcd)
check(".env", env_file)

print()
if failed:
    print(f"{failed} check(s) failed, see docs/pi-setup.md > Troubleshooting")
    sys.exit(1)
print("All checks passed.")
