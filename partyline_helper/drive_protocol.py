"""Drive binary envelopes. The frozen helper is independent of the server package."""
import json
import struct

FRAME, AUDIO = 1, 2
MAX_AUDIO = 25 * 1024 * 1024
HEADER = struct.Struct(">BI")


def validate(kind, meta, length):
    if (kind not in (FRAME, AUDIO) or not isinstance(meta, dict)
            or not isinstance(meta.get("session_id"), str)):
        raise ValueError("Invalid drive envelope")
    if kind == FRAME:
        if not 0 < length <= 4 * 1024 * 1024:
            raise ValueError("Invalid frame length")
        if not all(isinstance(meta.get(key), int) for key in (
                "seq", "width", "height", "monitor_width", "monitor_height", "monitor_left", "monitor_top")):
            raise ValueError("Invalid frame metadata")
        if (meta["seq"] < 0 or min(meta["monitor_width"], meta["monitor_height"]) < 1
                or not all(0 < meta[k] <= 16384 for k in ("width", "height"))
                or not isinstance(meta.get("ts"), (float, int))):
            raise ValueError("Invalid frame bounds")
    elif (length > MAX_AUDIO or meta.get("format") not in ("wav", "pcm16")
          or not isinstance(meta.get("final"), bool) or meta.get("channels") not in (1, 2)
          or not isinstance(meta.get("sample_rate"), int) or not 8000 <= meta["sample_rate"] <= 192000
          or any(key in meta and not isinstance(meta[key], bool)
                 for key in ("cancel", "stream", "hands_free", "stop_listening"))):
        raise ValueError("Invalid audio packet")


def encode_binary(kind, meta, data):
    validate(kind, meta, len(data))
    header = json.dumps(meta, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
    if len(header) > 8192:
        raise ValueError("Oversized drive metadata")
    return HEADER.pack(kind, len(header)) + header + data


def decode_binary(packet):
    if len(packet) < HEADER.size:
        raise ValueError("Truncated drive envelope")
    kind, length = HEADER.unpack_from(packet)
    offset = HEADER.size + length
    if length > 8192 or offset > len(packet):
        raise ValueError("Invalid drive metadata size")
    meta = json.loads(packet[HEADER.size:offset].decode())
    validate(kind, meta, len(packet) - offset)
    return kind, meta, packet[offset:]
