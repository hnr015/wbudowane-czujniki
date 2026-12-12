#!/usr/bin/env python3
"""Compare the Sense HAT with a reference thermometer / hygrometer (docs/testing.md > 4).

Write the readings of the reference down in a CSV file (default data/thermometer.csv):

    time,temperature,humidity,note
    2026-12-12 10:00,21.4,45,morning, window closed
    2026-12-12 18:30,22.1,,humidity not read

time is the local time of the Pi (--utc: UTC), humidity may be empty. For every row
the script takes the mean of the Sense HAT readings in InfluxDB around that time
(±--window minutes) and the Pi CPU temperature (src/health.py), and prints the
differences, their statistics and the calibration for config/config.yaml that
removes the mean difference (src/calibration.py), with the differences that would
be left.

Run on the Pi from the repo root:
    .venv/bin/python scripts/compare_thermometer.py [--file data/thermometer.csv] [--window 2] [--utc]
"""

import argparse
import csv
import math
import statistics
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from src.calibration import Calibration  # noqa: E402
from src.config import ConfigError, load_config  # noqa: E402
from src.storage import Storage  # noqa: E402

# HTS221 accuracy (datasheet): ±0.5 °C at 15-40 °C, ±3.5 % RH at 20-80 % RH
HTS221_TEMPERATURE = 0.5
HTS221_HUMIDITY = 3.5


@dataclass
class Row:
    time: datetime            # UTC
    label: str                # the time as written in the file
    ref_t: float
    ref_rh: float | None
    note: str
    t: float | None = None    # Sense HAT means around the time, as stored (calibrated)
    rh: float | None = None
    cpu: float | None = None


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--file", default="data/thermometer.csv", help="CSV with the reference readings")
    parser.add_argument("--window", type=float, default=2,
                        help="mean of the readings ± this many minutes around each time (default 2)")
    parser.add_argument("--utc", action="store_true", help="the times in the file are UTC, not local")
    return parser.parse_args()


def number(text: str | None) -> float | None:
    text = (text or "").strip().replace(",", ".")
    return float(text) if text else None


def read_csv(path: Path, utc: bool) -> list[Row]:
    rows = []
    # utf-8-sig: a file saved by Excel starts with a BOM; Excel with a Polish locale uses ";"
    with open(path, encoding="utf-8-sig", newline="") as f:
        lines = [line for line in f if line.strip() and not line.lstrip().startswith("#")]
    delimiter = ";" if lines and ";" in lines[0] else ","
    for n, record in enumerate(csv.DictReader(lines, delimiter=delimiter), start=2):
        try:
            local = datetime.strptime(record["time"].strip(), "%Y-%m-%d %H:%M")
            when = local.replace(tzinfo=timezone.utc) if utc else local.astimezone()
            ref_t = number(record.get("temperature"))
            if ref_t is None:
                raise ValueError("no temperature")
            note = delimiter.join([record.get("note") or ""] + list(record.get(None) or [])).strip()
            rows.append(Row(when.astimezone(timezone.utc), f"{local:%Y-%m-%d %H:%M}", ref_t,
                            number(record.get("humidity")), note))
        except (KeyError, TypeError, ValueError) as exc:
            sys.exit(f"{path} line {n}: {exc} (expected: time,temperature,humidity,note)")
    return sorted(rows, key=lambda r: r.time)


def mean_of(points: list[dict], field: str) -> float | None:
    values = [p[field] for p in points if isinstance(p.get(field), (int, float)) and math.isfinite(p[field])]
    return statistics.fmean(values) if values else None


def describe(diffs: list[float], unit: str) -> str:
    mean = statistics.fmean(diffs)
    mae = statistics.fmean(abs(d) for d in diffs)
    worst = max(diffs, key=abs)
    spread = f", std {statistics.stdev(diffs):.2f}" if len(diffs) > 1 else ""
    return f"mean {mean:+.2f} {unit}, mean |difference| {mae:.2f}, largest {worst:+.2f}{spread}"


def correlation(xs: list[float], ys: list[float]) -> float | None:
    if len(xs) < 3 or len(set(xs)) < 2 or len(set(ys)) < 2:
        return None
    return statistics.correlation(xs, ys)


def analyse(rows: list[Row], current: Calibration) -> list[str]:
    """Differences Sense HAT - reference, statistics and the suggested calibration."""
    lines = ["time              ref T  HAT T    diff | ref RH  HAT RH    diff | CPU °C  note"]
    for r in rows:
        if r.t is None:
            lines.append(f"{r.label}  {r.ref_t:5.1f}  no Sense HAT data at this time"
                         f"{'  ' + r.note if r.note else ''}")
            continue
        rh = (f"{r.ref_rh:6.1f}  {r.rh:6.1f}  {r.rh - r.ref_rh:+6.1f}"
              if r.ref_rh is not None and r.rh is not None else f"{'-':>6}  {'-':>6}  {'-':>6}")
        cpu = f"{r.cpu:6.1f}" if r.cpu is not None else f"{'-':>6}"
        lines.append(f"{r.label}  {r.ref_t:5.1f}  {r.t:5.2f}  {r.t - r.ref_t:+6.2f} | "
                     f"{rh} | {cpu}  {r.note}")

    with_t = [r for r in rows if r.t is not None]
    if not with_t:
        return lines + ["", "No row has Sense HAT data: was the app running at these times?"]
    with_rh = [r for r in with_t if r.ref_rh is not None and r.rh is not None]
    lines.append("")
    lines.append(f"Sense HAT - reference, temperature ({len(with_t)} rows): "
                 + describe([r.t - r.ref_t for r in with_t], "°C"))
    if with_rh:
        lines.append(f"Sense HAT - reference, humidity ({len(with_rh)} rows): "
                     + describe([r.rh - r.ref_rh for r in with_rh], "% RH"))

    with_cpu = [r for r in with_t if r.cpu is not None]
    r_cpu = correlation([r.cpu for r in with_cpu], [r.t - r.ref_t for r in with_cpu])
    if r_cpu is not None:
        lines.append(f"Temperature difference vs CPU temperature: r = {r_cpu:+.2f} "
                     "(near +1: the CPU heat explains the difference)")

    # Back to the raw sensor values, then the offsets that remove the mean difference
    # (rows without humidity: only the raw temperature is used, 50 % is a placeholder)
    raw = {id(r): current.raw(r.t, r.rh if r.rh is not None else 50.0) for r in with_t}
    t_offset = round(statistics.fmean(r.ref_t - raw[id(r)][0] for r in with_t), 1)
    h_offset = 0.0
    if with_rh:
        no_h = Calibration(t_offset, 0.0)
        h_offset = round(statistics.fmean(
            r.ref_rh - no_h.humidity(raw[id(r)][1], raw[id(r)][0]) for r in with_rh), 1)
    try:
        suggested = Calibration.from_config({"temperature_offset": t_offset, "humidity_offset": h_offset})
    except ConfigError as exc:
        return lines + ["", f"The difference is too large to calibrate ({exc}): check where the "
                            "thermometer and the Pi are."]

    lines += ["", f"Current calibration:   {current}", f"Suggested calibration: {suggested}",
              "  in config/config.yaml:", "    calibration:",
              f"      temperature_offset: {t_offset}", f"      humidity_offset: {h_offset}"]
    after_t = [suggested.temperature_offset + raw[id(r)][0] - r.ref_t for r in with_t]
    lines.append("With it, temperature: " + describe(after_t, "°C"))
    if with_rh:
        after_rh = [suggested.humidity(raw[id(r)][1], raw[id(r)][0]) - r.ref_rh for r in with_rh]
        lines.append("With it, humidity:    " + describe(after_rh, "% RH"))
    lines.append(f"HTS221 accuracy: ±{HTS221_TEMPERATURE} °C, ±{HTS221_HUMIDITY} % RH; add the "
                 "accuracy of the reference.")
    return lines


def main():
    args = parse_args()
    path = Path(args.file)
    if not path.is_absolute():
        path = REPO / path
    if not path.exists():
        sys.exit(f"{path} not found, see docs/testing.md > 4 for the format")
    rows = read_csv(path, args.utc)
    if not rows:
        sys.exit(f"{path} has no readings")

    cfg = load_config()
    current = Calibration.from_config(cfg.get("calibration"))
    health_measurement = (cfg.get("health") or {}).get("measurement", "system")
    window = timedelta(minutes=args.window)
    storage = Storage.from_env(cfg["storage"])
    try:
        for r in rows:
            points = storage.rows(storage.measurement, r.time - window, r.time + window,
                                  ("temperature", "humidity"))
            r.t, r.rh = mean_of(points, "temperature"), mean_of(points, "humidity")
            health = storage.rows(health_measurement, r.time - window, r.time + window, ("cpu_temp",))
            r.cpu = mean_of(health, "cpu_temp")
    finally:
        storage.close()

    print(f"{len(rows)} reference readings from {path.name}, Sense HAT mean of ±{args.window:g} min")
    print()
    for line in analyse(rows, current):
        print(line)


if __name__ == "__main__":
    main()
