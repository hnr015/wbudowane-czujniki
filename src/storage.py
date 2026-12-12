"""Local storage: every reading is written to InfluxDB.

Connection settings come from .env (INFLUX_URL, INFLUX_TOKEN, INFLUX_ORG,
INFLUX_BUCKET), the measurement name and timeout from config/config.yaml.
A failed write is reported as E05 and does not stop the loop.
"""

from __future__ import annotations

import math
import os
import socket
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from dotenv import load_dotenv
from influxdb_client import InfluxDBClient, Point, WritePrecision
from influxdb_client.client.write_api import SYNCHRONOUS

from src.config import REPO_ROOT
from src.validation import QUANTITIES, ErrorCode, Fault

if TYPE_CHECKING:
    from src.sensors import Reading
    from src.state import State

ENV_KEYS = ("INFLUX_URL", "INFLUX_TOKEN", "INFLUX_ORG", "INFLUX_BUCKET")


def flux_string(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def flux_time(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class StorageConfigError(Exception):
    """InfluxDB settings are missing from .env."""


class Storage:
    def __init__(self, url: str, token: str, org: str, bucket: str,
                 measurement: str, timeout_s: float, tags: dict[str, str] | None = None) -> None:
        self._client = InfluxDBClient(url=url, token=token, org=org, timeout=int(timeout_s * 1000))
        # Synchronous: each write either succeeds or raises right away, so a
        # failure can be reported as E05 in the same loop iteration.
        self._write_api = self._client.write_api(write_options=SYNCHRONOUS)
        self._bucket = bucket
        self._measurement = measurement
        self._host = socket.gethostname()
        self._tags = tags or {}  # extra tags, e.g. test=true in test mode

    @classmethod
    def from_env(cls, cfg: dict, tags: dict[str, str] | None = None) -> Storage:
        load_dotenv(REPO_ROOT / ".env")
        env = {key: os.getenv(key, "") for key in ENV_KEYS}
        missing = [key for key, value in env.items() if not value]
        if missing:
            raise StorageConfigError(
                f"missing {', '.join(missing)} in .env, run scripts/setup_influxdb.sh"
            )
        return cls(
            url=env["INFLUX_URL"],
            token=env["INFLUX_TOKEN"],
            org=env["INFLUX_ORG"],
            bucket=env["INFLUX_BUCKET"],
            measurement=cfg["measurement"],
            timeout_s=float(cfg["timeout_s"]),
            tags=tags,
        )

    def point(self, timestamp: datetime, reading: Reading | None, faults: list[Fault], state: State) -> Point:
        """One point per reading: valid values as float fields, error codes and system state."""
        point = Point(self._measurement).tag("host", self._host).time(timestamp, WritePrecision.S)
        for key, value in self._tags.items():
            point.tag(key, value)
        if reading is not None:
            for name in QUANTITIES:
                value = getattr(reading, name)
                # InfluxDB rejects NaN/inf; float() keeps the field type constant.
                if value is not None and math.isfinite(value):
                    point.field(name, float(value))
        # Always present, "" when the reading is fine, e.g. "E03,E04" otherwise.
        point.field("error_code", ",".join(sorted({f.error.code for f in faults})))
        # 0 normal, 1 warning, 2 error (src/state.py)
        point.field("state", int(state))
        return point

    def write(self, timestamp: datetime, reading: Reading | None, faults: list[Fault],
              state: State) -> list[Fault]:
        """Write one point. Returns [E05 fault] if the write failed, else []."""
        try:
            self._write_api.write(bucket=self._bucket, record=self.point(timestamp, reading, faults, state))
        except Exception as exc:
            status = getattr(exc, "status", None)
            if status:  # InfluxDB answered with an error, e.g. 401 bad token
                detail = f"HTTP {status} {getattr(exc, 'reason', '')}".strip()
            else:  # connection errors keep the readable message last
                detail = str(exc.args[-1]) if exc.args else str(exc)
            return [Fault(ErrorCode.STORAGE_WRITE, f"{type(exc).__name__}: {detail[:200]}")]
        return []

    def write_fields(self, measurement: str, timestamp: datetime, fields: dict[str, float]) -> None:
        """Write one point of another measurement (e.g. system health). Raises on failure."""
        point = Point(measurement).tag("host", self._host).time(timestamp, WritePrecision.S)
        for key, value in self._tags.items():
            point.tag(key, value)
        for name, value in fields.items():
            point.field(name, value)
        self._write_api.write(bucket=self._bucket, record=point)

    # Used by the offline buffer (src/buffer.py) to read window averages back

    @property
    def bucket(self) -> str:
        return self._bucket

    @property
    def measurement(self) -> str:
        return self._measurement

    @property
    def host(self) -> str:
        return self._host

    def query_api(self):
        return self._client.query_api()

    def rows(self, measurement: str, start: datetime, stop: datetime,
             fields: tuple[str, ...] | None = None) -> list[dict]:
        """Points of a measurement in [start, stop), oldest first, as {"time": ..., field: value}.

        Only this host; test-mode points (tag test=true) are left out. For the reports
        in scripts/ (long run, thermometer comparison)."""
        field_filter = ""
        if fields:
            names = " or ".join(f"r._field == {flux_string(name)}" for name in fields)
            field_filter = f"\n  |> filter(fn: (r) => {names})"
        query = f'''from(bucket: {flux_string(self._bucket)})
  |> range(start: {flux_time(start)}, stop: {flux_time(stop)})
  |> filter(fn: (r) => r._measurement == {flux_string(measurement)} and r.host == {flux_string(self._host)})
  |> filter(fn: (r) => not exists r.test){field_filter}
  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")
  |> group()
  |> sort(columns: ["_time"])'''
        skip = {"result", "table", "host", "test"}
        rows = []
        for record in self.query_api().query_stream(query):
            row = {"time": record.get_time()}
            for key, value in record.values.items():
                if not key.startswith("_") and key not in skip:
                    row[key] = value
            rows.append(row)
        return rows

    def close(self) -> None:
        self._client.close()
