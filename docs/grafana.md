# Grafana on the Pi

Grafana runs locally on the Pi and shows the readings from InfluxDB. Email alerts are
added in #13.

| Setting | Value |
|---|---|
| URL | `http://klimat.local:3000` |
| First login | `admin` / `admin`, Grafana then asks for a new password |
| Data source | `InfluxDB klimat` (Flux, uid `influxdb-klimat`), read-only token |
| Dashboard | Dashboards > Klimat > **Indoor climate** (uid `klimat-climate`) |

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
4. enables and restarts `grafana-server`.

## Dashboard

[`grafana/dashboards/climate.json`](../grafana/dashboards/climate.json), refreshed every 30 s:

| Panel | Content |
|---|---|
| System state | Normal / Warning / Error from the error codes of the last reading (E04, E06 = warning; E01, E02, E03, E05 = error) |
| Temperature, Humidity, Pressure | last reading |
| Last reading | seconds since the last point, red after 30 s: the app is not writing |
| Temperature | HTS221 (main) and LPS25HB on one chart, the gap between them shows E04 |
| Humidity, Pressure | charts, mean per time bucket |
| Errors | readings with error codes in the selected range, newest first |

The System state panel is derived from `error_code` for now. When the state machine with
warning and critical thresholds is added (#11), the panel will switch to its state.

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
