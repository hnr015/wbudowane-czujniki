#!/usr/bin/env python3
"""Check that the app can reach InfluxDB with the settings from .env.

Run on the Pi after scripts/setup_influxdb.sh:
    .venv/bin/python scripts/check_influxdb.py

Exits with code 1 if any check fails. Writes nothing to the database.
"""

import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from influxdb_client import InfluxDBClient

REPO = Path(__file__).resolve().parent.parent
load_dotenv(REPO / ".env")

url = os.getenv("INFLUX_URL", "")
token = os.getenv("INFLUX_TOKEN", "")
org = os.getenv("INFLUX_ORG", "")
bucket_name = os.getenv("INFLUX_BUCKET", "")

missing = [k for k, v in {"INFLUX_URL": url, "INFLUX_TOKEN": token,
                          "INFLUX_ORG": org, "INFLUX_BUCKET": bucket_name}.items() if not v]
if missing:
    print(f"[FAIL] .env: missing {', '.join(missing)}, run scripts/setup_influxdb.sh")
    sys.exit(1)

with InfluxDBClient(url=url, token=token, org=org, timeout=5_000) as client:
    if not client.ping():
        print(f"[FAIL] InfluxDB not reachable at {url} (sudo systemctl status influxdb)")
        sys.exit(1)
    print(f"[ OK ] InfluxDB reachable at {url}, version {client.version()}")

    try:
        bucket = client.buckets_api().find_bucket_by_name(bucket_name)
    except Exception as exc:
        print(f"[FAIL] token cannot read bucket '{bucket_name}': {exc}")
        sys.exit(1)
    if bucket is None:
        print(f"[FAIL] bucket '{bucket_name}' not found or not visible to the token")
        sys.exit(1)

    rules = bucket.retention_rules or []
    seconds = rules[0].every_seconds if rules else 0
    retention = f"{seconds // 86400} d" if seconds else "infinite"
    print(f"[ OK ] token sees bucket '{bucket_name}' in org '{org}', retention {retention}")

print("\nAll checks passed.")
