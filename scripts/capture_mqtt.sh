#!/usr/bin/env bash
# Capture one MQTT test session with tcpdump, for Wireshark (docs/wireshark.md).
#
#   ./scripts/capture_mqtt.sh PORT [COUNT]
#     PORT   1883 (plain) or 8883 (TLS)
#     COUNT  messages to send, default 3
#
# Captures the MQTT port and DNS on the interface of the default route while
# scripts/mqtt_capture_demo.py connects, sends COUNT messages and disconnects, then
# runs scripts/analyze_capture.py on the file. The file goes to captures/ (not in git:
# a 1883 capture contains the MQTT password). Extra arguments after COUNT go to the
# demo script, e.g. --use-app-device.
set -euo pipefail

cd "$(dirname "$0")/.."

port=${1:-}
count=${2:-3}
if [[ $port != 1883 && $port != 8883 ]] || [[ ! $count =~ ^[0-9]+$ ]]; then
  echo "Usage: $0 1883|8883 [COUNT] [demo options]" >&2
  exit 1
fi
shift $(( $# >= 2 ? 2 : 1 ))

if ! command -v tcpdump > /dev/null; then
  echo "tcpdump not found: sudo apt install tcpdump" >&2
  exit 1
fi
iface=$(ip route get 1.1.1.1 2> /dev/null | awk '{for (i = 1; i < NF; i++) if ($i == "dev") print $(i + 1); exit}')
if [[ -z $iface ]]; then
  echo "No default route: is the network up?" >&2
  exit 1
fi

mkdir -p captures
file="captures/mqtt-$port-$(date -u +%Y%m%d-%H%M%S).pcap"
sudo -v  # ask for the password now, not while tcpdump starts in the background

# -Z: write the file as this user; -U: flush every packet, so nothing is lost on stop
sudo tcpdump -i "$iface" -Z "$(id -un)" -U -w "$file" "tcp port $port or port 53" 2> captures/tcpdump.err &
tcpdump_pid=$!
trap 'sudo kill -TERM "$tcpdump_pid" 2> /dev/null || true' EXIT  # also on Ctrl+C / errors
sleep 2  # let tcpdump start
echo "Capturing on $iface to $file"

status=0
.venv/bin/python scripts/mqtt_capture_demo.py --port "$port" --count "$count" "$@" || status=$?
sleep 2  # the last FIN / ACK
# TERM, not INT: a background job of a script ignores INT. sudo passes TERM on to
# tcpdump, which then finishes the file and prints how many packets it captured.
sudo kill -TERM "$tcpdump_pid" 2> /dev/null || true
wait "$tcpdump_pid" 2> /dev/null || true
grep -E "captured|dropped" captures/tcpdump.err || true

if [[ $status -ne 0 ]]; then
  echo "The demo failed (exit $status), the capture may be incomplete: $file" >&2
  exit "$status"
fi
echo
.venv/bin/python scripts/analyze_capture.py "$file"
echo "Open in Wireshark: $file (copy it to the PC: scp <user>@<pi>:$PWD/$file .)"
