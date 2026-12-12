#!/usr/bin/env python3
"""Long-run test report from InfluxDB (docs/testing.md > 3).

Run on the Pi from the repo root:
    .venv/bin/python scripts/long_run_report.py                      # last 3 days
    .venv/bin/python scripts/long_run_report.py --days 7
    .venv/bin/python scripts/long_run_report.py --start "2026-12-12 10:00" [--stop "2026-12-15 10:00"]   # UTC

Readings: how many of the expected arrived (from the first reading on), gaps, min /
mean / max of each quantity, time in each state, error codes, a table per day.
System health (src/health.py): Pi CPU temperature, memory of the app (a leak shows as
steady growth), load, free disk, throttling (under-voltage), app restarts, reboots.
Test-mode points (tag test=true) are left out.
"""

import argparse
import math
import statistics
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from src.config import load_config  # noqa: E402
from src.health import throttled_text  # noqa: E402
from src.storage import Storage  # noqa: E402
from src.validation import ErrorCode  # noqa: E402

QUANTITIES = (  # field, label, unit
    ("temperature", "Temperature (HTS221)", "°C"),
    ("temperature_pressure", "Temperature (LPS25HB)", "°C"),
    ("humidity", "Humidity", "% RH"),
    ("pressure", "Pressure", "hPa"),
)
STATES = ("normal", "warning", "error")
GAP_FACTOR = 3  # more than 3 intervals without a reading is a gap
MAX_GAPS_LISTED = 20


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--days", type=float, default=3, help="how far back (default 3)")
    parser.add_argument("--start", help='start in UTC, e.g. "2026-12-12 10:00" (instead of --days)')
    parser.add_argument("--stop", help="end in UTC (default now)")
    return parser.parse_args()


def utc(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)


def duration(seconds: float) -> str:
    minutes = int(round(seconds)) // 60
    hours, minutes = divmod(minutes, 60)
    days, hours = divmod(hours, 24)
    if days:
        return f"{days} d {hours} h"
    if hours:
        return f"{hours} h {minutes} min"
    return f"{minutes} min" if minutes else f"{int(round(seconds))} s"


def plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def stats_line(label: str, unit: str, rows: list[dict], field: str) -> str:
    values = [(row[field], row["time"]) for row in rows if isinstance(row.get(field), (int, float))]
    if not values:
        return f"  {label:<22} no data"
    low = min(values, key=lambda v: v[0])
    high = max(values, key=lambda v: v[0])
    mean = statistics.fmean(v for v, _ in values)
    return (f"  {label:<22} min {low[0]:8.2f} ({low[1]:%m-%d %H:%M})  mean {mean:8.2f}  "
            f"max {high[0]:8.2f} ({high[1]:%m-%d %H:%M})  {unit}")


def codes_of(row: dict) -> list[str]:
    return [code for code in (row.get("error_code") or "").split(",") if code]


def readings_report(rows: list[dict], stop: datetime, interval_s: float) -> list[str]:
    if not rows:
        return ["No readings in this period (is the app running, is the period right?)."]
    first, last = rows[0]["time"], rows[-1]["time"]
    span = (stop - first).total_seconds()
    expected = max(1, int(span // interval_s))
    lines = [
        f"First reading {first:%Y-%m-%d %H:%M:%S}, last {last:%Y-%m-%d %H:%M:%S} UTC",
        f"Readings      {len(rows)} of {expected} expected every {interval_s:g} s "
        f"({100 * min(len(rows), expected) / expected:.2f} %)",
    ]

    gaps = []
    times = [row["time"] for row in rows] + [stop]
    for before, after in zip(times, times[1:]):
        seconds = (after - before).total_seconds()
        if seconds > GAP_FACTOR * interval_s:
            gaps.append((before, after, seconds))
    if gaps:
        total = sum(g[2] for g in gaps)
        lines.append(f"Gaps          {len(gaps)} longer than {GAP_FACTOR * interval_s:g} s, "
                     f"{duration(total)} in total:")
        for before, after, seconds in gaps[:MAX_GAPS_LISTED]:
            end = "now (no readings since)" if after == stop else f"{after:%m-%d %H:%M:%S}"
            lines.append(f"                {before:%m-%d %H:%M:%S} -> {end}  ({duration(seconds)})")
        if len(gaps) > MAX_GAPS_LISTED:
            lines.append(f"                ... and {len(gaps) - MAX_GAPS_LISTED} more")
    else:
        lines.append(f"Gaps          none longer than {GAP_FACTOR * interval_s:g} s")

    lines.append("Measurements")
    lines += [stats_line(label, unit, rows, field) for field, label, unit in QUANTITIES]

    states = Counter(row.get("state") for row in rows if row.get("state") is not None)
    changes = sum(1 for a, b in zip(rows, rows[1:])
                  if a.get("state") is not None and b.get("state") is not None and a["state"] != b["state"])
    total = sum(states.values()) or 1
    lines.append("States        " + ", ".join(
        f"{name} {100 * states[i] / total:.1f} % ({duration(states[i] * interval_s)})"
        for i, name in enumerate(STATES)) + f"; {changes} changes")

    descriptions = {code.code: code.description for code in ErrorCode}
    counts: Counter[str] = Counter()
    episodes: Counter[str] = Counter()
    previous: set[str] = set()
    for row in rows:
        current = set(codes_of(row))
        counts.update(current)
        episodes.update(current - previous)
        previous = current
    if counts:
        lines.append("Error codes")
        for code in sorted(counts):
            lines.append(f"  {code} {descriptions.get(code, ''):<32} {plural(counts[code], 'reading'):>14} "
                         f"({duration(counts[code] * interval_s)}), {plural(episodes[code], 'time')}")
    else:
        lines.append("Error codes   none")
    return lines


def daily_report(rows: list[dict], interval_s: float) -> list[str]:
    days: dict[str, list[dict]] = {}
    for row in rows:
        days.setdefault(f"{row['time']:%Y-%m-%d}", []).append(row)
    if not days:
        return []
    lines = ["Per day (UTC)  readings  T min / mean / max °C   RH mean %  warning   error     codes"]
    for day, day_rows in days.items():
        temps = [r["temperature"] for r in day_rows if isinstance(r.get("temperature"), (int, float))]
        hums = [r["humidity"] for r in day_rows if isinstance(r.get("humidity"), (int, float))]
        states = Counter(r.get("state") for r in day_rows)
        codes = Counter(code for r in day_rows for code in codes_of(r))
        t = (f"{min(temps):5.1f} / {statistics.fmean(temps):5.1f} / {max(temps):5.1f}"
             if temps else "        -          ")
        rh = f"{statistics.fmean(hums):5.1f}" if hums else "    -"
        lines.append(f"  {day}  {len(day_rows):8d}  {t}   {rh:>9}  {duration(states[1] * interval_s):>8}  "
                     f"{duration(states[2] * interval_s):>8}  "
                     + (", ".join(f"{c} x{n}" for c, n in sorted(codes.items())) or "-"))
    return lines


def slope_per_day(points: list[tuple[datetime, float]]) -> float | None:
    """Least squares slope in units per day."""
    if len(points) < 2:
        return None
    t0 = points[0][0]
    xs = [(t - t0).total_seconds() / 86400 for t, _ in points]
    ys = [v for _, v in points]
    mx, my = statistics.fmean(xs), statistics.fmean(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx == 0:
        return None
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx


def health_report(rows: list[dict]) -> list[str]:
    if not rows:
        return ["System health: no data (measurement `system`, written by src/health.py while the app runs)."]
    lines = [f"System health ({len(rows)} samples)"]

    def values(field):
        return [(r["time"], r[field]) for r in rows if isinstance(r.get(field), (int, float))]

    cpu = [v for _, v in values("cpu_temp")]
    if cpu:
        lines.append(f"  CPU temperature  min {min(cpu):.1f}  mean {statistics.fmean(cpu):.1f}  "
                     f"max {max(cpu):.1f} °C")
    rss = values("rss_mb")
    if rss:
        hour = timedelta(hours=1)
        first = [v for t, v in rss if t < rss[0][0] + hour]
        last = [v for t, v in rss if t > rss[-1][0] - hour]
        slope = slope_per_day(rss)
        lines.append(f"  App memory       first hour {statistics.fmean(first):.1f} MB, last hour "
                     f"{statistics.fmean(last):.1f} MB, max {max(v for _, v in rss):.1f} MB"
                     + (f", trend {slope:+.2f} MB/day" if slope is not None else ""))
    load = [v for _, v in values("load1")]
    if load:
        lines.append(f"  Load (1 min)     mean {statistics.fmean(load):.2f}  max {max(load):.2f}")
    disk = values("disk_free_pct")
    if disk:
        lines.append(f"  Disk free        {disk[0][1]:.1f} % -> {disk[-1][1]:.1f} %")
    throttled = [int(v) for _, v in values("throttled")]
    if throttled:
        seen = 0
        for value in throttled:
            seen |= value
        lines.append(f"  Throttling       {throttled_text(seen)}"
                     + ("" if seen == 0 else f" (get_throttled bits seen: {seen:#x})"))

    def drops(field):
        series = [v for _, v in values(field)]
        return sum(1 for a, b in zip(series, series[1:]) if b < a)

    lines.append(f"  App restarts     {drops('app_uptime_h')}, Pi reboots {drops('pi_uptime_h')}")
    return lines


def main():
    args = parse_args()
    cfg = load_config()
    interval_s = float(cfg["sampling"]["interval_s"])
    stop = utc(args.stop) if args.stop else datetime.now(timezone.utc).replace(microsecond=0)
    start = utc(args.start) if args.start else stop - timedelta(days=args.days)
    if start >= stop:
        sys.exit("The start must be before the stop.")

    storage = Storage.from_env(cfg["storage"])
    try:
        readings = storage.rows(storage.measurement, start, stop)
        health = storage.rows((cfg.get("health") or {}).get("measurement", "system"), start, stop)
    finally:
        storage.close()

    print(f"Long-run report, host {storage.host}")
    print(f"Period {start:%Y-%m-%d %H:%M} - {stop:%Y-%m-%d %H:%M} UTC ({duration((stop - start).total_seconds())})")
    print()
    for line in readings_report(readings, stop, interval_s):
        print(line)
    print()
    for line in daily_report(readings, interval_s):
        print(line)
    print()
    for line in health_report(health):
        print(line)
    if readings:
        first = readings[0]["time"]
        hours = (stop - first).total_seconds() / 3600
        print()
        print("ThingSpeak: compare in parts of at most 120 h (the API returns up to 8000 entries):")
        part = 0.0
        while part < hours:
            length = min(120.0, hours - part)
            begin = first + timedelta(hours=part)
            print(f'  .venv/bin/python scripts/compare_thingspeak.py --start "{begin:%Y-%m-%d %H:%M}" '
                  f"--hours {math.ceil(length)}")
            part += 120


if __name__ == "__main__":
    main()
