#!/usr/bin/env python3
"""Analyse MQTT captures (pcap / pcapng) from scripts/capture_mqtt.sh, e.g. 1883 vs 8883.

    python scripts/analyze_capture.py captures/mqtt-1883-*.pcap captures/mqtt-8883-*.pcap
    python scripts/analyze_capture.py capture.pcapng --find "my text"

Python standard library only, so it also runs on a PC next to Wireshark. For each file:

- DNS queries (the broker's name is visible with TLS too),
- every TCP connection: plain MQTT is decoded (CONNECT with client ID, username and
  password, PUBLISH with topic and message); TLS shows what stays readable (the
  server name in the ClientHello, the version and cipher suite) and the sizes of
  the encrypted records,
- bursts: the frames split by pauses, i.e. connection setup, one burst per message,
  disconnect, with their size on the wire,
- secrets: is each MQTT credential and the topic from .env readable in the capture?

With several files, a comparison table at the end.
"""

import argparse
import os
import statistics
import struct
from dataclasses import dataclass, field
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
MQTT_PORTS = (1883, 8883)
TLS_VERSIONS = {0x0301: "TLS 1.0", 0x0302: "TLS 1.1", 0x0303: "TLS 1.2", 0x0304: "TLS 1.3"}
CIPHERS = {
    0x1301: "TLS_AES_128_GCM_SHA256", 0x1302: "TLS_AES_256_GCM_SHA384",
    0x1303: "TLS_CHACHA20_POLY1305_SHA256",
    0xC02B: "ECDHE-ECDSA-AES128-GCM-SHA256", 0xC02C: "ECDHE-ECDSA-AES256-GCM-SHA384",
    0xC02F: "ECDHE-RSA-AES128-GCM-SHA256", 0xC030: "ECDHE-RSA-AES256-GCM-SHA384",
    0xCCA8: "ECDHE-RSA-CHACHA20-POLY1305", 0xCCA9: "ECDHE-ECDSA-CHACHA20-POLY1305",
}
TLS_CONTENT = {20: "ChangeCipherSpec", 21: "Alert", 22: "Handshake", 23: "ApplicationData"}
MQTT_TYPES = {1: "CONNECT", 2: "CONNACK", 3: "PUBLISH", 4: "PUBACK", 8: "SUBSCRIBE", 9: "SUBACK",
              12: "PINGREQ", 13: "PINGRESP", 14: "DISCONNECT"}
FIN, SYN, RST = 0x01, 0x02, 0x04
SECRET_KEYS = ("TS_TEST_MQTT_PASSWORD", "TS_TEST_MQTT_USERNAME", "TS_TEST_MQTT_CLIENT_ID",
               "TS_MQTT_PASSWORD", "TS_MQTT_USERNAME", "TS_MQTT_CLIENT_ID")


@dataclass
class Packet:
    time: float
    length: int          # bytes on the wire (original frame length)
    src: str
    dst: str
    proto: str           # "tcp" / "udp"
    sport: int
    dport: int
    flags: int = 0
    seq: int = 0
    payload: bytes = b""


# --- reading pcap / pcapng ---------------------------------------------------------------

def read_frames(path: Path):
    """Yields (time, original length, link type, frame bytes)."""
    data = path.read_bytes()
    if len(data) < 24:
        raise ValueError("file too short")
    magic = data[:4]
    if magic == b"\x0a\x0d\x0d\x0a":
        yield from read_pcapng(data)
        return
    for endian in "<>":
        number = struct.unpack(endian + "I", magic)[0]
        if number in (0xA1B2C3D4, 0xA1B23C4D):
            break
    else:
        raise ValueError("not a pcap or pcapng file")
    scale = 1e-6 if number == 0xA1B2C3D4 else 1e-9
    link = struct.unpack(endian + "I", data[20:24])[0] & 0xFFFF
    pos = 24
    while pos + 16 <= len(data):
        sec, frac, incl, orig = struct.unpack(endian + "IIII", data[pos:pos + 16])
        pos += 16
        yield sec + frac * scale, orig, link, data[pos:pos + incl]
        pos += incl


def read_pcapng(data: bytes):
    pos, endian, interfaces = 0, "<", []
    while pos + 12 <= len(data):
        btype = struct.unpack(endian + "I", data[pos:pos + 4])[0]
        if btype == 0x0A0D0D0A:  # section header: byte order
            endian = "<" if data[pos + 8:pos + 12] == b"\x4d\x3c\x2b\x1a" else ">"
            interfaces = []
        blen = struct.unpack(endian + "I", data[pos + 4:pos + 8])[0]
        if blen < 12:
            break
        body = data[pos + 8:pos + blen - 4]
        if btype == 1:  # interface description: link type, timestamp resolution
            link = struct.unpack(endian + "H", body[:2])[0]
            resolution = 1e-6
            opt = 8
            while opt + 4 <= len(body):
                code, olen = struct.unpack(endian + "HH", body[opt:opt + 4])
                if code == 0:
                    break
                if code == 9 and olen >= 1:
                    value = body[opt + 4]
                    resolution = 2.0 ** -(value & 0x7F) if value & 0x80 else 10.0 ** -value
                opt += 4 + (olen + 3) // 4 * 4
            interfaces.append((link, resolution))
        elif btype == 6 and interfaces:  # enhanced packet
            iface, high, low, incl, orig = struct.unpack(endian + "IIIII", body[:20])
            link, resolution = interfaces[iface]
            yield ((high << 32) | low) * resolution, orig, link, body[20:20 + incl]
        elif btype == 3 and interfaces:  # simple packet: no time
            orig = struct.unpack(endian + "I", body[:4])[0]
            yield 0.0, orig, interfaces[0][0], body[4:4 + min(orig, len(body) - 4)]
        pos += blen


def ip_of(link: int, frame: bytes) -> bytes | None:
    """The IP packet inside a frame of the given link type."""
    if link == 1:  # Ethernet
        pos, ethertype = 14, struct.unpack(">H", frame[12:14])[0]
        while ethertype in (0x8100, 0x88A8):  # VLAN tags
            ethertype = struct.unpack(">H", frame[pos + 2:pos + 4])[0]
            pos += 4
        return frame[pos:] if ethertype in (0x0800, 0x86DD) else None
    if link == 113:  # Linux cooked (tcpdump -i any)
        return frame[16:] if frame[14:16] in (b"\x08\x00", b"\x86\xdd") else None
    if link == 276:  # Linux cooked v2
        return frame[20:] if frame[0:2] in (b"\x08\x00", b"\x86\xdd") else None
    if link == 0:  # BSD loopback (Npcap loopback on Windows)
        return frame[4:]
    if link in (101, 228, 229, 12):  # raw IP
        return frame
    return None


def parse_packet(time: float, length: int, link: int, frame: bytes) -> Packet | None:
    ip = ip_of(link, frame)
    if not ip:
        return None
    version = ip[0] >> 4
    if version == 4:
        ihl = (ip[0] & 0x0F) * 4
        total = struct.unpack(">H", ip[2:4])[0]
        proto, src, dst = ip[9], ".".join(map(str, ip[12:16])), ".".join(map(str, ip[16:20]))
        body = ip[ihl:total]  # total length: drops Ethernet padding
    elif version == 6:
        proto = ip[6]
        src, dst = ipv6(ip[8:24]), ipv6(ip[24:40])
        body = ip[40:40 + struct.unpack(">H", ip[4:6])[0]]
    else:
        return None
    if proto == 6 and len(body) >= 20:
        sport, dport, seq = struct.unpack(">HHI", body[:8])
        offset = (body[12] >> 4) * 4
        return Packet(time, length, src, dst, "tcp", sport, dport, body[13], seq, body[offset:])
    if proto == 17 and len(body) >= 8:
        sport, dport = struct.unpack(">HH", body[:4])
        return Packet(time, length, src, dst, "udp", sport, dport, payload=body[8:])
    return None


def ipv6(raw: bytes) -> str:
    return ":".join(f"{struct.unpack('>H', raw[i:i + 2])[0]:x}" for i in range(0, 16, 2))


# --- protocols ---------------------------------------------------------------------------

def dns_names(payload: bytes) -> tuple[bool, list[str]]:
    """(is a response, question names) of a DNS message."""
    if len(payload) < 12:
        return False, []
    flags, questions = struct.unpack(">H", payload[2:4])[0], struct.unpack(">H", payload[4:6])[0]
    names, pos = [], 12
    for _ in range(questions):
        labels = []
        while pos < len(payload) and payload[pos]:
            if payload[pos] & 0xC0:  # compression pointer, not in questions normally
                pos += 1
                break
            labels.append(payload[pos + 1:pos + 1 + payload[pos]].decode("ascii", "replace"))
            pos += 1 + payload[pos]
        pos += 5  # end byte, type, class
        names.append(".".join(labels))
    return bool(flags & 0x8000), names


def mqtt_packets(stream: bytes) -> list[dict]:
    """MQTT control packets in one direction of a plain TCP stream."""
    packets, pos = [], 0
    while pos + 2 <= len(stream):
        first = stream[pos]
        length, multiplier, i = 0, 1, pos + 1
        while i < len(stream):
            length += (stream[i] & 0x7F) * multiplier
            multiplier *= 128
            i += 1
            if not stream[i - 1] & 0x80:
                break
        body = stream[i:i + length]
        if len(body) < length or first >> 4 not in MQTT_TYPES:
            break  # not MQTT, or cut off
        packet = {"type": MQTT_TYPES[first >> 4], "size": i - pos + length}
        try:
            if first >> 4 == 1:
                packet.update(mqtt_connect(body))
            elif first >> 4 == 2 and len(body) >= 2:
                packet["return code"] = body[1]
            elif first >> 4 == 3:
                topic_len = struct.unpack(">H", body[:2])[0]
                packet["topic"] = body[2:2 + topic_len].decode("utf-8", "replace")
                start = 2 + topic_len + (2 if (first >> 1) & 3 else 0)
                packet["message"] = body[start:].decode("utf-8", "replace")
        except (struct.error, IndexError):
            pass
        packets.append(packet)
        pos = i + length
    return packets


def mqtt_connect(body: bytes) -> dict:
    def string(pos):
        n = struct.unpack(">H", body[pos:pos + 2])[0]
        return body[pos + 2:pos + 2 + n].decode("utf-8", "replace"), pos + 2 + n

    protocol, pos = string(0)
    level, flags = body[pos], body[pos + 1]
    keepalive = struct.unpack(">H", body[pos + 2:pos + 4])[0]
    info = {"protocol": f"{protocol} level {level}", "keepalive": keepalive}
    info["client ID"], pos = string(pos + 4)
    if flags & 0x04:  # will topic + message
        _, pos = string(pos)
        _, pos = string(pos)
    if flags & 0x80:
        info["username"], pos = string(pos)
    if flags & 0x40:
        info["password"], pos = string(pos)
    return info


def tls_records(stream: bytes) -> list[tuple[int, int, bytes]]:
    """(content type, length, fragment) of the TLS records in one direction."""
    records, pos = [], 0
    while pos + 5 <= len(stream) and stream[pos] in TLS_CONTENT and stream[pos + 1] == 3:
        length = struct.unpack(">H", stream[pos + 3:pos + 5])[0]
        records.append((stream[pos], length, stream[pos + 5:pos + 5 + length]))
        pos += 5 + length
    return records


def tls_hello(fragment: bytes) -> dict:
    """Readable fields of a ClientHello / ServerHello (the first handshake message)."""
    info = {}
    try:
        kind = fragment[0]
        pos = 4 + 2 + 32  # type, length, version, random
        pos += 1 + fragment[pos]  # session id
        if kind == 1:  # ClientHello
            pos += 2 + struct.unpack(">H", fragment[pos:pos + 2])[0]  # cipher suites
            pos += 1 + fragment[pos]  # compression
        elif kind == 2:  # ServerHello
            suite = struct.unpack(">H", fragment[pos:pos + 2])[0]
            info["cipher"] = CIPHERS.get(suite, f"0x{suite:04x}")
            info["version"] = TLS_VERSIONS.get(struct.unpack(">H", fragment[4:6])[0], "?")
            pos += 3
        else:
            return info
        end = pos + 2 + struct.unpack(">H", fragment[pos:pos + 2])[0]
        pos += 2
        while pos + 4 <= end:
            ext, elen = struct.unpack(">HH", fragment[pos:pos + 4])
            data = fragment[pos + 4:pos + 4 + elen]
            if ext == 0 and kind == 1:  # server_name
                info["server name"] = data[5:5 + struct.unpack(">H", data[3:5])[0]].decode("ascii", "replace")
            elif ext == 43 and kind == 2:  # supported_versions: the chosen one
                info["version"] = TLS_VERSIONS.get(struct.unpack(">H", data[:2])[0], "?")
            elif ext == 43 and kind == 1:
                info["offered"] = ", ".join(TLS_VERSIONS.get(struct.unpack(">H", data[i:i + 2])[0], "?")
                                            for i in range(1, 1 + data[0], 2))
            pos += 4 + elen
    except (IndexError, struct.error):
        pass
    return info


# --- TCP connections ---------------------------------------------------------------------

@dataclass
class Connection:
    client: tuple[str, int]
    server: tuple[str, int]
    packets: list[Packet] = field(default_factory=list)

    @property
    def opened_here(self) -> bool:
        return any(p.flags & SYN for p in self.packets)

    def stream(self, from_client: bool) -> tuple[bytes, bool]:
        """Reassembled payload in one direction, and whether data is missing."""
        segments = [p for p in self.packets
                    if ((p.src, p.sport) == self.client) == from_client and (p.payload or p.flags & SYN)]
        if not segments:
            return b"", False
        syn = next((p for p in segments if p.flags & SYN), None)
        base = (syn.seq + 1) if syn else min(p.seq for p in segments if p.payload)
        data, expected, missing = bytearray(), 0, False
        for p in sorted((p for p in segments if p.payload), key=lambda p: (p.seq - base) % 2 ** 32):
            offset = (p.seq - base) % 2 ** 32
            if offset + len(p.payload) <= expected:
                continue  # retransmission
            if offset > expected:
                missing = True  # a segment was not captured
                expected = offset
            data += p.payload[expected - offset:]
            expected = offset + len(p.payload)
        return bytes(data), missing


def connections(packets: list[Packet]) -> list[Connection]:
    found: dict[tuple, Connection] = {}
    for p in packets:
        if p.proto != "tcp":
            continue
        a, b = (p.src, p.sport), (p.dst, p.dport)
        if p.dport in MQTT_PORTS or (p.sport not in MQTT_PORTS and p.dport < p.sport):
            client, server = a, b
        else:
            client, server = b, a
        key = (client, server)
        found.setdefault(key, Connection(client, server)).packets.append(p)
    return list(found.values())


def bursts(packets: list[Packet], gap: float) -> list[list[Packet]]:
    groups: list[list[Packet]] = []
    for p in sorted(packets, key=lambda p: p.time):
        if groups and p.time - groups[-1][-1].time <= gap:
            groups[-1].append(p)
        else:
            groups.append([p])
    return groups


def burst_label(group: list[Packet]) -> str:
    labels = []
    if any(p.proto == "udp" for p in group):
        labels.append("DNS")
    if any(p.flags & SYN for p in group):
        labels.append("connect")
    if any(p.flags & (FIN | RST) for p in group):
        labels.append("disconnect")
    return " + ".join(labels) or "message"


# --- report ------------------------------------------------------------------------------

def secrets_from_env() -> dict[str, str]:
    values = {}
    env_file = REPO / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            key, _, value = line.partition("=")
            values[key.strip()] = value.strip().strip('"').strip("'")
    values.update({k: v for k, v in os.environ.items() if k.startswith("TS_")})
    found = {key: values[key] for key in SECRET_KEYS if values.get(key)}
    if values.get("TS_CHANNEL_ID"):
        found["topic"] = f"channels/{values['TS_CHANNEL_ID']}/publish"
    return found


def mask(name: str, value: str) -> str:
    if "PASSWORD" in name.upper():
        return value[:3] + "…" if len(value) > 3 else "…"
    return value


def analyse(path: Path, gap: float, finds: list[str]) -> dict:
    packets = []
    for frame in read_frames(path):
        packet = parse_packet(*frame)
        if packet is not None:
            packets.append(packet)
    if not packets:
        print(f"== {path.name}: no IP packets")
        return {"file": path.name}
    start = min(p.time for p in packets)
    print(f"== {path.name}: {len(packets)} frames, {sum(p.length for p in packets)} bytes, "
          f"{max(p.time for p in packets) - start:.1f} s")
    summary = {"file": path.name}

    dns = [p for p in packets if p.proto == "udp" and 53 in (p.sport, p.dport)]
    queried = sorted({name for p in dns for name in dns_names(p.payload)[1] if not dns_names(p.payload)[0]})
    if queried:
        print(f"DNS queries (readable with or without TLS): {', '.join(queried)}")

    conns = connections(packets)
    main = [c for c in conns if c.opened_here] or conns
    others = [c for c in conns if c not in main]
    readable = b""
    for conn in main:
        port = conn.server[1]
        summary.setdefault("port", port)
        up, up_missing = conn.stream(True)
        down, down_missing = conn.stream(False)
        readable += up + down
        print(f"\nTCP {conn.client[0]}:{conn.client[1]} -> {conn.server[0]}:{port}, "
              f"{len(conn.packets)} frames" + (" (some data not captured)" if up_missing or down_missing else ""))
        if up[:1] == b"\x16":
            records_up, records_down = tls_records(up), tls_records(down)
            hello = tls_hello(records_up[0][2]) if records_up else {}
            server = next((tls_hello(r[2]) for r in records_down if r[0] == 22), {})
            summary["tls"] = f"{server.get('version', '?')}, {server.get('cipher', '?')}"
            print(f"  TLS: {summary['tls']}")
            print(f"  readable in the ClientHello: server name {hello.get('server name', '-')!r}, "
                  f"offered {hello.get('offered', 'TLS 1.2')}")
            for name, records in (("client -> server", records_up), ("server -> client", records_down)):
                kinds = ", ".join(f"{TLS_CONTENT[t]} {n}" for t, n in records_summary(records))
                print(f"  {name}: {len(records)} records ({kinds})")
            app = [n for t, n, _ in records_up if t == 23]
            if app:
                print(f"  client ApplicationData record sizes (encrypted MQTT, sizes only): "
                      f"{', '.join(map(str, app))} bytes")
            if server.get("version") == "TLS 1.2":
                print("  TLS 1.2: the server certificate is sent unencrypted (Wireshark: tls.handshake.certificate)")
        else:
            summary["tls"] = "none"
            for name, stream in (("client -> server", up), ("server -> client", down)):
                for packet in mqtt_packets(stream):
                    details = ", ".join(f"{k} {mask(k, v)!r}" if isinstance(v, str) else f"{k} {v}"
                                        for k, v in packet.items() if k not in ("type", "size"))
                    print(f"  {name}: MQTT {packet['type']} ({packet['size']} bytes)"
                          + (f": {details}" if details else ""))

    groups = bursts([p for c in main for p in c.packets] + dns, gap)
    print(f"\nBursts (split at pauses over {gap:g} s):")
    connect = message = disconnect = None
    messages = []
    for group in groups:
        label = burst_label(group)
        size = sum(p.length for p in group)
        print(f"  +{group[0].time - start:7.2f} s  {label:<20} {len(group):3d} frames {size:6d} bytes")
        if "connect" in label.split(" + ") and connect is None:
            connect = size
        elif "disconnect" in label:
            disconnect = size
        elif label == "message":
            messages.append(size)
    if messages:
        message = statistics.fmean(messages)
    summary.update(connect=connect, message=message, disconnect=disconnect,
                   frames=sum(len(g) for g in groups), bytes=sum(p.length for g in groups for p in g))
    if others:
        print(f"Other connections (e.g. the running app), left out: "
              f"{', '.join(f'{c.client[0]}:{c.client[1]}->{c.server[1]} ({len(c.packets)} frames)' for c in others)}")

    print("\nReadable in the capture:")
    secrets = secrets_from_env()
    secrets.update({f"--find {i + 1}": text for i, text in enumerate(finds)})
    if not secrets:
        print("  no .env values to look for (run it where .env is, or use --find)")
    for name, value in secrets.items():
        hit = value.encode() in readable
        print(f"  {name} {mask(name, value)!r}: {'FOUND in plain text' if hit else 'not found'}")
        if "PASSWORD" in name:
            summary["password"] = summary.get("password") or hit
        if name == "topic":
            summary["topic"] = hit
    print()
    return summary


def records_summary(records):
    counts: dict[int, int] = {}
    for kind, _, _ in records:
        counts[kind] = counts.get(kind, 0) + 1
    return sorted(counts.items())


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("files", nargs="+", type=Path, help="pcap / pcapng files")
    parser.add_argument("--gap", type=float, default=2, help="pause that splits bursts, s (default 2)")
    parser.add_argument("--find", action="append", default=[], help="also look for this text (repeatable)")
    args = parser.parse_args()

    summaries = []
    for path in args.files:
        try:
            summaries.append(analyse(path, args.gap, args.find))
        except (OSError, ValueError) as exc:
            print(f"== {path}: cannot read: {exc}\n")
    if len(summaries) > 1:
        def cell(value, fmt="{:.0f}"):
            if value is None:
                return "-"
            if isinstance(value, bool):
                return "YES" if value else "no"
            return fmt.format(value) if isinstance(value, (int, float)) else str(value)

        print("Comparison (bytes on the wire)")
        print(f"{'file':<36} {'port':>5} {'frames':>6} {'bytes':>7} {'connect':>8} {'message':>8} "
              f"{'disconn.':>8}  {'password':<9} {'topic':<6} TLS")
        for s in summaries:
            print(f"{s['file'][:36]:<36} {cell(s.get('port')):>5} {cell(s.get('frames')):>6} "
                  f"{cell(s.get('bytes')):>7} {cell(s.get('connect')):>8} {cell(s.get('message')):>8} "
                  f"{cell(s.get('disconnect')):>8}  {cell(s.get('password')):<9} {cell(s.get('topic')):<6} "
                  f"{s.get('tls', '-')}")


if __name__ == "__main__":
    main()
