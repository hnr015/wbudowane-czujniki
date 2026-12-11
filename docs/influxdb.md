# InfluxDB on the Pi

InfluxDB 2.x runs locally on the Pi and stores every reading. It is also the offline
buffer: when the network is down, the backlog for ThingSpeak is read back from here.

| Setting | Value |
|---|---|
| URL | `http://localhost:8086` (UI: `http://klimat.local:8086`) |
| Org | `wbudowane-czujniki` (`INFLUX_ORG` in `.env`) |
| Bucket | `klimat` (`INFLUX_BUCKET` in `.env`) |
| Retention | 90 days |
| Data on disk | `/var/lib/influxdb` (on the NVMe SSD) |

## Install and set up

After [the Pi setup](pi-setup.md), from the repo root on the Pi:

```bash
./scripts/setup_influxdb.sh
```

[`scripts/setup_influxdb.sh`](../scripts/setup_influxdb.sh) is safe to run again. It:

1. adds the InfluxData apt repository, after checking the signing key fingerprint
   (`24C975CBA61A024EE1B631787C3D57159FC2F927`, from the
   [install docs](https://docs.influxdata.com/influxdb/v2/install/)),
2. installs `influxdb2` (server) and `influxdb2-cli` (`influx` command),
3. enables and starts the `influxdb` service,
4. runs `influx setup` once: asks for the admin username and password and creates the
   org and the bucket with 90 d retention,
5. creates an **app token** with read/write access to the `klimat` bucket only and saves
   `INFLUX_URL`, `INFLUX_ORG`, `INFLUX_BUCKET` and `INFLUX_TOKEN` in `.env`.

The app never uses the admin token. That one stays in the `influx` CLI config
(`~/.influxdbv2/configs`) on the Pi.

## Check

```bash
.venv/bin/python scripts/check_influxdb.py
```

It reads `.env`, pings InfluxDB and checks that the app token sees the bucket and its
retention. It writes nothing.

With the CLI (admin config):

```bash
influx bucket list
influx auth list
```

## Data schema

[`src/storage.py`](../src/storage.py) writes one point per reading (every 10 s), with
second precision:

| Part | Name | Type | Content |
|---|---|---|---|
| measurement | `climate` | | set in `config/config.yaml` (`storage.measurement`) |
| tag | `host` | string | hostname of the Pi |
| tag | `test` | string | `true` only for points written in test mode (`--inject`, [testing.md](testing.md)) |
| field | `temperature` | float | °C, HTS221 (main value) |
| field | `temperature_pressure` | float | °C, LPS25HB |
| field | `humidity` | float | % RH, HTS221 |
| field | `pressure` | float | hPa, LPS25HB |
| field | `error_code` | string | `""` when the reading is fine, otherwise the codes, e.g. `E03,E04` |
| field | `state` | integer | system state: 0 normal, 1 warning, 2 error (README > System states) |

Missing or NaN values are not written. When the Sense HAT does not respond (E01), the point
has only `error_code` and `state`, so gaps in the data are explained. A failed write is logged as E05
and the loop goes on.

Last hour, as 1-minute means (Flux, e.g. in the InfluxDB UI > Data Explorer > Script Editor):

```flux
from(bucket: "klimat")
  |> range(start: -1h)
  |> filter(fn: (r) => r._measurement == "climate" and r._field == "temperature")
  |> aggregateWindow(every: 1m, fn: mean)
```

## Common tasks

| Task | Command |
|---|---|
| Service status / logs | `sudo systemctl status influxdb`, `journalctl -u influxdb -f` |
| Change retention | `influx bucket update --id <BUCKET_ID> --retention 30d` |
| New app token | delete `INFLUX_TOKEN` value in `.env`, run `./scripts/setup_influxdb.sh` again |
| Remove an old token | `influx auth list`, then `influx auth delete --id <ID>` |

## Troubleshooting

| Problem | Fix |
|---|---|
| `fingerprint does not match` | InfluxData rotated its signing key. Take the current fingerprint from the [install docs](https://docs.influxdata.com/influxdb/v2/install/) and update `KEY_FPR` in the script. |
| `InfluxDB is not responding` | `journalctl -u influxdb -e`. Check that nothing else uses port 8086. |
| `no working admin config` | Setup was done in the UI, not with the script. Create a CLI config with the admin token (UI > Load Data > API Tokens): `influx config create --active -n default -u http://localhost:8086 -o wbudowane-czujniki -t <ADMIN_TOKEN>` |
| `token cannot read bucket` | The token in `.env` was deleted or belongs to another bucket. Clear `INFLUX_TOKEN` in `.env` and run the setup script again. |
