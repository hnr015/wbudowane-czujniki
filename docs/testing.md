# Testing

Tests on the Pi with the whole system running. Each section has a procedure and a results
table to fill in (date, result, notes / screenshot file).

## 1. Test mode: sensor fault injection

The Sense HAT cannot be unplugged or heated safely, so the app can change its own
readings: [`src/testmode.py`](../src/testmode.py). After `--inject-after` seconds the fault
starts, after `--inject-for` more seconds the readings are real again, so both the alarm
and the recovery can be seen.

```bash
.venv/bin/python -m src.main --inject <fault> [--inject-after S] [--inject-for S] [--interval S]
```

| Option | Default | Meaning |
|---|---|---|
| `--inject` | | fault, see the table below |
| `--inject-after` | 30 s | start the fault after this time |
| `--inject-for` | 120 s | keep it this long, `0` = until Ctrl+C |
| `--interval` | `sampling.interval_s` (10 s) | read more often, e.g. `1` gets to E03 in 30 s |

Everything else runs as usual: state, LCD, buzzer, InfluxDB, Grafana alerts (if set up),
ThingSpeak.
The log shows `TEST MODE` lines when the fault starts and ends.

### Expected results

| Fault | What is injected | Code | State | LCD | Buzzer |
|---|---|---|---|---|---|
| `out-of-range` | humidity 120 %, pressure 0 hPa | E02 | error | red screen | yes |
| `frozen` | the same values every reading | E03 after `validation.frozen_readings` (30) readings | error | red screen | yes |
| `no-response` | the read raises an error | E01 | error | red screen, values `--` | yes |
| `nan` | humidity NaN | E01 | error | red screen, humidity `--` | yes |
| `mismatch` | LPS25HB temperature +5 °C | E04 | warning | yellow bar | no |
| `warm` | temperature 27 °C | – (warning threshold 26 °C) | warning | yellow bar, temperature yellow | no |
| `hot` | temperature 31 °C | – (critical threshold 30 °C) | error | red screen, temperature red | yes |

After the fault ends: the log shows `Exx cleared` and `State error -> normal`, the LCD turns
green and the buzzer stops.

Only if the optional Grafana email alerts are set up: they need the state to last: warning 5 min, error 1 min (the rules are
checked every minute). For the email, use `--inject-for 420` (7 min) or `--inject-for 0`.

### Procedure

1. Start the app with a fault, e.g. `.venv/bin/python -m src.main --inject hot --inject-for 420`.
2. Check the LCD, the buzzer and the log when the fault starts (after 30 s).
3. Check the Grafana dashboard (System state, Errors table) and Alerting > Alert rules.
4. If email alerts are set up: wait for the email (warning ≈ 6 min, error ≈ 2 min after the
   start of the fault).
5. After the fault ends, check the recovery (and the "resolved" email, if set up).
6. Ctrl+C.

### Results

| Fault | Date | Code / state as expected | LCD | Buzzer | Email | Notes |
|---|---|---|---|---|---|---|
| `out-of-range` | | | | | | |
| `frozen` | | | | | | |
| `no-response` | | | | | | |
| `nan` | | | | | | |
| `mismatch` | | | | | | |
| `warm` | | | | | | |
| `hot` | | | | | | |

Verified on a PC with a stubbed Sense HAT (no hardware): every fault gives the code and
state in the table above, and after the fault ends the code is cleared and the state
returns to normal.

### Test data

Points written in test mode have the InfluxDB tag `test=true`. To delete them later, on the
Pi:

```bash
influx delete --bucket klimat \
  --start 1970-01-01T00:00:00Z --stop "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
  --predicate '_measurement="climate" AND test="true"'
```

ThingSpeak cannot tell test data apart. Use `--no-cloud` unless the test is about the cloud.

## 2. Network outage: offline buffer

Checks that no measurement is lost when the network is down: during the outage the app
shows E06 and keeps writing to InfluxDB; when the network is back, the missed 60 s windows
go to ThingSpeak over REST (`bulk_update.json`) and live MQTT sending goes on (see
[thingspeak.md > 7. Offline buffer](thingspeak.md#7-offline-buffer)).

Two tools:

- [`scripts/network_outage.sh`](../scripts/network_outage.sh) `[MINUTES] [--all]` turns
  Wi-Fi off (`nmcli radio wifi off`; `--all`: all networking, Ethernet too) and back on by
  itself after MINUTES (default 5). It runs detached, so it comes back even though the SSH
  session drops. Times (UTC) go to `logs/network_outage.log`.
- [`scripts/compare_thingspeak.py`](../scripts/compare_thingspeak.py) `[--hours H | --start
  "YYYY-MM-DD HH:MM"] [--all]` lists every window: the mean temperature in InfluxDB and in
  ThingSpeak, and how the entry arrived (`live (MQTT, +N s)` or `backlog (REST)`). At the
  end: missing windows, duplicates, values that differ; exit code 1 if a window is missing
  or duplicated. `--all` lists every window, not only the outage and the problems. A
  private channel needs `TS_READ_API_KEY` in `.env`.

### Before the test

- ThingSpeak works (`.venv/bin/python scripts/check_thingspeak.py`) and InfluxDB too.
- The app must keep running while SSH drops: start it in `tmux` (`sudo apt install tmux`,
  then `tmux`, start the app, detach with Ctrl+B D, back with `tmux attach`), or with
  `nohup` (output only in `logs/klimat.log`, stop with `pkill -INT -f src.main`):

  ```bash
  nohup .venv/bin/python -m src.main > /dev/null 2>&1 &
  ```

- If the Pi is also on Ethernet and SSH goes over it, Wi-Fi off does not drop SSH. Check
  which interface has the default route: `ip route | grep default`. With Ethernet as the
  default route, use `--all` (then SSH drops too).

### Procedure

1. Start the app, let it send live for at least 3 min (`ThingSpeak: sent ...` in the log).
2. `./scripts/network_outage.sh 5`, SSH drops.
3. Watch the LCD: within about 1–2 min the bar turns yellow with E06 (MQTT notices a dead
   connection only by its keepalive, 60 s).
4. After about 5 min the network is back. Reconnect over SSH and check the log:

   ```bash
   cat logs/network_outage.log
   grep -E "ThingSpeak|E06" logs/klimat.log | tail -n 30
   ```

5. Wait 2 min, then compare (the channel shows the backlog right away, the comparison
   needs the first live window after it):

   ```bash
   .venv/bin/python scripts/compare_thingspeak.py --hours 1
   ```

6. Screenshot the ThingSpeak channel chart around the outage, and the Grafana dashboard
   (System state: a warning band during the outage).
7. Repeat with a longer outage, e.g. `./scripts/network_outage.sh 30`.

### Expected results

- During the outage: `ThingSpeak: disconnected`, `E06 no network / cloud send failed`,
  state `warning`, yellow LCD bar, no buzzer; once `ThingSpeak: not connected, average of
  ... not sent (the offline buffer sends it later)` (the next windows wait for the backlog
  quietly). Readings still go to InfluxDB (the Grafana dashboard has no gap).
- After the network is back: `ThingSpeak: connected`, then within 15 s
  `ThingSpeak backlog: sent N windows over REST (HH:MM-HH:MM UTC)`, `E06 cleared`, state
  `normal`, then `ThingSpeak: sent ...` live again.
- `compare_thingspeak.py`: the outage minutes show `backlog (REST)`, the rest
  `live (MQTT, +N s)`; `Missing: 0, duplicates: 0`, exit code 0.
- Grafana (only with email alerts set up): the warning email needs 5 min of warning, so a 5 min outage may not trigger it.
  With a longer outage the email can only go out after the network is back.

**Known limit, the start of the outage:** ThingSpeak MQTT has QoS 0 only, with no
confirmation. Until the keepalive notices the dead connection (up to 1–2 min), a window
can be published into the dead socket: the app counts it as sent, so the backlog does not
send it again. `compare_thingspeak.py` then shows 1 (rarely 2) missing windows right at the
start of the outage, after them the backlog windows. Windows during the rest of the outage
are not lost. Record it in the results, it is a property of MQTT QoS 0.

### Results

| Date | Outage (UTC, from `network_outage.log`) | Windows in the outage | Sent by backlog | Missing / duplicates | E06 / LCD as expected | Notes |
|---|---|---|---|---|---|---|
| | | | | | | |
| | | | | | | |

Verified on a PC with a stubbed InfluxDB and a local stub of the ThingSpeak feeds API:
`compare_thingspeak.py` reports live and backlog entries, a missing window, a duplicate and
a value that differs, and a refused read of a private channel. `network_outage.sh` was not
run on a PC (it needs NetworkManager).

## 3. Long-run test

Several days (at least 3, better 7) of continuous work, as in normal use. It shows what
short tests cannot: gaps, crashes, memory leaks, the Pi overheating or losing power,
the disk filling up, and the cloud copy staying complete over days.

The app writes its own health to InfluxDB every minute ([`src/health.py`](../src/health.py),
measurement `system`): Pi CPU temperature, memory of the app, load, free disk, throttling
(`vcgencmd get_throttled`: under-voltage, frequency capped), app and Pi uptime. Once an
hour the same goes to the log (`Health: CPU 52.3 °C, RAM 45.1 MB, ...`). The dashboard has
two panels for it: Pi CPU and Sense HAT temperature, App memory.

[`scripts/long_run_report.py`](../scripts/long_run_report.py) sums up a period from InfluxDB:

```bash
.venv/bin/python scripts/long_run_report.py --start "2026-12-12 10:00"   # UTC, until now
.venv/bin/python scripts/long_run_report.py --days 7
```

- readings: how many of the expected (one per `sampling.interval_s` from the first
  reading on), gaps longer than 3 intervals with times, min / mean / max of each
  quantity, time in each state, error codes (readings, how many times),
- a table per day (UTC),
- system health: CPU temperature, app memory (first and last hour, trend in MB/day),
  load, free disk, throttling, app restarts and Pi reboots (from the uptimes),
- the `compare_thingspeak.py` commands for the period, in parts of at most 120 h.

Test-mode points (`test=true`) are left out.

### Before the test

- The app must survive SSH disconnects: run it in `tmux` (section 2). A crash or a
  reboot ends the run until it is started again: note it in the results (the optional
  systemd service, issue #28, would restart it by itself).
- The log keeps about 6 days (1 MB a day, `logging.backups: 5`). For a 7-day run set
  `backups: 10` in [`config/config.yaml`](../config/config.yaml) before starting.
- Note the start time in UTC: `date -u '+%F %H:%M'`.
- Do not run test mode or the outage test during the long run, they would show up as
  errors and gaps.

### During the test

Once a day: look at the dashboard (gaps in the charts, System state, App memory), and
`grep -E "Health|ERROR|CRITICAL" logs/klimat.log | tail`. Write down the reference
thermometer a few times a day for section 4.

### Pass criteria

| What | Pass |
|---|---|
| Readings | ≥ 99 % of the expected, every gap explained |
| App restarts | 0 not caused on purpose; no `CRITICAL` in the log |
| App memory | no steady growth: trend below 1 MB/day, the last hour close to the first |
| CPU temperature | below 80 °C (the Pi 5 starts to throttle at 80 °C) |
| Throttling | `none` (under-voltage = the power supply is too weak) |
| Disk free | not falling fast (InfluxDB grows slowly) |
| ThingSpeak | `compare_thingspeak.py`: `Missing: 0, duplicates: 0` (or only the known outage start, section 2) |

### After the test

```bash
date -u '+%F %H:%M'   # the end time
.venv/bin/python scripts/long_run_report.py --start "<start time>" | tee logs/long_run_report.txt
# then the compare_thingspeak.py commands it prints
```

Screenshot the dashboard with the whole period selected.

### Results

| Start (UTC) | End (UTC) | Duration | Readings % | Gaps (reason) | Restarts / reboots | Memory first → last hour, trend | CPU max | Throttling | ThingSpeak missing / duplicates | Notes |
|---|---|---|---|---|---|---|---|---|---|---|
| | | | | | | | | | | |

Verified on a PC: the report on generated data (2 days, a 12 min gap with an app restart,
E06 / E04 / E01 episodes, growing memory, throttling) and on a period with no data;
health values from fake `/proc` and `/sys` files and a fake `vcgencmd`. Not run against a
real InfluxDB yet.

## 4. Comparison with a reference thermometer

The Sense HAT sits on top of the Pi and the CPU warms it, so it usually reads too warm,
often by several °C, and the humidity too low: the HTS221 measures relative humidity at
its own, warmer, temperature. A reference thermometer / hygrometer next to it shows by
how much, and gives the calibration.

### How to measure

- Put the reference at the same height next to the Pi, 10–20 cm away, not above it
  (warm air rises), out of the sun and away from a heater. After moving it, wait
  15–30 min.
- Write down its readings at least 10 times over several days (during the long run),
  at different times: morning, evening, heating on and off, window open. Read it when
  the value is steady, with the Pi's time (`date`).
- Note the reference model and its accuracy (e.g. ±1 °C, ±5 % RH).

`data/thermometer.csv` (not in git, keep a copy for the report), local time of the Pi,
humidity can be empty, `#` lines are comments; a file saved by Excel with `;` and decimal
commas works too:

```
# reference: <model>, ±1 °C, ±5 % RH, 15 cm left of the Pi
time,temperature,humidity,note
2026-12-12 08:00,21.4,48,morning, window closed
2026-12-12 20:30,22.1,,humidity not read
```

### Compare

```bash
.venv/bin/python scripts/compare_thermometer.py [--file data/thermometer.csv] [--window 2] [--utc]
```

[`scripts/compare_thermometer.py`](../scripts/compare_thermometer.py) takes the mean of
the Sense HAT readings in InfluxDB ±2 min around each time and the CPU temperature,
and prints:

- every row: reference, Sense HAT, difference, CPU temperature,
- the differences: mean (the bias), mean |difference|, largest, standard deviation,
- the correlation of the temperature difference with the CPU temperature (near +1:
  the CPU heat causes it),
- the calibration for `config/config.yaml` that removes the mean difference, and the
  differences that would be left with it.

### Calibration

[`src/calibration.py`](../src/calibration.py), `calibration` in
[`config/config.yaml`](../config/config.yaml), applied to every reading:

- `temperature_offset` is added to both temperatures (HTS221 and LPS25HB, so the E04
  check still compares the same thing),
- the humidity is recomputed for the corrected temperature: the amount of water vapour
  stays the same, colder air means higher relative humidity (Magnus formula,
  RH_new = RH · e_s(T_sensor) / e_s(T_corrected)). This alone usually removes most of the
  humidity difference,
- then `humidity_offset` is added.

1. Run the comparison, put the suggested values in `config/config.yaml`, restart the app
   (the log shows `Calibration: temperature -3.80 °C, ...`).
2. Write down a few more readings and compare again: the differences should be within
   the accuracy of the HTS221 (±0.5 °C, ±3.5 % RH) plus the reference's.
3. Note the date: from then on InfluxDB and ThingSpeak have corrected values, the
   older data stays as measured.

A constant offset cannot follow a changing CPU load: if the difference changes a lot
with the CPU temperature (large standard deviation, r near +1), lift the Sense HAT away
from the Pi (a 40-pin extension cable) rather than calibrate more.

### Results

| Date | Reference (model, accuracy) | Rows | T difference before (mean / max) | RH difference before | r with CPU | Calibration | T difference after | RH difference after |
|---|---|---|---|---|---|---|---|---|
| | | | | | | | | |

Verified on a PC with generated data (Sense HAT 3.8 °C too warm, depending on the CPU
temperature, humidity from the same water vapour): the suggested calibration is
-3.8 °C / +0.1 % RH, after applying it the mean differences are about 0, as predicted.
Also checked: a row with no Sense HAT data, a row without humidity, an Excel file (BOM,
`;`, decimal commas), a row without a temperature (refused with the line number).

## 5. MQTT with and without TLS

The Wireshark comparison of port 1883 (plain) and 8883 (TLS) has its own page:
[wireshark.md](wireshark.md).
