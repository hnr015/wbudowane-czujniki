#!/usr/bin/env bash
# One-time Raspberry Pi setup for this project (safe to run again).
# Run on the Pi from the repo root, as your normal user:
#   ./scripts/setup_pi.sh
set -euo pipefail

cd "$(dirname "$0")/.."

if [[ $EUID -eq 0 ]]; then
  echo "Run as your normal user, not root (the script calls sudo where needed)." >&2
  exit 1
fi

if [[ "$(uname -m)" != "aarch64" ]]; then
  echo "Warning: expected 64-bit Raspberry Pi OS (aarch64), got $(uname -m)." >&2
fi

echo "==> System packages"
sudo apt-get update
# python3-sense-hat and python3-lgpio come from apt, the venv sees them
# through --system-site-packages. python3-dev + build-essential let pip
# build spidev if no wheel matches.
sudo apt-get install -y \
  git python3-venv python3-dev build-essential \
  python3-sense-hat python3-lgpio python3-numpy fonts-dejavu-core \
  i2c-tools

echo "==> Interfaces: SSH, I2C, SPI"
# raspi-config nonint: 0 = enable
sudo raspi-config nonint do_ssh 0
sudo raspi-config nonint do_i2c 0
sudo raspi-config nonint do_spi 0

echo "==> Groups for GPIO, I2C and SPI access without sudo"
sudo usermod -aG gpio,i2c,spi "$USER"

echo "==> Python venv (.venv)"
if [[ ! -d .venv ]]; then
  python3 -m venv --system-site-packages .venv
fi
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt

if [[ ! -f .env ]]; then
  cp .env.example .env
  chmod 600 .env
  echo "==> Created .env from .env.example, fill in the secrets later"
fi

cat <<'EOF'

Done. Reboot so I2C, SPI and group changes take effect:
  sudo reboot
Then check the setup:
  .venv/bin/python scripts/check_pi.py
EOF
