"""ThingSpeak: averages of the readings over thingspeak.interval_s (60 s), sent over
MQTT with TLS (port 8883) to channels/<CHANNEL_ID>/publish.

Windows follow the clock (12:00:00-12:00:59, 12:01:00-...), the same buckets as
InfluxDB's aggregateWindow(every: 1m), so the offline backlog (#20) matches.
A window is sent when the first reading of the next window arrives:

    field1 mean temperature, field2 mean humidity, field3 mean pressure,
    field4 the worst state in the window (0 normal, 1 warning, 2 error)

Missing / NaN values are left out of the mean, a field with no value is not sent.

The MQTT client runs in paho's background thread and reconnects by itself. The
app starts even without network. While the broker cannot be reached, or a publish
fails, faults() reports E06 (warning) and the window is not sent live.
ThingSpeak supports only QoS 0: the broker confirms nothing, a publish counts as
sent once paho has written it to the socket.

With InfluxDB on, the offline buffer (src/buffer.py) remembers the last window
sent. After a gap, new windows are not sent live: the buffer sends all missing
windows from InfluxDB over REST (bulk_update.json) until it has caught up, then
live MQTT sending goes on. So every window reaches the cloud once, in order.
"""

from __future__ import annotations

import logging
import math
import os
import ssl
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

from dotenv import load_dotenv

from src.config import REPO_ROOT, ConfigError
from src.state import State
from src.validation import ErrorCode, Fault

if TYPE_CHECKING:
    from src.buffer import Backlog, LastSent
    from src.sensors import Reading
    from src.storage import Storage

log = logging.getLogger("climate.cloud")

ENV_KEYS = ("TS_CHANNEL_ID", "TS_MQTT_CLIENT_ID", "TS_MQTT_USERNAME", "TS_MQTT_PASSWORD", "TS_WRITE_API_KEY")
# Reading field -> channel field. field4 is the state.
FIELDS = {"temperature": "field1", "humidity": "field2", "pressure": "field3"}
STATE_FIELD = "field4"
MIN_UPDATE_INTERVAL_S = 15  # free account: one channel update per 15 s


class CloudConfigError(Exception):
    """ThingSpeak settings are missing from .env."""


@dataclass(frozen=True)
class Average:
    """One window ready to send."""

    start: datetime  # window start, UTC
    values: dict[str, float]  # reading field -> mean
    state: State  # worst state in the window
    count: int  # readings in the window

    def payload(self) -> str:
        parts = [f"{FIELDS[name]}={value:.2f}" for name, value in self.values.items()]
        parts.append(f"{STATE_FIELD}={int(self.state)}")
        return "&".join(parts)

    def __str__(self) -> str:
        values = ", ".join(f"{name}={value:.2f}" for name, value in self.values.items())
        readings = f", {self.count} reading{'' if self.count == 1 else 's'}" if self.count else ""
        return f"{self.start:%H:%M} UTC{readings}: {values or 'no values'}, state {self.state.label}"


@dataclass
class Averager:
    """Collects readings and returns the average of a window when the next one starts."""

    interval_s: int
    _window: int | None = None
    _sums: dict[str, float] = field(default_factory=dict)
    _counts: dict[str, int] = field(default_factory=dict)
    _state: State = State.NORMAL
    _readings: int = 0

    @property
    def window_start(self) -> datetime | None:
        """Start of the window being collected (not complete yet)."""
        if self._window is None:
            return None
        return datetime.fromtimestamp(self._window * self.interval_s, timezone.utc)

    def add(self, timestamp: datetime, reading: Reading | None, state: State) -> Average | None:
        window = int(timestamp.timestamp()) // self.interval_s
        done = None
        if self._window is not None and window != self._window:
            done = self._finish()
        if self._window != window:
            self._window = window
            self._sums, self._counts, self._state, self._readings = {}, {}, State.NORMAL, 0
        self._readings += 1
        self._state = max(self._state, state)
        if reading is not None:
            for name in FIELDS:
                value = getattr(reading, name)
                if value is not None and math.isfinite(value):
                    self._sums[name] = self._sums.get(name, 0.0) + value
                    self._counts[name] = self._counts.get(name, 0) + 1
        return done

    def _finish(self) -> Average:
        start = datetime.fromtimestamp(self._window * self.interval_s, timezone.utc)
        values = {name: self._sums[name] / self._counts[name] for name in FIELDS if self._counts.get(name)}
        return Average(start, values, State(self._state), self._readings)


class ThingSpeak:
    def __init__(self, channel_id: str, client_id: str, username: str, password: str,
                 cfg: dict, client=None, backlog: Backlog | None = None,
                 last_sent: LastSent | None = None) -> None:
        self.interval_s = int(cfg.get("interval_s", 60))
        if self.interval_s < MIN_UPDATE_INTERVAL_S:
            raise ConfigError(f"thingspeak.interval_s must be at least {MIN_UPDATE_INTERVAL_S} (free account limit)")
        self._host = cfg["mqtt_host"]
        self._port = int(cfg["mqtt_port"])
        self._timeout_s = float(cfg["timeout_s"])
        self.topic = f"channels/{channel_id}/publish"
        self._averager = Averager(self.interval_s)
        self._lock = threading.Lock()
        self._connected = False
        self._connect_error: str | None = None
        self._publish_error: str | None = None
        self._started_at = time.monotonic()
        self._last_publish = -math.inf  # last update of any kind (MQTT or REST)
        self._backlog = backlog
        self._last_sent = last_sent
        self._max_backlog = timedelta(hours=float(cfg.get("backlog_max_hours", 168)))
        self._backlog_note: str | None = None  # last logged backlog problem, logged once

        if client is None:
            import paho.mqtt.client as mqtt

            client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id,
                                 protocol=mqtt.MQTTv311)
            if self._port == 8883:
                client.tls_set(cert_reqs=ssl.CERT_REQUIRED)  # verify the broker's certificate
            else:
                log.warning("MQTT port %d: no TLS, credentials and data go in plain text", self._port)
        client.username_pw_set(username, password)
        client.reconnect_delay_set(min_delay=1, max_delay=60)
        client.on_connect = self._on_connect
        client.on_disconnect = self._on_disconnect
        self._client = client

    @classmethod
    def from_env(cls, cfg: dict, storage: Storage | None = None) -> ThingSpeak:
        """With storage, missing windows are sent later from InfluxDB (offline buffer)."""
        load_dotenv(REPO_ROOT / ".env")
        env = {key: os.getenv(key, "").strip() for key in ENV_KEYS}
        missing = [key for key, value in env.items() if not value]
        if missing:
            raise CloudConfigError(
                f"missing {', '.join(missing)} in .env (docs/thingspeak.md), or run with --no-cloud"
            )
        if not env["TS_CHANNEL_ID"].isdigit():
            raise CloudConfigError(f"TS_CHANNEL_ID must be the numeric channel ID, got '{env['TS_CHANNEL_ID']}'")
        backlog = last_sent = None
        if storage is not None:
            from src.buffer import Backlog, LastSent

            backlog = Backlog(storage, env["TS_CHANNEL_ID"], env["TS_WRITE_API_KEY"], cfg,
                              int(cfg.get("interval_s", 60)))
            last_sent = LastSent(REPO_ROOT / cfg.get("state_file", "data/thingspeak.json"))
        return cls(env["TS_CHANNEL_ID"], env["TS_MQTT_CLIENT_ID"], env["TS_MQTT_USERNAME"],
                   env["TS_MQTT_PASSWORD"], cfg, backlog=backlog, last_sent=last_sent)

    # MQTT connection (callbacks run in paho's thread)

    def start(self) -> None:
        """Connect in the background: the app does not wait for the network."""
        self._started_at = time.monotonic()
        self._client.connect_async(self._host, self._port, keepalive=60)
        self._client.loop_start()
        log.info("ThingSpeak: connecting to %s:%d, sending %d s averages to %s, offline buffer %s",
                 self._host, self._port, self.interval_s, self.topic,
                 "on" if self._backlog else "off (needs InfluxDB)")
        if self._last_sent is not None and self._last_sent.value is not None:
            log.info("ThingSpeak: last window sent %s UTC", f"{self._last_sent.value:%Y-%m-%d %H:%M}")

    def _on_connect(self, client, userdata, flags, reason_code, properties) -> None:
        with self._lock:
            if reason_code.is_failure:
                error = f"MQTT login refused: {reason_code}"
                if error != self._connect_error:
                    log.warning("ThingSpeak: %s", error)
                self._connected, self._connect_error = False, error
            else:
                self._connected, self._connect_error = True, None
                log.info("ThingSpeak: connected to %s:%d", self._host, self._port)

    def _on_disconnect(self, client, userdata, flags, reason_code, properties) -> None:
        with self._lock:
            if self._connected:
                log.warning("ThingSpeak: disconnected (%s), reconnecting", reason_code)
            self._connected = False
            if self._connect_error is None:
                self._connect_error = f"MQTT disconnected: {reason_code}"

    # Main loop side

    def faults(self) -> list[Fault]:
        """E06 while the broker cannot be reached or the last publish failed."""
        with self._lock:
            connected, connect_error, publish_error = self._connected, self._connect_error, self._publish_error
        if not connected:
            if connect_error is None and time.monotonic() - self._started_at < self._timeout_s:
                return []  # still connecting after start
            return [Fault(ErrorCode.NETWORK, connect_error or f"no MQTT connection to {self._host}:{self._port}")]
        if publish_error:
            return [Fault(ErrorCode.NETWORK, publish_error)]
        return []

    def add(self, timestamp: datetime, reading: Reading | None, state: State) -> None:
        """Add a reading; sends the previous window when a new one starts."""
        average = self._averager.add(timestamp, reading, state)
        if average is not None:
            self._handle(average)
        if self._backlog is not None:
            self._backlog_step()

    def _handle(self, average: Average) -> None:
        if self._backlog is None or self._last_sent is None:
            self.publish(average)
            return
        last = self._last_sent.value
        step = timedelta(seconds=self.interval_s)
        if last is not None and average.start != last + step:
            log.debug("ThingSpeak: %s waits for the backlog", average)
            return  # a gap before it: the backlog sends it, in order
        if self.publish(average):
            self._last_sent.set(average.start)
        elif last is None:
            self._last_sent.set(average.start - step)  # the gap starts with this window

    def _backlog_step(self) -> None:
        """Send one batch of missing windows, if there are any and it is allowed now."""
        from src.buffer import MAX_BULK, backlog_range

        last, current = self._last_sent.value, self._averager.window_start
        if last is None or current is None:
            return
        first, stop, dropped = backlog_range(last, current, self.interval_s, self._max_backlog)
        if first >= stop:
            return  # caught up
        with self._lock:
            connected = self._connected
        if not connected or time.monotonic() - self._last_publish < MIN_UPDATE_INTERVAL_S:
            return  # wait for the network / the rate limit
        if dropped:
            log.warning("ThingSpeak backlog: windows before %s UTC are older than %s, not sent",
                        f"{first:%Y-%m-%d %H:%M}", self._max_backlog)
        try:
            windows = self._backlog.windows(first, stop)
        except Exception as exc:  # InfluxDB down: E05 is reported by storage, try again later
            self._note(f"cannot read InfluxDB: {type(exc).__name__}: {exc}"[:200])
            return
        span = f"{first:%H:%M}-{stop - timedelta(seconds=self.interval_s):%H:%M} UTC"
        if not windows:  # the app was not running then: nothing to send
            log.info("ThingSpeak backlog: no data in InfluxDB for %s, nothing to send", span)
            self._last_sent.set(stop - timedelta(seconds=self.interval_s))
            return
        error = self._backlog.send(windows)
        self._last_publish = time.monotonic()
        with self._lock:
            self._publish_error = error
        if error:
            self._note(error)
            return
        self._backlog_note = None
        complete = len(windows) < MAX_BULK
        self._last_sent.set(stop - timedelta(seconds=self.interval_s) if complete else windows[-1].start)
        log.info("ThingSpeak backlog: sent %d window%s over REST (%s)%s", len(windows),
                 "" if len(windows) == 1 else "s", span, "" if complete else ", more to come")

    def _note(self, problem: str) -> None:
        """Log a backlog problem once, not every reading."""
        if problem != self._backlog_note:
            log.warning("ThingSpeak backlog: %s", problem)
        self._backlog_note = problem

    def publish(self, average: Average) -> bool:
        with self._lock:
            connected = self._connected
        if not connected:
            later = " (the offline buffer sends it later)" if self._backlog else ""
            log.warning("ThingSpeak: not connected, average of %s not sent%s", average, later)
            return False
        if time.monotonic() - self._last_publish < MIN_UPDATE_INTERVAL_S:
            log.warning("ThingSpeak: last update less than %d s ago, average of %s skipped",
                        MIN_UPDATE_INTERVAL_S, average)
            return False
        info = self._client.publish(self.topic, average.payload(), qos=0)
        with self._lock:
            if info.rc != 0:
                self._publish_error = f"MQTT publish failed (code {info.rc}), average of {average.start:%H:%M} UTC"
                log.warning("ThingSpeak: %s", self._publish_error)
                return False
            self._publish_error = None
        self._last_publish = time.monotonic()
        log.info("ThingSpeak: sent %s", average)
        return True

    def close(self) -> None:
        self._client.disconnect()
        self._client.loop_stop()
