#!/usr/bin/env python3
"""Check the ThingSpeak settings from .env (see docs/thingspeak.md).

Run on the Pi from the repo root, after creating the channel and the MQTT device:
    .venv/bin/python scripts/check_thingspeak.py              # login only, sends nothing
    .venv/bin/python scripts/check_thingspeak.py --send-test  # also sends 2 test entries

Without --send-test it checks the .env values and logs in to the MQTT broker over
TLS with the device credentials. With --send-test it also writes one entry via REST
(write API key) and, 16 s later (ThingSpeak accepts one update per 15 s), one via
MQTT. The test entries only have a status text, no field values, so the charts stay
clean. Exits with code 1 if any check fails.
"""

import argparse
import os
import ssl
import sys
import threading
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

import paho.mqtt.client as mqtt  # noqa: E402
import requests  # noqa: E402
from dotenv import load_dotenv  # noqa: E402

from src.config import load_config  # noqa: E402

KEYS = ("TS_CHANNEL_ID", "TS_WRITE_API_KEY", "TS_MQTT_CLIENT_ID", "TS_MQTT_USERNAME", "TS_MQTT_PASSWORD")
RATE_LIMIT_S = 16  # free account: one channel update per 15 s

failed = 0


def ok(msg):
    print(f"[ OK ] {msg}")


def fail(msg):
    global failed
    failed += 1
    print(f"[FAIL] {msg}")


def check_env():
    load_dotenv(REPO / ".env")
    env = {key: os.getenv(key, "").strip() for key in KEYS}
    missing = [key for key, value in env.items() if not value]
    if missing:
        fail(f".env: missing {', '.join(missing)} (docs/thingspeak.md)")
        return None
    if not env["TS_CHANNEL_ID"].isdigit():
        fail(f".env: TS_CHANNEL_ID must be the numeric channel ID, got '{env['TS_CHANNEL_ID']}'")
        return None
    ok(f".env: channel {env['TS_CHANNEL_ID']}, MQTT client ID {env['TS_MQTT_CLIENT_ID']}")
    return env


class MqttCheck:
    """Connects with the device credentials and reports the result of the login."""

    def __init__(self, env, host, port, timeout):
        self.connected = threading.Event()
        self.done = threading.Event()
        self.reason = None
        self.disconnect_reason = None
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=env["TS_MQTT_CLIENT_ID"],
                                  protocol=mqtt.MQTTv311)
        self.client.username_pw_set(env["TS_MQTT_USERNAME"], env["TS_MQTT_PASSWORD"])
        if port == 8883:
            self.client.tls_set(cert_reqs=ssl.CERT_REQUIRED)  # verify the broker's certificate
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.host, self.port, self.timeout = host, port, timeout

    def _on_connect(self, client, userdata, flags, reason_code, properties):
        self.reason = reason_code
        if not reason_code.is_failure:
            self.connected.set()
        self.done.set()

    def _on_disconnect(self, client, userdata, flags, reason_code, properties):
        self.disconnect_reason = reason_code
        self.connected.clear()
        self.done.set()

    def connect(self):
        self.client.connect(self.host, self.port, keepalive=60)
        self.client.loop_start()
        self.done.wait(self.timeout)
        return self.connected.is_set()

    def tls_info(self):
        sock = self.client.socket()
        if isinstance(sock, ssl.SSLSocket):
            return f"{sock.version()}, {sock.cipher()[0]}"
        return "no TLS (plain text)"

    def close(self):
        self.client.disconnect()
        self.client.loop_stop()


def check_mqtt(env, cfg):
    host, port, timeout = cfg["mqtt_host"], int(cfg["mqtt_port"]), float(cfg["timeout_s"])
    check = MqttCheck(env, host, port, timeout)
    try:
        if check.connect():
            ok(f"MQTT login to {host}:{port}, {check.tls_info()}")
            return check
        if check.reason is None:
            fail(f"MQTT: no answer from {host}:{port} in {timeout:g} s (network / firewall?)")
        else:
            fail(f"MQTT login refused: {check.reason} (check TS_MQTT_* in .env, docs/thingspeak.md)")
    except (OSError, ssl.SSLError) as exc:
        fail(f"MQTT: cannot connect to {host}:{port}: {type(exc).__name__}: {exc}")
    check.close()
    return None


def send_rest(env, cfg):
    url = f"{cfg['api_url'].rstrip('/')}/update.json"
    try:
        resp = requests.post(url, data={"api_key": env["TS_WRITE_API_KEY"], "status": "check_thingspeak.py REST test"},
                             timeout=float(cfg["timeout_s"]))
    except requests.RequestException as exc:
        fail(f"REST: {type(exc).__name__}: {exc}")
        return
    # Success: JSON with the new entry_id. Failure: "0" (e.g. rate limit) or an error status.
    entry = None
    if resp.ok:
        try:
            entry = resp.json().get("entry_id")
        except (ValueError, AttributeError):
            entry = None
    if entry:
        ok(f"REST update with the write API key: entry {entry}")
    else:
        fail(f"REST update rejected: HTTP {resp.status_code} {resp.text[:100]!r} "
             "(wrong TS_WRITE_API_KEY, or another update in the last 15 s)")


def send_mqtt(env, check):
    topic = f"channels/{env['TS_CHANNEL_ID']}/publish"
    check.client.publish(topic, "status=check_thingspeak.py MQTT test", qos=0)
    # QoS 0: the broker does not confirm anything. If the device may not publish to
    # the channel, ThingSpeak closes the connection, so wait and see if it stays up.
    time.sleep(3)
    if check.connected.is_set():
        ok(f"MQTT publish to {topic}: connection kept (no confirmation with QoS 0, check the channel feed)")
    else:
        fail(f"MQTT publish to {topic}: broker closed the connection ({check.disconnect_reason}); "
             "is the channel authorized for this device with Publish allowed?")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--send-test", action="store_true", help="also send 2 test entries (REST + MQTT)")
    args = parser.parse_args()
    cfg = load_config()["thingspeak"]

    env = check_env()
    if env is None:
        sys.exit(1)
    check = check_mqtt(env, cfg)
    if args.send_test:
        send_rest(env, cfg)
        if check is not None:
            print(f"       waiting {RATE_LIMIT_S} s (one update per 15 s) ...")
            time.sleep(RATE_LIMIT_S)
            send_mqtt(env, check)
    if check is not None:
        check.close()

    print()
    if failed:
        print(f"{failed} check(s) failed, see docs/thingspeak.md")
        sys.exit(1)
    print("All checks passed." + ("" if args.send_test else " Run with --send-test to test sending too."))


if __name__ == "__main__":
    main()
