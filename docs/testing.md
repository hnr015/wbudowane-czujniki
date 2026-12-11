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

Everything else runs as usual: state, LCD, buzzer, InfluxDB, Grafana alerts, ThingSpeak.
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

Grafana email alerts need the state to last: warning 5 min, error 1 min (the rules are
checked every minute). For the email, use `--inject-for 420` (7 min) or `--inject-for 0`.

### Procedure

1. Start the app with a fault, e.g. `.venv/bin/python -m src.main --inject hot --inject-for 420`.
2. Check the LCD, the buzzer and the log when the fault starts (after 30 s).
3. Check the Grafana dashboard (System state, Errors table) and Alerting > Alert rules.
4. Wait for the email (warning ≈ 6 min, error ≈ 2 min after the start of the fault).
5. After the fault ends, check the recovery and the "resolved" email.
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
- Grafana: the warning email needs 5 min of warning, so a 5 min outage may not trigger it.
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
