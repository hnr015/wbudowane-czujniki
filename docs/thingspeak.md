# ThingSpeak (cloud)

ThingSpeak keeps a cloud copy of the readings: 60 s averages, sent over MQTT with TLS.
When the network is down, the backlog is sent later from InfluxDB.

| Setting | Value |
|---|---|
| Channel | 1 channel, 4 fields (below) |
| MQTT broker | `mqtt3.thingspeak.com`, port **8883 (TLS)** |
| Publish topic | `channels/<CHANNEL_ID>/publish`, payload `field1=21.5&field2=45.2&field3=1012.3&field4=0` |
| REST | `https://api.thingspeak.com/update.json`, backlog `channels/<CHANNEL_ID>/bulk_update.json` |
| Credentials | `.env`: `TS_CHANNEL_ID`, `TS_WRITE_API_KEY`, `TS_MQTT_*`, `TS_ALERTS_API_KEY` |
| Non-secret settings | `thingspeak` in [`config/config.yaml`](../config/config.yaml) |

Channel fields:

| Field | Content | Unit |
|---|---|---|
| `field1` | temperature (HTS221) | °C |
| `field2` | humidity | % RH |
| `field3` | pressure | hPa |
| `field4` | system state: 0 normal, 1 warning, 2 error | |

## 1. Create the channel

1. Sign in at [thingspeak.mathworks.com](https://thingspeak.mathworks.com) (free MathWorks account).
2. Channels > My Channels > **New Channel**:
   - Name: `Indoor climate`
   - Field 1: `Temperature`, Field 2: `Humidity`, Field 3: `Pressure`, Field 4: `State`
     (tick the 4 checkboxes)
   - Save Channel.
3. Note the **Channel ID** shown on the channel page.
4. Tab **API Keys**: copy the **Write API Key**. It writes to this channel only.
5. Tab **Sharing**: keep it private, or make it public to show the charts without logging in.

## 2. Create the MQTT device

The app publishes as an MQTT device that may access only this channel.

1. Devices > **MQTT** > **Add a new device**, name e.g. `klimat-pi`.
2. Authorize channels to access: select `Indoor climate`, **Add Channel**, keep **Publish**
   allowed.
3. **Add Device**. The credentials (Client ID, Username, Password) are shown once: use
   **Download Credentials** (Plain Text) and keep the file somewhere safe, not in the repo.

## 3. Alerts API key (optional)

Account > **My Profile** > **Alerts API Key**. It is used for fallback email alerts from
ThingSpeak (`alerts/send`) if Grafana's email does not work.

## 4. Fill in `.env` on the Pi

```bash
nano .env
```

```env
TS_CHANNEL_ID=1234567
TS_WRITE_API_KEY=XXXXXXXXXXXXXXXX
TS_MQTT_CLIENT_ID=<Client ID from the credentials file>
TS_MQTT_USERNAME=<Username>
TS_MQTT_PASSWORD=<Password>
TS_ALERTS_API_KEY=<optional>
```

## 5. Check

```bash
.venv/bin/python scripts/check_thingspeak.py              # login only, sends nothing
.venv/bin/python scripts/check_thingspeak.py --send-test  # also 2 test entries
```

[`scripts/check_thingspeak.py`](../scripts/check_thingspeak.py) checks the `.env` values and
logs in to the broker over TLS with the device credentials (it prints the TLS version and
cipher). With `--send-test` it also writes one entry via REST (write API key) and, 16 s
later, one via MQTT. The test entries have only a status text and no field values, so they
do not show on the charts; you can see them in the channel's data export.

## 6. Sending from the app

[`src/cloud.py`](../src/cloud.py) runs in the main loop (`python -m src.main`; `--no-cloud`
to turn it off):

- The readings are averaged over `thingspeak.interval_s` (60 s). Windows follow the clock
  (12:00:00–12:00:59, …), the same buckets as `aggregateWindow(every: 1m)` in InfluxDB.
- A window is sent when the first reading of the next one arrives, as one MQTT message to
  `channels/<CHANNEL_ID>/publish`, e.g. `field1=22.51&field2=45.27&field3=1012.35&field4=1`:
  mean temperature, humidity and pressure, and the **worst** state in the window.
  Missing / NaN values are left out of the mean.
- The MQTT client (paho, TLS with certificate check) runs in the background and reconnects
  by itself (1 s, then up to 60 s between attempts). The app starts without waiting for the
  network.
- When the broker cannot be reached, the login is refused or a publish fails, the app
  reports **E06** (warning state, yellow bar, logged and stored in InfluxDB) and the window
  is not sent live. The offline buffer (below) sends it later from InfluxDB.
- Never more than one update per 15 s (free account limit), and `interval_s` below 15 is
  refused at start.

Log lines:

```
INFO climate.cloud: ThingSpeak: connected to mqtt3.thingspeak.com:8883
INFO climate.cloud: ThingSpeak: sent 12:00 UTC, 6 readings: temperature=22.51, humidity=45.27, pressure=1012.35, state normal
WARNING climate: E06 no network / cloud send failed: MQTT login refused: Bad user name or password
```

## 7. Offline buffer

[`src/buffer.py`](../src/buffer.py). Nothing is kept in memory: every reading is in InfluxDB
anyway. The app only remembers the **start of the last window sent** in
`data/thingspeak.json` (`thingspeak.state_file`, not in git), so it survives a restart.

```
network OK      live MQTT: 12:00 12:01 ──────────────────────── 12:05 12:06 …
network down                    12:02 12:03 12:04 → E06, not sent, last sent = 12:01
network back                    REST bulk_update.json: 12:02 12:03 12:04 → last sent = 12:04
                                then live MQTT again from 12:05
```

1. A window is sent live over MQTT only if it directly follows the last window sent. Then
   it becomes the last window sent.
2. After a gap (no network, refused login, a crash or restart), new windows are not sent
   live. When the broker is reachable again, the missing complete windows are computed
   again in InfluxDB with the same 60 s buckets (`aggregateWindow`: mean of the values,
   max of the state) and sent with `POST /channels/<id>/bulk_update.json`:
   - up to 960 windows per request (free account), at least 15 s between requests
     (MQTT and REST updates share this limit),
   - each window with `created_at` = window end, the same time a live update arrives,
   - only HTTP 200 with `{"success": true}` counts: REST confirms the delivery, which MQTT
     with QoS 0 cannot. Then the last window sent moves on.
3. When the backlog has caught up, live MQTT sending goes on. So every window reaches the
   cloud once, in order, with unique timestamps.

- Windows with no data in InfluxDB (the app was not running) are skipped.
- Windows older than `thingspeak.backlog_max_hours` (168 h) are not sent.
- A failed bulk request is E06 and is retried at the next reading (after 15 s).
- With `--no-storage` there is no InfluxDB to read from: only live MQTT, gaps stay.

Log lines:

```
WARNING climate.cloud: ThingSpeak: not connected, average of 12:02 UTC, 6 readings: … not sent (the offline buffer sends it later)
INFO climate.cloud: ThingSpeak backlog: sent 3 windows over REST (12:02-12:04 UTC)
INFO climate.cloud: ThingSpeak: sent 12:05 UTC, 6 readings: …
```

To test: start the app, after 2 min cut the internet for a few minutes but keep the local
network, so SSH stays up: unplug the router's internet cable, or turn off mobile data on
the phone hotspot. The LCD turns yellow (E06); after the internet is back the channel gets
the missing minutes in one go.

## Free account limits

| Limit | Value | What it means here |
|---|---|---|
| Channel updates | **one per 15 s** (MQTT and REST together) | the app sends 60 s averages; the check script waits 16 s between its 2 entries |
| Messages | 3 million per year | 60 s averages ≈ 525 000 per year |
| Channels / fields | 4 channels, 8 fields each | 1 channel, 4 fields |
| Message size | 3000 bytes | |
| Alerts API emails | 2 per 30 min (then HTTP 429) | fallback only |
| Timestamps | must be unique | an existing entry cannot be overwritten |

## Security

- **TLS:** port 8883 encrypts the MQTT connection (port 1883 would send the credentials and
  the data in plain text). The client checks the broker's certificate.
- **Authentication and access control:** the MQTT device has its own credentials and may
  publish only to the channels authorized for it. The write API key works for one channel.
- **QoS:** ThingSpeak supports only QoS 0, so the broker confirms nothing. That is why a
  send is treated as successful only after a REST `200` (see the offline buffer).
- **Secrets:** all keys and passwords are in `.env`, which is never committed.

## Troubleshooting

| Problem | Fix |
|---|---|
| App stops at start with `missing TS_... in .env` | Fill in `.env` (step 4), or run without the cloud: `--no-cloud`. |
| `MQTT login refused: Bad user name or password` | Wrong `TS_MQTT_*`: copy them again from the credentials file. If it is lost, Devices > MQTT > the device > Regenerate password. |
| `MQTT: no answer` / `cannot connect` | No network, or port 8883 blocked by the network (some university / company Wi-Fi). |
| `broker closed the connection` after publish | The channel is not authorized for the device, or Publish is not allowed: Devices > MQTT > the device > Edit. |
| `REST update rejected: HTTP 200 '0'` | Another update in the last 15 s, or a wrong write API key. Wait 15 s and run again. |
| `REST update rejected: HTTP 400` / `401` | Wrong `TS_WRITE_API_KEY`: channel > API Keys. |
| `ThingSpeak backlog: bulk update rejected: HTTP 401` | Wrong `TS_WRITE_API_KEY`. Until it is fixed nothing is sent live either (the backlog must catch up first). |
| `ThingSpeak backlog: cannot read InfluxDB` | InfluxDB is down (see E05), the backlog waits for it. |
| Start sending from now, skip the backlog | Stop the app, delete `data/thingspeak.json`, start it again. |
