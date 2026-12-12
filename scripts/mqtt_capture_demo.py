#!/usr/bin/env python3
"""Send a few MQTT messages to ThingSpeak on port 1883 (plain) or 8883 (TLS), for Wireshark.

A fixed, repeatable session, so the two captures can be compared (docs/wireshark.md):

    connect, wait 5 s, COUNT publishes GAP s apart, wait 5 s, disconnect

The pauses split the capture into bursts: connection setup, one burst per message,
disconnect. The messages only set the channel status (no field values), so the
charts and the averages stay clean. Each step is printed with its UTC time, to
find it in Wireshark.

Credentials: TS_TEST_MQTT_CLIENT_ID / _USERNAME / _PASSWORD from .env, a separate
MQTT device just for this test (delete it afterwards). Then the app can keep running
and its own password never goes over the network in plain text. With the app's
device (TS_MQTT_*) instead, pass --use-app-device and stop the app first: two
clients with one client ID throw each other out.

Run from the repo root (on the Pi, or on a PC with Wireshark capturing):
    .venv/bin/python scripts/mqtt_capture_demo.py --port 1883
    .venv/bin/python scripts/mqtt_capture_demo.py --port 8883 --count 3
"""

import argparse
import os
import ssl
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

import paho.mqtt.client as mqtt  # noqa: E402
from dotenv import load_dotenv  # noqa: E402

from src.config import load_config  # noqa: E402

PORTS = {1883: "plain TCP, no encryption", 8883: "TLS"}
SETTLE_S = 5  # pause after connecting and before disconnecting
MIN_GAP_S = 16  # ThingSpeak accepts one channel update per 15 s


def stamp(text: str) -> None:
    print(f"{datetime.now(timezone.utc):%H:%M:%S.%f}"[:-3] + f" UTC  {text}", flush=True)


def credentials(use_app_device: bool) -> tuple[dict, str]:
    load_dotenv(REPO / ".env")
    channel = os.getenv("TS_CHANNEL_ID", "").strip()
    prefix = "TS_MQTT_" if use_app_device else "TS_TEST_MQTT_"
    env = {key: os.getenv(prefix + key, "").strip() for key in ("CLIENT_ID", "USERNAME", "PASSWORD")}
    missing = [prefix + key for key, value in env.items() if not value]
    if not channel.isdigit():
        missing.insert(0, "TS_CHANNEL_ID")
    if missing:
        hint = ("" if use_app_device else
                " (a separate MQTT device for this test, docs/wireshark.md; or --use-app-device)")
        sys.exit(f"Missing in .env: {', '.join(missing)}{hint}")
    return env, channel


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, choices=sorted(PORTS), required=True)
    parser.add_argument("--count", type=int, default=3, help="messages to send (1-10, default 3)")
    parser.add_argument("--gap", type=float, default=MIN_GAP_S,
                        help=f"seconds between messages (at least {MIN_GAP_S}, default {MIN_GAP_S})")
    parser.add_argument("--use-app-device", action="store_true",
                        help="use the app's TS_MQTT_* credentials (stop the app first)")
    args = parser.parse_args()
    if not 1 <= args.count <= 10:
        sys.exit("--count must be 1-10")
    if args.gap < MIN_GAP_S:
        sys.exit(f"--gap must be at least {MIN_GAP_S} s (ThingSpeak rate limit)")

    cfg = load_config()["thingspeak"]
    host, timeout = cfg["mqtt_host"], float(cfg["timeout_s"])
    env, channel = credentials(args.use_app_device)
    topic = f"channels/{channel}/publish"
    if args.port == 1883:
        print("Port 1883: the client ID, username, password and messages go in PLAIN TEXT.")
        if args.use_app_device:
            print("This is the app's own device: regenerate its password afterwards "
                  "(Devices > MQTT > the device), or use a test device.")

    connected = threading.Event()
    answered = threading.Event()
    result = {}

    def on_connect(client, userdata, flags, reason_code, properties):
        result["connect"] = reason_code
        if not reason_code.is_failure:
            connected.set()
        answered.set()

    def on_disconnect(client, userdata, flags, reason_code, properties):
        result["disconnect"] = reason_code
        connected.clear()
        answered.set()

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=env["CLIENT_ID"],
                         protocol=mqtt.MQTTv311)
    client.username_pw_set(env["USERNAME"], env["PASSWORD"])
    if args.port == 8883:
        client.tls_set(cert_reqs=ssl.CERT_REQUIRED)  # as the app: verify the broker's certificate
    client.on_connect, client.on_disconnect = on_connect, on_disconnect

    stamp(f"connecting to {host}:{args.port} ({PORTS[args.port]})")
    try:
        client.connect(host, args.port, keepalive=60)
    except (OSError, ssl.SSLError) as exc:
        sys.exit(f"Cannot connect: {type(exc).__name__}: {exc}")
    client.loop_start()
    try:
        if not answered.wait(timeout) or not connected.is_set():
            sys.exit(f"Login failed: {result.get('connect') or result.get('disconnect') or 'no answer'}")
        sock = client.socket()
        tls = f", {sock.version()}, {sock.cipher()[0]}" if isinstance(sock, ssl.SSLSocket) else ""
        stamp(f"connected{tls}")
        time.sleep(SETTLE_S)
        for n in range(1, args.count + 1):
            if n > 1:
                time.sleep(args.gap)
            payload = f"status=Wireshark test port {args.port} message {n}/{args.count}"
            info = client.publish(topic, payload, qos=0)
            stamp(f"publish {n}/{args.count} to {topic}: {payload!r}"
                  + ("" if info.rc == mqtt.MQTT_ERR_SUCCESS else f" FAILED ({mqtt.error_string(info.rc)})"))
        time.sleep(SETTLE_S)
        if not connected.is_set():
            sys.exit(f"The broker closed the connection ({result.get('disconnect')}): "
                     "is the channel authorized for this device with Publish allowed?")
        stamp("disconnecting")
        client.disconnect()
    finally:
        client.loop_stop()
    stamp("done")


if __name__ == "__main__":
    main()
