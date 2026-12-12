#!/usr/bin/env python3
"""Compare the 1-minute windows in InfluxDB with the entries in the ThingSpeak channel.

Run on the Pi from the repo root, e.g. after the network outage test (docs/testing.md):
    .venv/bin/python scripts/compare_thingspeak.py             # last 3 hours
    .venv/bin/python scripts/compare_thingspeak.py --hours 1
    .venv/bin/python scripts/compare_thingspeak.py --start "2026-12-12 10:00"   # UTC, until now
    .venv/bin/python scripts/compare_thingspeak.py --start "2026-12-12 10:00" --hours 72

For every window it prints the mean temperature in InfluxDB and in ThingSpeak and how
the entry arrived: live (MQTT, a few seconds after the window end) or backlog (REST
bulk_update, exactly at the window end; a live entry that happens to arrive at :00 is
shown as backlog too). At the end: missing windows, duplicates and values that differ.
Exits with code 1 if a window is missing or duplicated.

A private channel needs TS_READ_API_KEY in .env (channel > API Keys > Read API Keys).
"""

import argparse
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

import requests  # noqa: E402
from dotenv import load_dotenv  # noqa: E402

from src.buffer import Backlog  # noqa: E402
from src.config import load_config  # noqa: E402
from src.storage import Storage  # noqa: E402

TOLERANCE = 0.01  # ThingSpeak gets 2 decimals
MAX_RESULTS = 8000  # the most entries one feeds.json request returns


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--hours", type=float,
                        help="how far back (default 3), or with --start: how long from the start")
    parser.add_argument("--start", help='start time in UTC, e.g. "2026-12-12 10:00"')
    parser.add_argument("--all", action="store_true", help="list every window, not only the problems")
    return parser.parse_args()


def thingspeak_entries(cfg, channel_id, read_key, start, stop):
    """Channel entries in [start, stop), with at least one field value."""
    params = {
        "start": start.strftime("%Y-%m-%d %H:%M:%S"),
        "end": stop.strftime("%Y-%m-%d %H:%M:%S"),
        "timezone": "Etc/UTC",
        "results": MAX_RESULTS,
    }
    if read_key:
        params["api_key"] = read_key
    url = f"{cfg['api_url'].rstrip('/')}/channels/{channel_id}/feeds.json"
    resp = requests.get(url, params=params, timeout=float(cfg["timeout_s"]))
    if resp.status_code in (400, 401) or resp.text.strip() == "-1":
        sys.exit(f"ThingSpeak refused the read (HTTP {resp.status_code}): private channel? "
                 "Set TS_READ_API_KEY in .env.")
    resp.raise_for_status()
    feeds = resp.json().get("feeds", [])
    if len(feeds) >= MAX_RESULTS:
        print(f"Warning: ThingSpeak returned its maximum of {MAX_RESULTS} entries, older ones are cut "
              "off and look missing. Compare a shorter period (--start ... --hours 120).", file=sys.stderr)
    entries = []
    for feed in feeds:
        if all(feed.get(f"field{i}") in (None, "") for i in range(1, 5)):
            continue  # e.g. the status-only test entries of check_thingspeak.py
        created = datetime.fromisoformat(feed["created_at"].replace("Z", "+00:00")).astimezone(timezone.utc)
        entries.append((created, feed))
    return entries


def window_of(created: datetime, interval_s: int) -> datetime:
    """An entry is sent at (live) or stamped with (backlog) the end of its window."""
    ts = int(created.timestamp())
    return datetime.fromtimestamp((ts // interval_s - 1) * interval_s, timezone.utc)


def number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def fmt(value):
    return "-" if value is None else f"{value:.2f}"


def main():
    args = parse_args()
    cfg = load_config()
    ts_cfg = cfg["thingspeak"]
    interval = int(ts_cfg.get("interval_s", 60))
    load_dotenv(REPO / ".env")
    channel_id = os.getenv("TS_CHANNEL_ID", "").strip()
    if not channel_id:
        sys.exit("TS_CHANNEL_ID missing in .env")

    now = datetime.now(timezone.utc)
    stop = datetime.fromtimestamp(int(now.timestamp()) // interval * interval, timezone.utc)  # complete windows only
    if args.start:
        start = datetime.strptime(args.start, "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
        if args.hours:
            stop = min(stop, start + timedelta(hours=args.hours))
    else:
        start = stop - timedelta(hours=args.hours or 3)

    storage = Storage.from_env(cfg["storage"])
    try:
        influx = {w.start: w for w in Backlog(storage, channel_id, "", ts_cfg, interval).windows(start, stop, limit=10**6)}
    finally:
        storage.close()
    entries = thingspeak_entries(ts_cfg, channel_id, os.getenv("TS_READ_API_KEY", "").strip(),
                                 start + timedelta(seconds=interval), stop + timedelta(seconds=interval))

    cloud: dict[datetime, list] = {}
    for created, feed in entries:
        cloud.setdefault(window_of(created, interval), []).append((created, feed))

    missing, duplicates, differ = [], [], []
    print(f"Windows {start:%Y-%m-%d %H:%M} - {stop:%H:%M} UTC, {interval} s")
    print(f"{'window (UTC)':<17} {'InfluxDB T':>10} {'ThingSpeak T':>12} {'state':>5}  arrived")
    for window in sorted(set(influx) | set(cloud)):
        mine, theirs = influx.get(window), cloud.get(window, [])
        temp = mine.values.get("temperature") if mine else None
        problem = ""
        if mine and not theirs:
            missing.append(window)
            problem = "MISSING in ThingSpeak"
        elif len(theirs) > 1:
            duplicates.append(window)
            problem = f"DUPLICATE x{len(theirs)}"
        elif theirs and mine:
            cloud_temp = number(theirs[0][1].get("field1"))
            if temp is not None and (cloud_temp is None or abs(cloud_temp - temp) > TOLERANCE):
                differ.append(window)
                problem = "VALUE DIFFERS"
        if not (args.all or problem):
            continue
        created, feed = theirs[0] if theirs else (None, {})
        arrived = "" if created is None else ("backlog (REST)" if created.second == 0 else f"live (MQTT, +{created.second} s)")
        cloud_temp = number(feed.get("field1"))
        print(f"{window:%Y-%m-%d %H:%M} {fmt(temp):>10} {fmt(cloud_temp):>12} {feed.get('field4') or '-':>5}  "
              f"{arrived} {problem}")

    live = sum(1 for e in entries if e[0].second != 0)
    print()
    print(f"InfluxDB: {len(influx)} windows with data. ThingSpeak: {len(entries)} entries "
          f"({live} live over MQTT, {len(entries) - live} from the backlog over REST).")
    print(f"Missing: {len(missing)}, duplicates: {len(duplicates)}, values differ: {len(differ)}")
    if missing:
        print("Missing windows:", ", ".join(f"{w:%H:%M}" for w in missing))
    sys.exit(1 if missing or duplicates else 0)


if __name__ == "__main__":
    main()
