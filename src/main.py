"""Main loop, every sampling interval: read the Sense HAT, validate, set the system
state (normal / warning / error), store in InfluxDB, update the LCD, sound the
buzzer on error, send 60 s averages to ThingSpeak.

Run on the Pi from the repo root:
    .venv/bin/python -m src.main               # normal run
    .venv/bin/python -m src.main --no-storage  # sensors + validation only, nothing written
    .venv/bin/python -m src.main --no-buzzer   # without the buzzer alarm
    .venv/bin/python -m src.main --no-lcd      # without the LCD
    .venv/bin/python -m src.main --no-cloud    # without ThingSpeak
"""

from __future__ import annotations

import argparse
import logging
import time
from datetime import datetime, timezone

from src.buzzer import Buzzer, BuzzerError
from src.cloud import CloudConfigError, ThingSpeak
from src.config import ConfigError, load_config
from src.lcd import ILI9341, LcdError
from src.screen import Screen
from src.sensors import SenseHatSensors, SensorError
from src.state import StateMachine
from src.storage import Storage, StorageConfigError
from src.validation import Severity, Validator

log = logging.getLogger("climate")


def log_faults(faults) -> None:
    for fault in faults:
        level = logging.ERROR if fault.error.severity is Severity.ERROR else logging.WARNING
        log.log(level, "%s", fault)


def run(cfg: dict, storage: Storage | None, buzzer: Buzzer | None,
        screen: Screen | None = None, cloud: ThingSpeak | None = None) -> None:
    interval_s = float(cfg["sampling"]["interval_s"])
    validator = Validator(cfg["validation"])
    states = StateMachine(cfg.get("state") or {})
    sensors = SenseHatSensors()
    log.info(
        "Reading Sense HAT every %s s, storage %s, buzzer %s, LCD %s, cloud %s (Ctrl+C to stop)",
        interval_s, "InfluxDB" if storage else "off", "on" if buzzer else "off",
        "on" if screen else "off", "ThingSpeak" if cloud else "off",
    )

    next_at = time.monotonic()
    while True:
        try:
            reading = sensors.read()
        except SensorError as exc:
            reading = None
            timestamp = datetime.now(timezone.utc)
            faults = validator.no_response(exc)
        else:
            timestamp = reading.timestamp
            faults = validator.validate(reading)
            log.info("%s", reading)

        if cloud is not None:  # E06 while ThingSpeak cannot be reached
            faults += cloud.faults()
        status = states.evaluate(reading, faults)
        if storage is not None:
            write_faults = storage.write(timestamp, reading, faults, status.state)
            if write_faults:  # E05 is an error too, re-evaluate with it
                faults += write_faults
                status = states.evaluate(reading, faults)
        log_faults(faults)
        states.apply(status)
        if screen is not None:
            screen.show(reading, status)
        if buzzer is not None:
            buzzer.update(status.state)
        if cloud is not None:
            cloud.add(timestamp, reading, status.state)

        # Fixed rate: schedule from the previous slot, not from "now",
        # so the interval does not drift by the time a read takes.
        next_at += interval_s
        now = time.monotonic()
        if next_at < now:  # an iteration took longer than the interval
            next_at = now
        time.sleep(next_at - now)


def main() -> None:
    parser = argparse.ArgumentParser(description="Indoor climate monitor")
    parser.add_argument("--no-storage", action="store_true",
                        help="do not write to InfluxDB (sensor test)")
    parser.add_argument("--no-buzzer", action="store_true",
                        help="do not sound the buzzer in the error state")
    parser.add_argument("--no-lcd", action="store_true",
                        help="do not use the LCD")
    parser.add_argument("--no-cloud", action="store_true",
                        help="do not send to ThingSpeak")
    args = parser.parse_args()

    cfg = load_config()
    logging.basicConfig(
        level=cfg.get("logging", {}).get("level", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    storage = None
    buzzer = None
    screen = None
    cloud = None
    try:
        if not args.no_storage:
            storage = Storage.from_env(cfg["storage"])
        if not args.no_cloud:
            # With InfluxDB, the offline buffer sends missed windows later from it
            cloud = ThingSpeak.from_env(cfg["thingspeak"], storage)
            cloud.start()
        if not args.no_buzzer:
            try:
                buzzer = Buzzer(cfg["buzzer"])
            except BuzzerError as exc:
                # The buzzer is only one of the alarms: keep measuring without it
                log.error("%s, running without the buzzer", exc)
        if not args.no_lcd:
            try:
                screen = Screen(ILI9341(cfg["lcd"]))
            except LcdError as exc:
                # The readings still go to InfluxDB and Grafana
                log.error("%s, running without the LCD", exc)
        run(cfg, storage, buzzer, screen, cloud)
    except KeyboardInterrupt:
        log.info("Stopped")
    except (SensorError, StorageConfigError, CloudConfigError, ConfigError) as exc:
        log.critical("%s", exc)
        raise SystemExit(1) from exc
    finally:
        if cloud is not None:
            cloud.close()
        if screen is not None:
            screen.close()  # display off: no stale values on the screen
        if buzzer is not None:
            buzzer.close()
        if storage is not None:
            storage.close()


if __name__ == "__main__":
    main()
