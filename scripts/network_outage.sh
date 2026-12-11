#!/usr/bin/env bash
# Simulated network outage for the offline buffer test (docs/testing.md > 2).
# Turns the network off for MINUTES and back on by itself: it runs detached, so it
# comes back even though an SSH session over that network drops. The exact times go
# to logs/network_outage.log (UTC), for comparing with ThingSpeak later.
#
#   ./scripts/network_outage.sh [MINUTES] [--all]
#     MINUTES  outage length, default 5
#     --all    all networking (Wi-Fi and Ethernet) instead of Wi-Fi only
#
# Start the app first in a way that survives the SSH drop, e.g. in tmux, or with
# nohup (see docs/testing.md).
set -euo pipefail

cd "$(dirname "$0")/.."

minutes=5
scope=wifi
for arg in "$@"; do
  case $arg in
    --all) scope=all ;;
    ''|*[!0-9]*) echo "Usage: $0 [MINUTES] [--all]" >&2; exit 1 ;;
    *) minutes=$arg ;;
  esac
done
if (( minutes < 1 || minutes > 120 )); then
  echo "MINUTES must be 1-120." >&2
  exit 1
fi

if ! command -v nmcli > /dev/null; then
  echo "nmcli not found: this needs NetworkManager (Raspberry Pi OS Bookworm or newer)." >&2
  exit 1
fi
if ! pgrep -f "python.*-m src.main" > /dev/null; then
  echo "Warning: the app (python -m src.main) does not seem to be running." >&2
fi

if [[ $scope == all ]]; then
  off="nmcli networking off"; on="nmcli networking on"; what="all networking"
else
  off="nmcli radio wifi off"; on="nmcli radio wifi on"; what="Wi-Fi"
fi

mkdir -p logs
log="$PWD/logs/network_outage.log"
touch "$log"
sudo -v  # ask for the password now, not in the detached part

# Detached (new session, no terminal), so the SSH drop does not stop it.
sudo setsid nohup bash -c "
  echo \"\$(date -u '+%F %T') UTC  $what OFF for $minutes min\" >> '$log'
  $off
  sleep $((minutes * 60))
  $on
  echo \"\$(date -u '+%F %T') UTC  $what ON\" >> '$log'
" > /dev/null 2>&1 &

back=$(date -d "+$minutes min" '+%H:%M')
cat <<EOF
$what goes off now for $minutes min and comes back by itself at about $back.
An SSH session over $what will drop: reconnect after $back.
Times (UTC): $log
EOF
