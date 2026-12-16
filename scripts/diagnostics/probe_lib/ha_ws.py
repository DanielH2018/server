"""The minimal stdlib WebSocket client `ha.ha_trace` reads automation traces through.

Frames only: one masked client text frame out, one unmasked server text frame in, and a reader
that buffers a socket across `recv()` boundaries. A client text frame MUST be masked (RFC 6455);
this assumes one JSON message per unfragmented frame.
"""

import json
import os
import socket
import struct
from collections.abc import Callable

from diagnostics.probe_lib import core
from lib.json_types import JsonObject, as_object


def encode_frame(payload: str) -> bytes:
    """A single masked client text frame (FIN=1, opcode=0x1)."""
    data = payload.encode()
    n = len(data)
    header = bytearray([0x81])
    if n < 126:
        header.append(0x80 | n)
    elif n < 65536:
        header.append(0x80 | 126)
        header += struct.pack(">H", n)
    else:
        header.append(0x80 | 127)
        header += struct.pack(">Q", n)
    mask = os.urandom(4)
    header += mask
    return bytes(header) + bytes(b ^ mask[i % 4] for i, b in enumerate(data))


def read_frame(recv_exact: Callable[[int], bytes]) -> str:
    """Decode one unmasked server text frame, reading exact byte counts via recv_exact(n)->bytes."""
    recv_exact(1)  # b0: FIN+opcode (text, unfragmented — not inspected)
    length = recv_exact(1)[0] & 0x7F
    if length == 126:
        length = struct.unpack(">H", recv_exact(2))[0]
    elif length == 127:
        length = struct.unpack(">Q", recv_exact(8))[0]
    return recv_exact(length).decode()


def recv_exact_from(sock: socket.socket) -> Callable[[int], bytes]:
    """Return a recv_exact(n)->bytes reader over a socket, buffering across recv() boundaries."""
    buf = bytearray()

    def recv_exact(n: int) -> bytes:
        """Read and return exactly `n` bytes from `sock`, buffering across recv() calls."""
        while len(buf) < n:
            chunk = sock.recv(4096)
            if not chunk:
                raise core.Unreadable("HA websocket closed unexpectedly")
            buf.extend(chunk)
        out = bytes(buf[:n])
        del buf[:n]
        return out

    return recv_exact


def send_json(sock: socket.socket, msg: JsonObject) -> None:
    """Send `msg` as one text frame."""
    sock.sendall(encode_frame(json.dumps(msg)))


def recv_json(recv_exact: Callable[[int], bytes]) -> JsonObject:
    """Read one text frame and parse it as a JSON object."""
    return as_object(json.loads(read_frame(recv_exact)), "websocket message")
