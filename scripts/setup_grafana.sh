#!/usr/bin/env bash
# Install Grafana OSS on the Pi and provision the InfluxDB data source and the
# climate dashboard from this repo, plus the email alerts if you want them (optional,
# off by default). Safe to run again (re-provisions everything, offers the email
# alerts only while they are not set up).
# Needs InfluxDB set up first: ./scripts/setup_influxdb.sh
# Run on the Pi from the repo root, as your normal user:
#   ./scripts/setup_grafana.sh           # install / update
#   ./scripts/setup_grafana.sh --email   # set up or change the optional email alerts
set -euo pipefail

cd "$(dirname "$0")/.."

# Grafana apt repository, see
# https://grafana.com/docs/grafana/latest/setup-grafana/installation/debian/
KEY_URL=https://apt.grafana.com/gpg-full.key
KEYRING=/etc/apt/keyrings/grafana.asc
PROVISIONING=/etc/grafana/provisioning
DASHBOARDS=/var/lib/grafana/dashboards/klimat
GRAFANA_URL=http://localhost:3000
# SMTP settings and the alert recipient: secrets, kept out of the repo, root only.
# systemd reads it (as root) and passes the values to Grafana as environment
# variables (GF_SMTP_* = the [smtp] section of grafana.ini).
ALERTS_ENV=/etc/grafana/klimat-alerts.env
DROPIN=/etc/systemd/system/grafana-server.service.d/klimat-alerts.conf

EMAIL_SETUP=0
case "${1:-}" in
  "") ;;
  --email) EMAIL_SETUP=1 ;;
  *) echo "Usage: $0 [--email]" >&2; exit 1 ;;
esac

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
ask() {  # ask "question" [default]: prints the answer (prompt goes to stderr)
  local reply
  read -r -p "    $1${2:+ [$2]}: " reply
  echo "${reply:-${2:-}}"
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
tmp_env=$(mktemp)
trap 'rm -f "$tmp" "$tmp_env"' EXIT
chmod 600 "$tmp_env"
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

echo "==> Email alerts (optional)"
configure_email() {
  cat <<'TXT'
    Grafana sends the alert emails through an SMTP server. For Gmail:
      server smtp.gmail.com:587, user = your Gmail address,
      password = an app password (Google account > Security > 2-Step Verification
      > App passwords), not your normal password.
TXT
  local host user pass from to
  host=$(ask "SMTP server host:port" "smtp.gmail.com:587")
  user=$(ask "SMTP user (login)")
  read -r -s -p "    SMTP password (hidden): " pass
  echo >&2
  if [[ $host == *gmail* ]]; then pass=${pass// /}; fi  # Google shows it in groups of 4
  from=$(ask "Send from address" "$user")
  to=$(ask "Send alerts to (several: separate with ;)" "$user")
  for value in "$host" "$user" "$pass" "$from" "$to"; do
    if [[ -z $value || $value == *"'"* ]]; then
      echo "Empty value or a ' character: not supported, run again with --email." >&2
      exit 1
    fi
  done
  cat > "$tmp_env" <<ENV
# Written by scripts/setup_grafana.sh, change with: ./scripts/setup_grafana.sh --email
GF_SMTP_ENABLED=true
GF_SMTP_HOST='$host'
GF_SMTP_USER='$user'
GF_SMTP_PASSWORD='$pass'
GF_SMTP_FROM_ADDRESS='$from'
GF_SMTP_FROM_NAME='Indoor climate'
# Links in the emails point here
GF_SERVER_ROOT_URL='http://$(hostname).local:3000/'
# Recipient(s), used by grafana/provisioning/alerting/klimat-contact.yaml
KLIMAT_ALERT_EMAIL='$to'
ENV
  sudo install -m 600 -o root -g root "$tmp_env" "$ALERTS_ENV"
}

if [[ $EMAIL_SETUP -eq 1 ]]; then
  configure_email
elif ! sudo test -f "$ALERTS_ENV"; then
  reply=n
  if [[ -t 0 ]]; then read -r -p "    Set up the optional email alerts now? [y/N] " reply; reply=${reply:-n}; fi
  if [[ $reply =~ ^[Yy] ]]; then configure_email; fi
fi

if sudo test -f "$ALERTS_ENV"; then
  sudo install -d -m 755 "$(dirname "$DROPIN")" "$PROVISIONING/alerting"
  printf '[Service]\nEnvironmentFile=%s\n' "$ALERTS_ENV" | sudo tee "$DROPIN" > /dev/null
  sudo install -m 644 grafana/provisioning/alerting/*.yaml "$PROVISIONING/alerting/"
  echo "    alerts installed, recipient: $(sudo sed -n "s/^KLIMAT_ALERT_EMAIL='\(.*\)'$/\1/p" "$ALERTS_ENV")"
else
  # Without the settings the contact point has no address and Grafana would not start
  sudo rm -f "$DROPIN" "$PROVISIONING"/alerting/klimat-*.yaml
  echo "    not set up (optional), add later with: ./scripts/setup_grafana.sh --email"
fi

echo "==> Service (restart loads the provisioning)"
sudo systemctl daemon-reload
sudo systemctl enable grafana-server
sudo systemctl restart grafana-server
for _ in $(seq 60); do
  curl -fs "$GRAFANA_URL/api/health" > /dev/null && break
  sleep 1
done
if ! curl -fs "$GRAFANA_URL/api/health" > /dev/null; then
  echo "Grafana is not responding on $GRAFANA_URL. Log: journalctl -u grafana-server -e" >&2
  exit 1
fi

cat <<EOF

Done. Grafana: http://$(hostname).local:3000
First login: admin / admin, then set a new password.
Dashboard: Dashboards > Klimat > Indoor climate
Alert rules: Alerting > Alert rules > Klimat (only with email alerts set up)
EOF
