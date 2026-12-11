"""Buzzer on the Maker HAT Base (GPIO26): sounds the alarm in the error state.

The buzzer is driven with PWM (gpiozero PWMOutputDevice, 50 % duty at
buzzer.frequency_hz), which a piezo buzzer needs to make a tone. The alarm
pattern runs in a background thread, so it does not hold up the main loop.

When the state becomes error, the buzzer plays `beeps` short beeps, waits
`repeat_s` seconds and plays them again, until the state leaves error.

Test on the Pi from the repo root (plays the pattern once):
    .venv/bin/python -m src.buzzer
"""

from __future__ import annotations

import logging
import threading

from src.config import ConfigError
from src.state import State

log = logging.getLogger("climate.buzzer")

DUTY = 0.5  # square wave: the loudest tone from a piezo buzzer


class BuzzerError(Exception):
    """The buzzer pin could not be opened."""


def parse_config(cfg: dict) -> dict:
    try:
        settings = {
            "pin": int(cfg["pin"]),
            "frequency_hz": float(cfg["frequency_hz"]),
            "beeps": int(cfg["beeps"]),
            "beep_s": float(cfg["beep_s"]),
            "pause_s": float(cfg["pause_s"]),
            "repeat_s": float(cfg["repeat_s"]),
        }
    except (KeyError, TypeError, ValueError) as exc:
        raise ConfigError(
            "buzzer: needs pin, frequency_hz, beeps, beep_s, pause_s and repeat_s"
        ) from exc
    if not 1 <= settings["frequency_hz"] <= 10000:
        raise ConfigError("buzzer.frequency_hz must be between 1 and 10000")
    if settings["beeps"] < 1 or settings["beep_s"] <= 0 or settings["pause_s"] < 0 or settings["repeat_s"] < 0:
        raise ConfigError("buzzer: beeps >= 1, beep_s > 0, pause_s >= 0 and repeat_s >= 0 (0 = play once)")
    return settings


class Buzzer:
    def __init__(self, cfg: dict, pin_factory=None) -> None:
        self.settings = parse_config(cfg)
        try:
            from gpiozero import PWMOutputDevice

            self._device = PWMOutputDevice(
                self.settings["pin"], frequency=self.settings["frequency_hz"],
                initial_value=0, pin_factory=pin_factory,
            )
        except Exception as exc:  # no GPIO (not a Pi), pin in use, missing lgpio ...
            raise BuzzerError(f"cannot open buzzer on GPIO{self.settings['pin']}: {type(exc).__name__}: {exc}") from exc
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.alarm_on = False

    def update(self, state: State | None) -> None:
        """Call once per reading: starts the alarm on entering error, stops it on leaving."""
        if state is State.ERROR and not self.alarm_on:
            self.start_alarm()
        elif state is not State.ERROR and self.alarm_on:
            self.stop_alarm()

    def start_alarm(self) -> None:
        self.stop_alarm()
        self.alarm_on = True
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="buzzer", daemon=True)
        self._thread.start()
        log.info("Buzzer alarm on")

    def stop_alarm(self) -> None:
        was_on = self.alarm_on
        self.alarm_on = False
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None
        self._set(False)
        if was_on:
            log.info("Buzzer alarm off")

    def play_pattern(self) -> bool:
        """Play the beeps once. Returns False if stopped in the middle."""
        cfg = self.settings
        for i in range(cfg["beeps"]):
            self._set(True)
            stopped = self._stop.wait(cfg["beep_s"])
            self._set(False)
            if stopped:
                return False
            if i < cfg["beeps"] - 1 and self._stop.wait(cfg["pause_s"]):
                return False
        return True

    def _run(self) -> None:
        try:
            while self.play_pattern():
                if self.settings["repeat_s"] <= 0 or self._stop.wait(self.settings["repeat_s"]):
                    break
        except Exception:  # a GPIO error must not kill the program silently
            log.exception("Buzzer failed")
        finally:
            self._set(False)

    def _set(self, on: bool) -> None:
        with self._lock:
            if not self._device.closed:
                self._device.value = DUTY if on else 0

    def close(self) -> None:
        self.stop_alarm()
        with self._lock:
            self._device.close()


def main() -> None:
    """Hardware test: play the alarm pattern once."""
    from src.config import load_config

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    try:
        buzzer = Buzzer(load_config()["buzzer"])
    except (BuzzerError, ConfigError) as exc:
        log.critical("%s", exc)
        raise SystemExit(1) from exc
    cfg = buzzer.settings
    log.info("Playing %d beeps at %g Hz on GPIO%d", cfg["beeps"], cfg["frequency_hz"], cfg["pin"])
    try:
        buzzer.play_pattern()
    finally:
        buzzer.close()


if __name__ == "__main__":
    main()
