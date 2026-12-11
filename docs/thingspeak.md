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
| `MQTT login refused: Bad user name or password` | Wrong `TS_MQTT_*`: copy them again from the credentials file. If it is lost, Devices > MQTT > the device > Regenerate password. |
| `MQTT: no answer` / `cannot connect` | No network, or port 8883 blocked by the network (some university / company Wi-Fi). |
| `broker closed the connection` after publish | The channel is not authorized for the device, or Publish is not allowed: Devices > MQTT > the device > Edit. |
| `REST update rejected: HTTP 200 '0'` | Another update in the last 15 s, or a wrong write API key. Wait 15 s and run again. |
| `REST update rejected: HTTP 400` / `401` | Wrong `TS_WRITE_API_KEY`: channel > API Keys. |
