# Embedded Indoor Climate Monitoring System

Project for the courses Embedded Systems 2 and Sensors in Sensor Networks at the Wrocław
University of Science and Technology.

Every 10 s the device measures temperature, humidity and pressure. Readings are stored
locally (InfluxDB + Grafana) and in the cloud (ThingSpeak) and shown on an LCD. When a
threshold is exceeded, or the device detects its own fault, it warns with the screen
color and a buzzer (email alerts from Grafana are optional).

## Hardware

| Part | Role | Notes |
|---|---|---|
| Raspberry Pi 5 | main unit | built-in Wi-Fi, 40-pin GPIO, USB-C 5 V / 5 A PSU |
| NVMe SSD on an M.2 adapter | system disk | connected to the Pi's PCIe port, the OS boots from it |
| Sense HAT | sensors | HTS221 (humidity + temp.), LPS25HB (pressure + temp.), I2C |
| Waveshare 2.4″ LCD | display | ILI9341, 240×320, SPI, 3.3 V |
| Cytron Maker HAT Base | base board | 40-pin ribbon to the Pi, HAT header for the Sense HAT, buzzer, buttons |

Assembly: **Pi → 40-pin ribbon → Maker HAT Base → Sense HAT on the HAT header**, LCD wired
to the board's breakout pins. Keep the Sense HAT away from the CPU, since its heat skews
the temperature reading (the calibration corrects what is left, see
[docs/testing.md](docs/testing.md#4-comparison-with-a-reference-thermometer)).

### Wiring

![Wiring of the Pi, Maker HAT Base, Sense HAT and LCD](docs/img/wiring.svg)

1. Connect the Pi and the Maker HAT Base with the 40-pin ribbon (pin 1 to pin 1).
2. Put the Sense HAT on the HAT header of the Maker HAT Base.
3. Wire the LCD to the breakout pins of the Maker HAT Base as in the table below (power
   off; VCC to 3.3 V, never 5 V).
4. The NVMe SSD goes on the M.2 adapter on the Pi's PCIe connector.

### Pinout

| LCD pin | GPIO (BCM) | Physical pin | Notes |
|---|---|---|---|
| VCC | 3.3 V | 1 or 17 | |
| GND | GND | 6 / 9 / … | |
| DIN (MOSI) | BCM10 | 19 | SPI0 MOSI |
| CLK (SCLK) | BCM11 | 23 | SPI0 SCLK |
| CS | BCM7 (CE1) | 26 | **CE1**, not CE0 (CE0 = BCM8 is used by the Sense HAT) |
| DC | BCM5 | 29 | |
| RST | BCM6 | 31 | |
| BL | BCM18 | 12 | hardware PWM (brightness) |

| What | GPIO | Notes |
|---|---|---|
| Sense HAT | BCM 2, 3 (I2C) + 8, 23, 24, 25 | do not use these pins for anything else |
| Buzzer (Maker HAT Base) | BCM26 | PWM via gpiozero |

> RPi.GPIO does not work on the Pi 5. The project uses **gpiozero** and **spidev**.

## Architecture

```
Sense HAT ──I2C──► Python app (Pi 5) ──SPI──► LCD
                    │  every 10 s: read → validate → state → (buzzer)
                    ├──► InfluxDB (every reading) ──► Grafana (charts, optional email alerts)
                    └──► ThingSpeak (60 s averages, MQTT/TLS or REST)
                          ▲
                          └── after a network outage: backlog of averages from InfluxDB (bulk_update.json)
```

| Service | Where | Port | Role |
|---|---|---|---|
| InfluxDB 2.x | local on the Pi | 8086 | time-series storage, also the offline buffer |
| Grafana | local on the Pi | 3000 | dashboards, optional email alerts (SMTP) |
| ThingSpeak | cloud | 8883 (MQTT/TLS), HTTPS | cloud storage, online charts |

## Installation

On Raspberry Pi OS 64-bit (full guide from a blank NVMe SSD: [docs/pi-setup.md](docs/pi-setup.md)):

```bash
git clone https://github.com/hnr015/wbudowane-czujniki.git
cd wbudowane-czujniki

./scripts/setup_pi.sh   # apt packages, SSH + I2C + SPI, groups, .venv, .env
sudo reboot

# after the reboot
cd wbudowane-czujniki
.venv/bin/python scripts/check_pi.py
```

Then install InfluxDB (org, bucket `klimat` with 90 d retention, app token in `.env`),
see [docs/influxdb.md](docs/influxdb.md):

```bash
./scripts/setup_influxdb.sh
.venv/bin/python scripts/check_influxdb.py
```

Then Grafana with the data source and the climate dashboard, see
[docs/grafana.md](docs/grafana.md). The email alerts (warning and critical) are optional:

```bash
./scripts/setup_grafana.sh   # asks whether to set up email alerts, default no
# then open http://klimat.local:3000 (first login admin / admin)
```

Then the ThingSpeak channel and MQTT device (created on the website, credentials in
`.env`), see [docs/thingspeak.md](docs/thingspeak.md):

```bash
nano .env                                      # TS_CHANNEL_ID, TS_WRITE_API_KEY, TS_MQTT_*
.venv/bin/python scripts/check_thingspeak.py   # MQTT login over TLS, --send-test to send
```

## Project structure

```
src/            the app (main loop and modules, see Usage)
config/         config.yaml: intervals, ranges, thresholds, calibration, pins
scripts/        setup and check scripts, test tools
grafana/        dashboard and alert rules (provisioned by scripts/setup_grafana.sh)
docs/           setup guides, tests, Wireshark analysis, images
report/         project report (LaTeX, Polish)
.env.example    template for .env (secrets, not in git)
```

## Documentation

| Document | Content |
|---|---|
| [docs/pi-setup.md](docs/pi-setup.md) | Raspberry Pi OS on the NVMe SSD, from a blank disk |
| [docs/influxdb.md](docs/influxdb.md) | InfluxDB: install, bucket, tokens |
| [docs/grafana.md](docs/grafana.md) | Grafana: dashboard, optional email alerts |
| [docs/thingspeak.md](docs/thingspeak.md) | ThingSpeak: channel, MQTT device, sending, offline buffer, limits, security |
| [docs/testing.md](docs/testing.md) | tests on the Pi: fault injection, network outage, long run, thermometer comparison |
| [docs/wireshark.md](docs/wireshark.md) | MQTT without vs with TLS in Wireshark |
| [report/](report/README.md) | the project report (LaTeX): build, what is still to fill in |

## Configuration

- `.env`: secrets only (template in [.env.example](.env.example)). Never commit it.
- [`config/config.yaml`](config/config.yaml): non-secret settings such as the sampling interval,
  validation limits, the calibration, the InfluxDB measurement, state thresholds, the
  buzzer, the LCD (pins, rotation, brightness), the ThingSpeak broker, system health and
  log level.

## Usage

From the repo root on the Pi:

```bash
# Every sampling.interval_s (10 s): read the Sense HAT, validate, set the state,
# write to InfluxDB, update the LCD, sound the buzzer on error, send 60 s averages
# to ThingSpeak. Ctrl+C to stop.
.venv/bin/python -m src.main

# Without InfluxDB (e.g. before it is set up; no offline buffer then)
.venv/bin/python -m src.main --no-storage

# Without the buzzer (quiet testing) / without the LCD / without ThingSpeak
.venv/bin/python -m src.main --no-buzzer
.venv/bin/python -m src.main --no-lcd
.venv/bin/python -m src.main --no-cloud

# Test mode: inject a sensor fault (E01-E04, thresholds), see docs/testing.md
.venv/bin/python -m src.main --inject hot
.venv/bin/python -m src.main --inject frozen --interval 1

# Network outage test: Wi-Fi off for 5 min, then compare InfluxDB with ThingSpeak
./scripts/network_outage.sh 5
.venv/bin/python scripts/compare_thingspeak.py --hours 1

# Long-run test report (readings, gaps, states, errors, system health) and the
# comparison with a reference thermometer (data/thermometer.csv), see docs/testing.md
.venv/bin/python scripts/long_run_report.py --start "2026-12-12 10:00"
.venv/bin/python scripts/compare_thermometer.py

# MQTT without vs with TLS: capture a test session on each port and compare,
# see docs/wireshark.md
./scripts/capture_mqtt.sh 1883
./scripts/capture_mqtt.sh 8883

# Buzzer test: plays the alarm pattern once
.venv/bin/python -m src.buzzer

# LCD test: color bars and the orientation for 15 s
.venv/bin/python -m src.lcd

# Main screen demo on the LCD (normal / warning / error), or PNG previews without the LCD
.venv/bin/python -m src.screen
.venv/bin/python -m src.screen --png /tmp
```

| Module | Role |
|---|---|
| [`src/main.py`](src/main.py) | main loop |
| [`src/sensors.py`](src/sensors.py) | Sense HAT reading |
| [`src/calibration.py`](src/calibration.py) | temperature / humidity correction from a reference thermometer |
| [`src/validation.py`](src/validation.py) | validation, error codes |
| [`src/state.py`](src/state.py) | system state normal / warning / error, thresholds |
| [`src/buzzer.py`](src/buzzer.py) | buzzer alarm in the error state (GPIO26, PWM) |
| [`src/lcd.py`](src/lcd.py) | ILI9341 LCD driver (SPI, gpiozero) |
| [`src/screen.py`](src/screen.py) | main LCD screen: state bar, measurements, reasons |
| [`src/storage.py`](src/storage.py) | InfluxDB writes |
| [`src/cloud.py`](src/cloud.py) | ThingSpeak: 60 s averages over MQTT/TLS |
| [`src/buffer.py`](src/buffer.py) | offline buffer: missed windows from InfluxDB via `bulk_update.json` |
| [`src/testmode.py`](src/testmode.py) | test mode: sensor fault injection |
| [`src/health.py`](src/health.py) | system health to InfluxDB: CPU temperature, memory, throttling |
| [`src/config.py`](src/config.py) | loads `config/config.yaml` |

### Main loop, logs and stopping

[`src/main.py`](src/main.py) runs all modules every `sampling.interval_s` (10 s), at a fixed
rate:

```
read Sense HAT → validate (E01–E04) → ThingSpeak link (E06) → state → InfluxDB (E05)
→ log → LCD → buzzer → ThingSpeak averages + backlog → system health (every 60 s)
```

- **Logs** go to the console and to `logs/klimat.log` (rotated at 1 MB, 5 old files kept,
  see `logging` in [`config/config.yaml`](config/config.yaml)). A fault is logged when it
  appears, again every 10 min while it stays (`still active`), and when it is `cleared`;
  state changes are logged once. Follow it live with `tail -f logs/klimat.log`.
- **Stopping:** Ctrl+C or `kill` / `systemctl stop` (SIGTERM) finish the current reading,
  then close everything: MQTT disconnected, LCD off, buzzer silent, InfluxDB closed. The
  last line sums up the run, e.g. `Stopped: ran 2 h 13 min, 798 readings, E06 x15`.
  A second Ctrl+C stops at once.
- **Errors:** a missing optional device (LCD, buzzer) is logged and the app runs without it.
  An unexpected error in one reading is logged with its traceback and the loop goes on;
  5 in a row stop the app.
- **Exit codes:** 0 stopped, 1 configuration / start error or repeated errors (so a service
  manager can restart it).

## System states

| State | When |
|---|---|
| **normal** (0) | readings valid and inside the warning thresholds |
| **warning** (1) | a warning threshold crossed, or E04 / E06 |
| **error** (2) | a critical threshold crossed, or E01 / E02 / E03 / E05 |

The worst cause wins. The state is logged when it (or its cause) changes and written to
InfluxDB with every reading (field `state`). Thresholds from `state.thresholds` in
[`config/config.yaml`](config/config.yaml):

| Quantity | Warning outside | Critical outside | Hysteresis |
|---|---|---|---|
| temperature (HTS221) | 18–26 °C | 15–30 °C | 0.5 °C |
| humidity | 30–60 % RH | 20–70 % RH | 2 % RH |

Pressure has no thresholds, only validation (E02). Hysteresis: after crossing a threshold,
the value has to come back inside by the hysteresis before the state drops (e.g. a
temperature warning above 26 °C ends at 25.5 °C or below), so the state does not flicker.

### Buzzer

In the **error** state the buzzer on the Maker HAT Base (GPIO26) plays 3 short beeps,
then repeats them after 30 s of silence until the state leaves error. Warnings do not
sound it. The tone is PWM (2000 Hz, 50 % duty) from gpiozero; pattern and frequency are
in `buzzer` in [`config/config.yaml`](config/config.yaml). If the buzzer cannot be opened
(e.g. GPIO26 in use), the error is logged and the app keeps measuring without it.

### LCD

The main screen is redrawn after every reading:

![Main screen in the three states](docs/img/screen.png)

- state bar at the top: **green** normal, **yellow** warning, **red** error, with the time,
- temperature (HTS221), humidity and pressure; a value outside its warning / critical range
  is yellow / red, a missing value (E01) shows `--`,
- at the bottom, what is wrong: error codes and crossed thresholds,
- in the error state the whole screen turns red.

The layout fits landscape (320×240, default) and portrait (240×320), see `lcd.rotation`
in [`config/config.yaml`](config/config.yaml). If the LCD cannot be opened, the error is
logged and the app keeps measuring without it. When the app stops, the display is turned
off, so it never shows stale values.

### Email alerts (optional)

The system works without them: the state is shown on the LCD, by the buzzer and on the
dashboard. If they are set up, Grafana emails when the state is **warning** for 5 min or
**error** for 1 min, and when the app has written no readings for 5 min. SMTP settings and
rules: [docs/grafana.md](docs/grafana.md#email-alerts-optional).

## Error codes

| Code | Error | Detection | Severity |
|---|---|---|---|
| E01 | no sensor response | read raises, or a value is missing / NaN | error |
| E02 | value out of sensor range | outside the datasheet range in `validation.ranges` | error |
| E03 | frozen reading | a chip (HTS221 or LPS25HB) returns identical values `validation.frozen_readings` times in a row (30 = 5 min) | error |
| E04 | temperature sensors disagree | \|T(HTS221) − T(LPS25HB)\| > `validation.max_temperature_diff` (3 °C) | warning |
| E05 | InfluxDB write failed | storage client error | error |
| E06 | no network / cloud send failed | no MQTT connection to ThingSpeak, login refused, publish or backlog (`bulk_update.json`) failed | warning |

Sensor ranges used for E02:

| Sensor | Quantity | Range |
|---|---|---|
| HTS221 | humidity | 0–100 % RH |
| HTS221 | temperature | −40…120 °C |
| LPS25HB | pressure | 260–1260 hPa |
| LPS25HB | temperature | −30…105 °C |

