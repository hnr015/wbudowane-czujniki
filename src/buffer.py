"""Offline buffer for ThingSpeak: sends the windows that did not reach the cloud.

Every reading is in InfluxDB anyway, so nothing is buffered in memory. The app
only remembers the start of the **last window sent** (a small JSON file, so it
survives a restart). When windows are missing after it (no network, refused
login, app restarted after a crash), their averages are computed again in
InfluxDB with the same 60 s buckets (mean of the values, max of the state) and
sent over REST with bulk_update.json:

- up to 960 windows per request (free account), at least 15 s between requests,
- each window with its own timestamp, created_at = window end: the same time a
  live MQTT update arrives (it is sent when the window ends), so the charts look
  the same either way and the timestamps stay unique,
- success only on HTTP 200 with {"success": true}: REST confirms the delivery,
  which MQTT with QoS 0 cannot.

docs/thingspeak.md > Offline buffer has the whole flow.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING

import requests

from src.cloud import FIELDS, STATE_FIELD, Average
from src.state import State

if TYPE_CHECKING:
    from src.storage import Storage

log = logging.getLogger("climate.buffer")

MAX_BULK = 960  # windows per bulk_update request on a free account


class LastSent:
    """Start of the last window sent to ThingSpeak, kept in a JSON file."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self.value: datetime | None = None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            self.value = datetime.fromisoformat(data["last_sent"])
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError) as exc:
            log.warning("Ignoring %s (%s), starting without a backlog", path, exc)

    def set(self, value: datetime) -> None:
        self.value = value
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"last_sent": value.isoformat()}) + "\n", encoding="utf-8")
            os.replace(tmp, self._path)  # atomic: never a half-written file
        except OSError as exc:
            log.warning("Cannot save %s: %s", self._path, exc)


def flux_string(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def flux_time(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Backlog:
    """Reads window averages from InfluxDB and sends them with bulk_update.json."""

    def __init__(self, storage: Storage, channel_id: str, write_api_key: str, cfg: dict,
                 interval_s: int) -> None:
        self._storage = storage
        self._url = f"{cfg['api_url'].rstrip('/')}/channels/{channel_id}/bulk_update.json"
        self._key = write_api_key
        self._timeout_s = float(cfg["timeout_s"])
        self.interval_s = interval_s

    def query(self, start: datetime, stop: datetime) -> str:
        fields = " or ".join(f"r._field == {flux_string(name)}" for name in FIELDS)
        return f'''data = from(bucket: {flux_string(self._storage.bucket)})
  |> range(start: {flux_time(start)}, stop: {flux_time(stop)})
  |> filter(fn: (r) => r._measurement == {flux_string(self._storage.measurement)} and r.host == {flux_string(self._storage.host)})
means = data
  |> filter(fn: (r) => {fields})
  |> aggregateWindow(every: {self.interval_s}s, fn: mean, createEmpty: false, timeSrc: "_start")
worst = data
  |> filter(fn: (r) => r._field == "state")
  |> aggregateWindow(every: {self.interval_s}s, fn: max, createEmpty: false, timeSrc: "_start")
union(tables: [means, worst])
  |> keep(columns: ["_time", "_field", "_value"])'''

    def windows(self, start: datetime, stop: datetime, limit: int = MAX_BULK) -> list[Average]:
        """Averages of the windows in [start, stop) that have data, oldest first."""
        tables = self._storage.query_api().query(self.query(start, stop))
        rows: dict[datetime, dict[str, float]] = {}
        for table in tables:
            for record in table.records:
                value = record.get_value()
                if value is not None:
                    rows.setdefault(record.get_time(), {})[record.get_field()] = float(value)
        result = []
        for time in sorted(rows)[:limit]:
            row = rows[time]
            values = {name: row[name] for name in FIELDS if name in row}
            state = State(int(row.get("state", 0)))
            result.append(Average(time.astimezone(timezone.utc), values, state, count=0))
        return result

    def body(self, windows: list[Average]) -> dict:
        updates = []
        for window in windows:
            # Format from the ThingSpeak bulk-write docs; timestamps must be unique
            end = window.start + timedelta(seconds=self.interval_s)
            update = {"created_at": end.strftime("%Y-%m-%d %H:%M:%S +0000")}
            update.update({FIELDS[name]: round(value, 2) for name, value in window.values.items()})
            update[STATE_FIELD] = int(window.state)
            updates.append(update)
        return {"write_api_key": self._key, "updates": updates}

    def send(self, windows: list[Average]) -> str | None:
        """Send the windows. Returns None on success, else the error text."""
        try:
            resp = requests.post(self._url, json=self.body(windows), timeout=self._timeout_s)
        except requests.RequestException as exc:
            return f"bulk update: {type(exc).__name__}: {exc}"[:200]
        try:
            success = resp.status_code in (200, 202) and resp.json().get("success") is True
        except (ValueError, AttributeError):
            success = False
        if success:
            return None
        return f"bulk update rejected: HTTP {resp.status_code} {resp.text[:120]}"


def backlog_range(last_sent: datetime, current_window: datetime, interval_s: int,
                  max_age: timedelta) -> tuple[datetime, datetime, bool]:
    """First and stop (exclusive) of the missing complete windows, and whether
    older windows were dropped because of max_age."""
    first = last_sent + timedelta(seconds=interval_s)
    oldest = current_window - max_age
    if first < oldest:
        return oldest, current_window, True
    return first, current_window, False
