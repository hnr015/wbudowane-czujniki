#!/usr/bin/env bash
# Install Grafana OSS on the Pi and provision the InfluxDB data source and the
# climate dashboard from this repo. Safe to run again (re-provisions everything).
# Needs InfluxDB set up first: ./scripts/setup_influxdb.sh
# Run on the Pi from the repo root, as your normal user:
#   ./scripts/setup_grafana.sh
set -euo pipefail

cd "$(dirname "$0")/.."

# Grafana apt repository, see
# https://grafana.com/docs/grafana/latest/setup-grafana/installation/debian/
KEY_URL=https://apt.grafana.com/gpg-full.key
KEYRING=/etc/apt/keyrings/grafana.asc
PROVISIONING=/etc/grafana/provisioning
DASHBOARDS=/var/lib/grafana/dashboards/klimat
GRAFANA_URL=http://localhost:3000

if [[ $EUID -eq 0 ]]; then
  echo "Run as your normal user, not root (the script calls sudo where needed)." >&2
  exit 1
fi

env_get() { grep -E "^$1=" .env | head -n1 | cut -d= -f2- || true; }
env_set() {
  if grep -qE "^$1=" .env; then
    sed -i "s|^$1=.*|$1=$2|" .env
  else
    echo "$1=$2" >> .env
  fi
}
json_field() { python3 -c "import json,sys; d=json.load(sys.stdin); d=d[0] if isinstance(d,list) else d; print(d['$1'])"; }

if [[ ! -f .env || -z "$(env_get INFLUX_TOKEN)" ]]; then
  echo "InfluxDB is not set up yet, run ./scripts/setup_influxdb.sh first." >&2
  exit 1
fi
URL=$(env_get INFLUX_URL)
ORG=$(env_get INFLUX_ORG)
BUCKET=$(env_get INFLUX_BUCKET)

echo "==> Grafana apt repository"
if [[ ! -f /etc/apt/sources.list.d/grafana.list ]]; then
  sudo install -d -m 0755 /etc/apt/keyrings
  sudo curl -fsSL -o "$KEYRING" "$KEY_URL"
  sudo chmod 644 "$KEYRING"
  echo "deb [signed-by=$KEYRING] https://apt.grafana.com stable main" \
    | sudo tee /etc/apt/sources.list.d/grafana.list > /dev/null
  sudo apt-get update
else
  echo "    already added"
fi

echo "==> Package: grafana (OSS)"
sudo apt-get install -y grafana

echo "==> Read-only InfluxDB token for Grafana"
if [[ -z "$(env_get INFLUX_GRAFANA_TOKEN)" ]]; then
  BUCKET_ID=$(influx bucket list --org "$ORG" --name "$BUCKET" --json | json_field id)
  TOKEN=$(influx auth create --org "$ORG" --read-bucket "$BUCKET_ID" \
    --description "grafana: read $BUCKET" --json | json_field token)
  env_set INFLUX_GRAFANA_TOKEN "$TOKEN"
  chmod 600 .env
else
  echo "    INFLUX_GRAFANA_TOKEN already set, keeping it"
fi
GRAFANA_TOKEN=$(env_get INFLUX_GRAFANA_TOKEN)

echo "==> Provisioning: data source, dashboard provider, dashboards"
tmp=$(mktemp)
trap 'rm -f "$tmp"' EXIT
chmod 600 "$tmp"
sed -e "s|__INFLUX_URL__|$URL|" \
    -e "s|__INFLUX_ORG__|$ORG|" \
    -e "s|__INFLUX_BUCKET__|$BUCKET|" \
    -e "s|__INFLUX_GRAFANA_TOKEN__|$GRAFANA_TOKEN|" \
    grafana/provisioning/datasources/influxdb.yaml > "$tmp"
# Contains the token: readable by root and the grafana group only
sudo install -m 640 -o root -g grafana "$tmp" "$PROVISIONING/datasources/klimat-influxdb.yaml"
sudo install -m 644 grafana/provisioning/dashboards/klimat.yaml "$PROVISIONING/dashboards/klimat.yaml"
sudo install -d -m 755 -o grafana -g grafana "$DASHBOARDS"
sudo install -m 644 -o grafana -g grafana grafana/dashboards/*.json "$DASHBOARDS/"

echo "==> Service (restart loads the provisioning)"
sudo systemctl daemon-reload
sudo systemctl enable grafana-server
sudo systemctl restart grafana-server
for _ in $(seq 60); do
  curl -fs "$GRAFANA_URL/api/health" > /dev/null && break
  sleep 1
done
curl -fs "$GRAFANA_URL/api/health" > /dev/null || { echo "Grafana is not responding on $GRAFANA_URL" >&2; exit 1; }

cat <<EOF

Done. Grafana: http://$(hostname).local:3000
First login: admin / admin, then set a new password.
Dashboard: Dashboards > Klimat > Indoor climate
EOF
