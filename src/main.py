"""Main loop for all modules. Every sampling interval (10 s):

    read the Sense HAT -> validate (E01-E04) -> ThingSpeak link (E06) -> state
    -> InfluxDB (E05) -> log -> LCD -> buzzer -> ThingSpeak averages + backlog
    -> system health (every health.interval_s, src/health.py)

Run on the Pi from the repo root:
    .venv/bin/python -m src.main               # normal run
    .venv/bin/python -m src.main --no-storage  # without InfluxDB (no offline buffer either)
    .venv/bin/python -m src.main --no-buzzer   # without the buzzer alarm
    .venv/bin/python -m src.main --no-lcd      # without the LCD
    .venv/bin/python -m src.main --no-cloud    # without ThingSpeak
    .venv/bin/python -m src.main --inject hot  # test mode: inject a sensor fault (src/testmode.py)

Graceful shutdown: Ctrl+C (SIGINT) or `kill` / `systemctl stop` (SIGTERM) finish the
current iteration, then every module is closed: MQTT disconnected, LCD off, buzzer
silent, InfluxDB client closed. A second Ctrl+C stops at once.

Exit codes: 0 stopped, 1 configuration / start error or repeated unexpected errors
(so a service manager can restart the app).
"""

from __future__ import annotations

import argparse
import logging
import signal
import threading
import time
from collections import Counter
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler

from src.buzzer import Buzzer, BuzzerError
from src.calibration import Calibration
from src.cloud import CloudConfigError, ThingSpeak
from src.config import REPO_ROOT, ConfigError, load_config
from src.health import Health
from src.lcd import ILI9341, LcdError
from src.screen import Screen
from src.sensors import SenseHatSensors, SensorError
from src.state import StateMachine
from src.storage import Storage, StorageConfigError
from src.testmode import MODES, FaultInjector
from src.validation import Severity, Validator

log = logging.getLogger("climate")

# Unexpected exceptions in this many iterations in a row stop the app (exit 1)
MAX_CONSECUTIVE_ERRORS = 5
# A fault that stays active is logged again after this many seconds
FAULT_REMINDER_S = 600
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


class TooManyErrors(Exception):
    """The loop keeps failing with unexpected exceptions."""


def setup_logging(cfg: dict) -> None:
    """Console (the systemd journal under a service) and, if set, a rotating file."""
    level = cfg.get("level", "INFO")
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    file = cfg.get("file")
    if file:
        path = REPO_ROOT / file
        path.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(RotatingFileHandler(path, maxBytes=int(cfg.get("max_bytes", 1_000_000)),
                                            backupCount=int(cfg.get("backups", 5)), encoding="utf-8"))
    logging.basicConfig(level=level, format=LOG_FORMAT, handlers=handlers, force=True)
    # Libraries log every HTTP request at DEBUG/INFO: keep only their problems
    for name in ("urllib3", "influxdb_client"):
        logging.getLogger(name).setLevel(logging.WARNING)


class FaultLog:
    """Logs a fault when it appears, reminds every FAULT_REMINDER_S while it stays,
    and logs when it is cleared, instead of the same line every reading."""

    def __init__(self) -> None:
        self._logged_at: dict[str, float] = {}  # active code -> when it was last logged

    def update(self, faults) -> None:
        now = time.monotonic()
        by_code: dict[str, list] = {}
        for fault in faults:
            by_code.setdefault(fault.error.code, []).append(fault)
        for code, same in by_code.items():
            last = self._logged_at.get(code)
            if last is not None and now - last < FAULT_REMINDER_S:
                continue
            level = logging.ERROR if same[0].error.severity is Severity.ERROR else logging.WARNING
            for fault in same:
                log.log(level, "%s%s", fault, "" if last is None else " (still active)")
            self._logged_at[code] = now
        for code in sorted(self._logged_at.keys() - by_code.keys()):
            log.info("%s cleared", code)
            del self._logged_at[code]


def duration(seconds: float) -> str:
    minutes = int(seconds) // 60
    hours, minutes = divmod(minutes, 60)
    days, hours = divmod(hours, 24)
    if days:
        return f"{days} d {hours} h"
    return f"{hours} h {minutes} min" if hours else f"{minutes} min"


class App:
    """All modules of the monitor. Optional modules are None when turned off."""

    def __init__(self, cfg: dict, storage: Storage | None = None, buzzer: Buzzer | None = None,
                 screen: Screen | None = None, cloud: ThingSpeak | None = None,
                 sensors: SenseHatSensors | None = None, health: Health | None = None) -> None:
        self.interval_s = float(cfg["sampling"]["interval_s"])
        self.validator = Validator(cfg["validation"])
        self.states = StateMachine(cfg.get("state") or {})
        self.storage, self.buzzer, self.screen, self.cloud = storage, buzzer, screen, cloud
        self.health = health
        if sensors is None:
            calibration = Calibration.from_config(cfg.get("calibration"))
            if calibration.active:
                log.info("Calibration: %s", calibration)
            sensors = SenseHatSensors(calibration)
        self.sensors = sensors
        self.stop_event = threading.Event()
        self.fault_log = FaultLog()
        self.readings = 0
        self.fault_counts: Counter[str] = Counter()
        self.started = time.monotonic()

    def step(self) -> None:
        """One iteration: read, validate, set the state, store, show, alarm, send."""
        try:
            reading = self.sensors.read()
        except SensorError as exc:
            reading = None
            timestamp = datetime.now(timezone.utc)
            faults = self.validator.no_response(exc)
        else:
            timestamp = reading.timestamp
            faults = self.validator.validate(reading)
            log.info("%s", reading)
        self.readings += 1

        if self.cloud is not None:  # E06 while ThingSpeak cannot be reached
            faults += self.cloud.faults()
        status = self.states.evaluate(reading, faults)
        if self.storage is not None:
            write_faults = self.storage.write(timestamp, reading, faults, status.state)
            if write_faults:  # E05 is an error too, re-evaluate with it
                faults += write_faults
                status = self.states.evaluate(reading, faults)
        self.fault_log.update(faults)
        self.fault_counts.update({fault.error.code for fault in faults})
        self.states.apply(status)

        if self.screen is not None:
            self.screen.show(reading, status)
        if self.buzzer is not None:
            self.buzzer.update(status.state)
        if self.cloud is not None:
            self.cloud.add(timestamp, reading, status.state)
        if self.health is not None:
            self.health.update()

    def run(self) -> None:
        """Run step() every interval until stop() is called."""
        log.info(
            "Running: Sense HAT every %g s, storage %s, LCD %s, buzzer %s, cloud %s",
            self.interval_s, "InfluxDB" if self.storage else "off", "on" if self.screen else "off",
            "on" if self.buzzer else "off", "ThingSpeak" if self.cloud else "off",
        )
        errors_in_a_row = 0
        next_at = time.monotonic()
        while not self.stop_event.is_set():
            try:
                self.step()
            except Exception:
                # A bug or an unexpected library error: log it with the traceback and go
                # on, the next reading may work. Stop if it keeps happening.
                errors_in_a_row += 1
                log.exception("Unexpected error in the main loop (%d in a row)", errors_in_a_row)
                if errors_in_a_row >= MAX_CONSECUTIVE_ERRORS:
                    raise TooManyErrors(f"{errors_in_a_row} unexpected errors in a row") from None
            else:
                errors_in_a_row = 0

            # Fixed rate: schedule from the previous slot, not from "now",
            # so the interval does not drift by the time an iteration takes.
            next_at += self.interval_s
            now = time.monotonic()
            if next_at < now:  # an iteration took longer than the interval
                log.debug("Iteration took %.1f s longer than the interval", now - next_at)
                next_at = now
            self.stop_event.wait(next_at - now)  # returns at once on stop()

    def stop(self, reason: str = "") -> None:
        if not self.stop_event.is_set():
            log.info("Stopping%s", f" ({reason})" if reason else "")
        self.stop_event.set()

    def summary(self) -> str:
        faults = ", ".join(f"{code} x{n}" for code, n in sorted(self.fault_counts.items())) or "no faults"
        return f"ran {duration(time.monotonic() - self.started)}, {self.readings} readings, {faults}"


def close_all(*modules) -> None:
    """Close each module; one failing close must not skip the others."""
    for name, module in modules:
        if module is None:
            continue
        try:
            module.close()
        except Exception as exc:
            log.warning("Closing %s failed: %s: %s", name, type(exc).__name__, exc)


def install_signal_handlers(app: App) -> None:
    def handler(signum, frame):
        app.stop(signal.Signals(signum).name)
        # A second Ctrl+C stops at once (default behaviour)
        signal.signal(signal.SIGINT, signal.default_int_handler)

    signal.signal(signal.SIGINT, handler)
    signal.signal(signal.SIGTERM, handler)


def main() -> None:
    parser = argparse.ArgumentParser(description="Indoor climate monitor")
    parser.add_argument("--no-storage", action="store_true",
                        help="do not write to InfluxDB (no offline buffer either)")
    parser.add_argument("--no-buzzer", action="store_true",
                        help="do not sound the buzzer in the error state")
    parser.add_argument("--no-lcd", action="store_true", help="do not use the LCD")
    parser.add_argument("--no-cloud", action="store_true", help="do not send to ThingSpeak")
    test = parser.add_argument_group(
        "test mode", "inject a sensor fault, see docs/testing.md. Faults: "
        + "; ".join(f"{name}: {text}" for name, text in MODES.items()))
    test.add_argument("--inject", choices=MODES, metavar="FAULT", help="fault to inject (list above)")
    test.add_argument("--inject-after", type=float, default=30, metavar="S",
                      help="start the fault after S seconds (default 30)")
    test.add_argument("--inject-for", type=float, default=120, metavar="S",
                      help="keep it for S seconds, 0 = until stopped (default 120)")
    test.add_argument("--interval", type=float, metavar="S",
                      help="override sampling.interval_s, e.g. 1 to reach E03 faster")
    args = parser.parse_args()

    cfg = load_config()
    if args.interval:
        cfg["sampling"]["interval_s"] = args.interval
    setup_logging(cfg.get("logging") or {})
    log.info("Starting the indoor climate monitor%s", " in TEST MODE" if args.inject else "")

    storage = buzzer = screen = cloud = None
    app = None
    exit_code = 0
    try:
        if not args.no_storage:
            # Test points are tagged, so they can be told apart / deleted later
            storage = Storage.from_env(cfg["storage"], tags={"test": "true"} if args.inject else None)
        if not args.no_cloud:
            # With InfluxDB, the offline buffer sends missed windows later from it
            cloud = ThingSpeak.from_env(cfg["thingspeak"], storage)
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
        app = App(cfg, storage, buzzer, screen, cloud, health=Health(cfg.get("health"), storage))
        if args.inject:
            app.sensors = FaultInjector(app.sensors, args.inject, args.inject_after, args.inject_for)
        install_signal_handlers(app)
        if cloud is not None:
            cloud.start()
        app.run()
    except KeyboardInterrupt:  # second Ctrl+C, or Ctrl+C during start
        log.info("Interrupted")
    except (SensorError, StorageConfigError, CloudConfigError, ConfigError) as exc:
        log.critical("%s", exc)
        exit_code = 1
    except TooManyErrors as exc:
        log.critical("%s, exiting", exc)
        exit_code = 1
    finally:
        # Cloud first (MQTT disconnect), then the outputs, storage last
        close_all(("ThingSpeak", cloud), ("LCD", screen), ("buzzer", buzzer), ("InfluxDB", storage))
        if app is not None:
            log.info("Stopped: %s", app.summary())
        logging.shutdown()
    if exit_code:
        raise SystemExit(exit_code)


if __name__ == "__main__":
    main()
