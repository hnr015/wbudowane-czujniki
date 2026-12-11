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
