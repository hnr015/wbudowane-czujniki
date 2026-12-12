# Grafana on the Pi

Grafana runs locally on the Pi and shows the readings from InfluxDB. Optionally it also
sends email alerts when the system state is warning or error.

| Setting | Value |
|---|---|
| URL | `http://klimat.local:3000` |
| First login | `admin` / `admin`, Grafana then asks for a new password |
| Data source | `InfluxDB klimat` (Flux, uid `influxdb-klimat`), read-only token |
| Dashboard | Dashboards > Klimat > **Indoor climate** (uid `klimat-climate`) |
| Alert rules (optional) | Alerting > Alert rules > Klimat: **Climate warning**, **Climate critical** |
| Email settings (optional) | `/etc/grafana/klimat-alerts.env` (root only), change with `./scripts/setup_grafana.sh --email` |

## Install and set up

After [InfluxDB](influxdb.md), from the repo root on the Pi:

```bash
./scripts/setup_grafana.sh
```

[`scripts/setup_grafana.sh`](../scripts/setup_grafana.sh) is safe to run again. It:

1. adds the Grafana apt repository and installs `grafana` (OSS),
2. creates an InfluxDB token that can **only read** the `klimat` bucket and saves it as
   `INFLUX_GRAFANA_TOKEN` in `.env`,
3. installs the provisioning files from [`grafana/`](../grafana):
   - the data source, filled in from `.env`, to
     `/etc/grafana/provisioning/datasources/klimat-influxdb.yaml` (mode 640, it holds the token),
   - the dashboard provider to `/etc/grafana/provisioning/dashboards/klimat.yaml`,
   - the dashboards to `/var/lib/grafana/dashboards/klimat/`,
4. asks whether to set up the optional email alerts (see below), default no; with `--email`
   it asks for the SMTP settings straight away,
5. enables and restarts `grafana-server`.

## Dashboard

[`grafana/dashboards/climate.json`](../grafana/dashboards/climate.json), refreshed every 30 s:

| Panel | Content |
|---|---|
| System state | Normal / Warning / Error, the `state` of the last reading (README > System states) |
| Temperature, Humidity, Pressure | last reading, temperature and humidity colored by the thresholds |
| Last reading | seconds since the last point, red after 30 s: the app is not writing |
| Temperature | HTS221 (main) and LPS25HB on one chart, the gap between them shows E04; dashed lines at the thresholds |
| Humidity | chart with dashed lines at the thresholds |
| Pressure | chart |
| Errors | readings with error codes in the selected range, newest first |
| Pi CPU and Sense HAT temperature | CPU temperature (`system` measurement, [`src/health.py`](../src/health.py)) next to the HTS221: shows how the Pi warms the Sense HAT |
| App memory | memory used by the app; steady growth over days would be a leak (long-run test, [testing.md > 3](testing.md#3-long-run-test)) |

Charts show the mean per time bucket. The threshold colors and lines are copies of
`state.thresholds` in [`config/config.yaml`](../config/config.yaml): when you change the
thresholds there, change them in the dashboard too.

## Email alerts (optional)

The email alerts are not required: without them the state is still shown on the LCD, by
the buzzer and on the dashboard. `setup_grafana.sh` installs them only if you answer `y`
or run it with `--email`.

Two alert rules watch the `state` field that the app writes with every reading
(README > System states):

| Rule | Fires when | Severity |
|---|---|---|
| Climate warning | state is warning (1) for 5 min | `warning` |
| Climate critical | state is error (2) for 1 min, or no readings for 5 min (app stopped) | `critical` |

Both are evaluated every minute and go to the `klimat-email` contact point. The email links
to the System state panel of the dashboard, and a second email is sent when the alert is
resolved. While an alert keeps firing, it is repeated every 4 h. The warning waits 5 min so
short crossings do not send email; the error state also sounds the buzzer at once.

Files: [`grafana/provisioning/alerting/`](../grafana/provisioning/alerting)
(`klimat-rules.yaml`, `klimat-contact.yaml`), installed to `/etc/grafana/provisioning/alerting/`.

### SMTP settings

The first run of `./scripts/setup_grafana.sh` asks:

| Question | Gmail |
|---|---|
| SMTP server host:port | `smtp.gmail.com:587` |
| SMTP user | your Gmail address |
| SMTP password | an **app password**: Google account > Security > 2-Step Verification > App passwords (needs 2-Step Verification on) |
| Send from address | your Gmail address |
| Send alerts to | one or more addresses, separated with `;` |

The answers are saved to `/etc/grafana/klimat-alerts.env` (mode 600, root only, never in the
repo). A systemd drop-in (`/etc/systemd/system/grafana-server.service.d/klimat-alerts.conf`)
passes them to Grafana as `GF_SMTP_*` environment variables, the same as the `[smtp]`
section of `grafana.ini`. To change them, run `./scripts/setup_grafana.sh --email`.
Without these settings Grafana runs without alert rules and without a contact point.

### Testing

- Send a test email: Alerting > Contact points > `klimat-email` > Test.
- Whole chain: lower a threshold below the room value in `config/config.yaml`, e.g.
  `humidity: warning: [30, 35]`, and restart the app. The dashboard turns yellow, Alerting >
  Alert rules shows Climate warning as Pending and after 5 min as Firing, and the email
  arrives. Put the value back afterwards: a resolved email follows.
- App stopped: stop `src.main`; after about 6 min Climate critical fires (no data).

## Changing the dashboard

The repo is the source of truth (`allowUiUpdates: false`), so changes saved in the UI are
not kept. To change it:

1. open the dashboard, click Make editable / Edit and change it (it cannot be saved over the provisioned one),
2. Share > Export > Export as JSON, keep `"uid": "klimat-climate"`,
3. replace `grafana/dashboards/climate.json` with it and run `./scripts/setup_grafana.sh` again.

## Troubleshooting

| Problem | Fix |
|---|---|
| `InfluxDB is not set up yet` | Run `./scripts/setup_influxdb.sh` first. |
| Panels show "No data" | Is the app running (`.venv/bin/python -m src.main`)? The Last reading panel shows how old the data is. |
| Data source error 401 | The Grafana token was deleted in InfluxDB. Clear `INFLUX_GRAFANA_TOKEN` in `.env` and run the script again. |
| Grafana does not start | `journalctl -u grafana-server -e`. Check that nothing else uses port 3000. |
| Forgot the admin password | `sudo grafana cli admin reset-admin-password <new password>` |
| No alert emails | Alerting > Alert rules: is the rule Firing? Then check the SMTP settings (`--email`) and `journalctl -u grafana-server -e \| grep -i smtp`. Gmail needs an app password. |
| `535 Username and Password not accepted` | Wrong user or app password, run `./scripts/setup_grafana.sh --email`. |
| Grafana does not start after the alert setup | An alerting provisioning error, see `journalctl -u grafana-server -e`. |
