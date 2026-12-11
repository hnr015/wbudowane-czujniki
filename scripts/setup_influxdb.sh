#!/usr/bin/env bash
# Install InfluxDB 2.x on the Pi, create the org and the bucket (90 d retention)
# and an app token with read/write access to that bucket only, saved in .env.
# Safe to run again: finished steps are skipped.
# Run on the Pi from the repo root, as your normal user:
#   ./scripts/setup_influxdb.sh
set -euo pipefail

cd "$(dirname "$0")/.."

# InfluxData signing key, see https://docs.influxdata.com/influxdb/v2/install/
KEY_URL=https://repos.influxdata.com/influxdata-archive.key
KEY_FPR=24C975CBA61A024EE1B631787C3D57159FC2F927
KEYRING=/etc/apt/keyrings/influxdata-archive.gpg
RETENTION=90d

if [[ $EUID -eq 0 ]]; then
  echo "Run as your normal user, not root (the script calls sudo where needed)." >&2
  exit 1
fi

[[ -f .env ]] || cp .env.example .env
chmod 600 .env

env_get() { grep -E "^$1=" .env | head -n1 | cut -d= -f2- || true; }
env_set() {
  if grep -qE "^$1=" .env; then
    sed -i "s|^$1=.*|$1=$2|" .env
  else
    echo "$1=$2" >> .env
  fi
}
json_field() { python3 -c "import json,sys; d=json.load(sys.stdin); d=d[0] if isinstance(d,list) else d; print(d['$1'])"; }

URL=$(env_get INFLUX_URL);       URL=${URL:-http://localhost:8086}
ORG=$(env_get INFLUX_ORG);       ORG=${ORG:-wbudowane-czujniki}
BUCKET=$(env_get INFLUX_BUCKET); BUCKET=${BUCKET:-klimat}

echo "==> InfluxDB apt repository"
if [[ ! -f /etc/apt/sources.list.d/influxdata.list ]]; then
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' EXIT
  curl -fsSL -o "$tmp/influxdata-archive.key" "$KEY_URL"
  fingerprints=$(gpg --show-keys --with-fingerprint --with-colons "$tmp/influxdata-archive.key" 2>/dev/null || true)
  if ! grep -q "^fpr:*${KEY_FPR}:\$" <<< "$fingerprints"; then
    echo "InfluxData key fingerprint does not match ${KEY_FPR}, aborting." >&2
    echo "Check the current key at https://docs.influxdata.com/influxdb/v2/install/" >&2
    exit 1
  fi
  sudo install -d -m 0755 /etc/apt/keyrings
  gpg --dearmor < "$tmp/influxdata-archive.key" | sudo tee "$KEYRING" > /dev/null
  echo "deb [signed-by=$KEYRING] https://repos.influxdata.com/debian stable main" \
    | sudo tee /etc/apt/sources.list.d/influxdata.list > /dev/null
  sudo apt-get update
else
  echo "    already added"
fi

echo "==> Packages: influxdb2 (server), influxdb2-cli (influx command)"
sudo apt-get install -y influxdb2 influxdb2-cli

echo "==> Service"
sudo systemctl enable --now influxdb
for _ in $(seq 30); do
  curl -fs "$URL/health" > /dev/null && break
  sleep 1
done
curl -fs "$URL/health" > /dev/null || { echo "InfluxDB is not responding on $URL" >&2; exit 1; }

echo "==> Initial setup (admin user, org '$ORG', bucket '$BUCKET', retention $RETENTION)"
setup_state=$(curl -fs "$URL/api/v2/setup" || true)
if grep -q '"allowed": *true' <<< "$setup_state"; then
  read -rp "    Admin username [admin]: " ADMIN
  ADMIN=${ADMIN:-admin}
  read -rsp "    Admin password (min. 8 characters): " PASS
  echo
  # Also saves an admin CLI config (~/.influxdbv2/configs) used by the commands below.
  influx setup --host "$URL" --username "$ADMIN" --password "$PASS" \
    --org "$ORG" --bucket "$BUCKET" --retention "$RETENTION" --force
else
  echo "    already done"
  if ! influx bucket list --org "$ORG" > /dev/null 2>&1; then
    echo "The influx CLI has no working admin config for org '$ORG'. Create one with:" >&2
    echo "  influx config create --active -n default -u $URL -o $ORG -t <ADMIN_TOKEN>" >&2
    exit 1
  fi
fi

echo "==> Bucket '$BUCKET'"
if ! influx bucket list --org "$ORG" --name "$BUCKET" > /dev/null 2>&1; then
  influx bucket create --org "$ORG" --name "$BUCKET" --retention "$RETENTION"
else
  echo "    exists"
fi
BUCKET_ID=$(influx bucket list --org "$ORG" --name "$BUCKET" --json | json_field id)

echo "==> App token (read/write on '$BUCKET' only) in .env"
if [[ -z "$(env_get INFLUX_TOKEN)" ]]; then
  TOKEN=$(influx auth create --org "$ORG" \
    --read-bucket "$BUCKET_ID" --write-bucket "$BUCKET_ID" \
    --description "klimat app: read/write $BUCKET" --json | json_field token)
  env_set INFLUX_TOKEN "$TOKEN"
else
  echo "    INFLUX_TOKEN already set, keeping it"
fi
env_set INFLUX_URL "$URL"
env_set INFLUX_ORG "$ORG"
env_set INFLUX_BUCKET "$BUCKET"

cat <<EOF

Done. InfluxDB UI: http://$(hostname).local:8086 (log in with the admin user)
Check the app token:
  .venv/bin/python scripts/check_influxdb.py
EOF
