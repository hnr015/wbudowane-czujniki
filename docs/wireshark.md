# MQTT with and without TLS: Wireshark analysis

The app sends to ThingSpeak over MQTT on port **8883 (TLS)**. This test shows what that
protects: the same MQTT session is captured on port **1883 (plain TCP)** and on 8883, and
the two captures are compared, in Wireshark and with a script.

Questions it answers:

- What can anyone on the network path (Wi-Fi, router, provider) read without TLS?
- What stays visible with TLS?
- What does TLS cost: bytes for the connection setup and for every message?

## Tools

| Script | What it does |
|---|---|
| [`scripts/mqtt_capture_demo.py`](../scripts/mqtt_capture_demo.py) `--port 1883\|8883 [--count 3]` | a fixed session: connect, wait 5 s, COUNT messages 16 s apart, wait 5 s, disconnect. The pauses split the capture into bursts. The messages only set the channel status (`status=Wireshark test port 1883 message 1/3`), no field values, so the charts stay clean. Each step is printed with its UTC time. |
| [`scripts/capture_mqtt.sh`](../scripts/capture_mqtt.sh) `1883\|8883 [COUNT]` | on the Pi: `tcpdump` on the interface of the default route (the MQTT port and DNS) while the demo runs, then the analysis. Files go to `captures/` (not in git). |
| [`scripts/analyze_capture.py`](../scripts/analyze_capture.py) `FILE... [--find TEXT]` | reads pcap / pcapng (Python standard library only, so it runs on the PC too): DNS names, plain MQTT decoded (CONNECT with the credentials, PUBLISH with topic and message), what TLS leaves readable (server name, version, cipher suite), the bursts with their size, and whether each MQTT credential and the topic from `.env` can be read. With several files, a comparison table. |

## 1. A separate MQTT device for the test

On port 1883 the MQTT password goes over the network in plain text. Use a device made
only for this test, not the app's:

1. ThingSpeak: Devices > **MQTT** > **Add a new device**, name `klimat-wireshark`.
2. Authorize the `Indoor climate` channel, **Publish** allowed. **Add Device**, download the
   credentials.
3. In `.env` on the Pi:

   ```
   TS_TEST_MQTT_CLIENT_ID=...
   TS_TEST_MQTT_USERNAME=...
   TS_TEST_MQTT_PASSWORD=...
   ```

The app keeps running with its own device: it is not interrupted (useful during the
long-run test), and its password never goes in plain text. Without a test device,
`--use-app-device` uses `TS_MQTT_*`: then stop the app first (one client ID cannot be
connected twice) and regenerate the device password afterwards.

## 2. Capture

On the Pi (`sudo apt install tcpdump` once):

```bash
./scripts/capture_mqtt.sh 1883
./scripts/capture_mqtt.sh 8883
.venv/bin/python scripts/analyze_capture.py captures/mqtt-1883-*.pcap captures/mqtt-8883-*.pcap
```

Each run takes about 45 s. Copy the files to the PC and open them in Wireshark:

```bash
scp <user>@klimat.local:wbudowane-czujniki/captures/*.pcap .   # on the PC
```

Alternative, everything on the PC: the repo with `.venv` and `.env` on the PC, Wireshark
capturing on the PC's network interface with the capture filter
`tcp port 1883 or tcp port 8883 or port 53`, and in a terminal
`python scripts/mqtt_capture_demo.py --port 1883` (then 8883). Save as pcapng.

The app's own TLS connection (if it runs) is also on port 8883: the analysis leaves out
connections that were not opened during the capture.

## 3. What to look at in Wireshark

| Display filter / menu | Port 1883 | Port 8883 |
|---|---|---|
| `mqtt.msgtype == 1` (CONNECT), MQ Telemetry Transport in the details | Client ID, **User Name, Password** readable | nothing: Wireshark sees only TLS |
| `mqtt.msgtype == 3` (PUBLISH) | **Topic** `channels/<id>/publish` (the channel ID) and the **message** | – |
| right click a packet > Follow > TCP Stream | the whole session as text, password included | random bytes |
| `tls.handshake.type == 1` (ClientHello) > Extension: server_name | – | **`mqtt3.thingspeak.com`** readable (SNI) |
| `tls.handshake.type == 2` (ServerHello) | – | the TLS version (supported_versions) and cipher suite |
| `tls.handshake.type == 11` (Certificate) | – | the broker's certificate, only with TLS 1.2 (TLS 1.3 encrypts it) |
| `tls.record.content_type == 23` (Application Data) | – | the encrypted MQTT packets: only their size and time |
| `dns` | the broker's name | the same: DNS is not encrypted |
| Statistics > Conversations > TCP | bytes of the session | bytes of the session, compare |
| Statistics > I/O Graphs | the bursts: connect, the messages, disconnect | the same pattern |

Screenshots for the report (blur the password): the 1883 CONNECT with the password, the
1883 Follow TCP Stream, the 8883 ClientHello with server_name, the 8883 Application Data,
the Conversations of both.

## 4. Expected results

**Without TLS (1883)** everything is readable: client ID, username, password, the channel
ID in the topic, every message. Anyone on the path can read the measurements, and with
the credentials publish false data to the channel as this device.

**With TLS (8883)** the credentials, topic and messages are encrypted, and the app checks
the broker's certificate (`CERT_REQUIRED` in [`src/cloud.py`](../src/cloud.py)), so nobody
can pose as the broker. Still visible:

- the broker's name (DNS query, SNI in the ClientHello) and IP address,
- the timing: one burst every 60 s gives away that a device sends averages every minute,
- the sizes: an encrypted message is the plain one plus a fixed overhead, so similar
  messages have similar sizes.

**Cost of TLS:**

- connection setup: the TLS handshake with the broker's certificate chain, a few kB
  instead of a few hundred bytes. The app keeps one connection open for days, so this
  is paid once (and after each reconnect),
- every message: 22 bytes more with TLS 1.3 (5 B record header, 1 B content type, 16 B
  authentication tag; 29 B with TLS 1.2 AES-GCM), on a PUBLISH of about 70–90 bytes,
- CPU: nothing measurable on the Pi 5 at one message a minute.

## 5. Results

From the comparison table of `analyze_capture.py` (bytes on the wire):

| Port | Frames | Bytes | Connect | Message | Disconnect | Password readable | Topic readable | TLS |
|---|---|---|---|---|---|---|---|---|
| 1883 | | | | | | | | – |
| 8883 | | | | | | | | |

Date, capture files, notes:

## 6. Clean up

- ThingSpeak: Devices > MQTT > `klimat-wireshark` > delete the device (its password went
  in plain text). Remove `TS_TEST_MQTT_*` from `.env`.
- `captures/mqtt-1883-*.pcap` contains that password: keep it only as long as needed.
- The test messages are status-only entries in the channel; they do not show on the
  charts.

Verified on a PC without ThingSpeak: the demo script ran against a local fake broker
(plain and TLS 1.3 with a self-signed certificate) through a recording proxy; the traffic
was written as pcap (Ethernet and Linux cooked), and converted to pcapng with tshark.
`analyze_capture.py` found the credentials, topic and messages in the 1883 capture and
none of them in the 8883 one, the SNI, TLS 1.3 and the cipher suite, a 22-byte overhead
per message; tshark decoded the same fields. A second TLS connection without a SYN (the
running app) is left out. `capture_mqtt.sh` was run with stubbed `sudo`, `ip` and
`tcpdump` (tcpdump stopped also when the script is interrupted).
