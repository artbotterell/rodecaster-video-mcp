"""OSC client for the RØDECaster Video Core (TCP 10024).

Protocol notes: https://github.com/miquelbaixas/rodecaster-video-linux (docs/PROTOCOL.md, MIT),
re-checked against a Core on firmware v1.4.04.1560 (see phase0/).

Frame = uint32 length, LITTLE-endian + OSC body, BIG-endian.
A zero-length frame is a heartbeat; the Core sends one ~1.1 s and drops clients that don't send back.
"""
from __future__ import annotations

import socket
import struct
import threading
import time
from typing import Callable

PORT = 10024
HEARTBEAT = struct.pack("<I", 0)


def _pad(n: int) -> int:
    return (4 - n % 4) % 4


def _s_enc(s: str) -> bytes:
    b = s.encode() + b"\0"
    return b + b"\0" * _pad(len(b))


def _s_dec(d: bytes, i: int) -> tuple[str, int]:
    e = d.index(b"\0", i)
    s = d[i:e].decode("utf-8", "replace")
    i = e + 1
    return s, i + _pad(i)


def encode(address: str, *args: int | float | str) -> bytes:
    """Full frame. Type tags come from Python types: int→i, float→f, str→s."""
    tags, body = ",", b""
    for a in args:
        if isinstance(a, bool) or isinstance(a, int):
            tags += "i"; body += struct.pack(">i", int(a))
        elif isinstance(a, float):
            tags += "f"; body += struct.pack(">f", a)
        elif isinstance(a, str):
            tags += "s"; body += _s_enc(a)
        else:
            raise TypeError(f"unsupported OSC arg {a!r}")
    msg = _s_enc(address) + _s_enc(tags) + body
    return struct.pack("<I", len(msg)) + msg


def decode(body: bytes) -> tuple[str, list]:
    """Message body (no length prefix) → (address, args)."""
    addr, i = _s_dec(body, 0)
    if i >= len(body):
        return addr, []
    tags, i = _s_dec(body, i)
    args: list = []
    for t in tags.lstrip(","):
        if t in "if":
            args.append(struct.unpack_from(">" + t, body, i)[0]); i += 4
        elif t == "s":
            s, i = _s_dec(body, i); args.append(s)
        elif t == "b":
            n = struct.unpack_from(">i", body, i)[0]; i += 4
            args.append(body[i:i + n]); i += n + _pad(n)
        elif t in "TF":
            args.append(t == "T")
        else:  # unknown tag: stop, later args would be misaligned
            args.append(f"<{t}>")
            break
    return addr, args


def snapshot(host: str, want: list[str], port: int = PORT, timeout: float = 5.0) -> dict[str, list]:
    """Return the Core's dumped values for `want`, read from fresh connections.

    The Core applies some writes (scene_mute, auto_switching) without echoing
    them to the client that sent them; a new connection's state dump shows them.
    The dump itself is sometimes incomplete (e.g. for ~2-3 s after auto switching
    is turned on), so missing addresses are retried on a new connection about
    once a second until `timeout`. Addresses never seen are left out.
    """
    got: dict[str, list] = {}
    end = time.monotonic() + timeout
    while len(got) < len(want) and time.monotonic() < end:
        _dump_once(host, port, want, got, min(end, time.monotonic() + 1.0))
    return got


def _dump_once(host: str, port: int, want: list[str], got: dict, end: float) -> None:
    with socket.create_connection((host, port), timeout=5) as sock:
        sock.settimeout(0.2)
        sock.sendall(HEARTBEAT + encode("/show"))  # some state (e.g. pgmcurrent) only comes with the /show reply
        buf = b""
        while time.monotonic() < end and len(got) < len(want):
            try:
                chunk = sock.recv(65536)
            except socket.timeout:
                continue
            if not chunk:
                break
            buf += chunk
            while len(buf) >= 4:
                n = struct.unpack_from("<I", buf)[0]
                if len(buf) < 4 + n:
                    break
                body, buf = buf[4:4 + n], buf[4 + n:]
                if n:
                    addr, args = decode(body)
                    if addr in want:
                        got[addr] = args


class Client:
    """Live connection plus a mirror of everything the Core has pushed.

    The Core dumps full state on connect and pushes every change after that,
    so nothing polls. `seq` counts messages so callers can wait for a reply
    that arrives *after* their write.
    """

    def __init__(self, host: str, port: int = PORT) -> None:
        self.host, self.port = host, port
        self.state: dict[str, list] = {}
        self.connected = False
        self.last_error = ""
        self._seq = 0
        self._last: dict[str, int] = {}  # address -> seq of its latest message
        self._cv = threading.Condition()
        self._sock: socket.socket | None = None
        self._send_lock = threading.Lock()
        threading.Thread(target=self._run, daemon=True).start()

    # -- public ----------------------------------------------------------

    def mark(self) -> int:
        """Current seq; pass to wait_for to wait for messages after this point."""
        with self._cv:
            return self._seq

    def send(self, address: str, *args) -> int:
        """Send one message; returns the seq to pass to wait_for."""
        seq = self.mark()
        self._write(encode(address, *args))
        return seq

    def wait_for(self, address: str, pred: Callable[[list], bool], after: int, timeout: float = 2.0) -> list | None:
        """Args of the first `address` message newer than `after` that satisfies pred, else None."""
        end = time.monotonic() + timeout
        with self._cv:
            while True:
                if self._last.get(address, -1) > after and pred(self.state[address]):
                    return self.state[address]
                left = end - time.monotonic()
                if left <= 0:
                    return None
                self._cv.wait(left)

    def wait_connected(self, timeout: float = 5.0) -> bool:
        """True once connected and the Core's state dump has arrived."""
        end = time.monotonic() + timeout
        with self._cv:
            while not self._ready() and time.monotonic() < end:
                self._cv.wait(end - time.monotonic())
            return self._ready()

    def _ready(self) -> bool:
        return self.connected and "/show/pgmcurrent" in self.state

    # -- internals -------------------------------------------------------

    def _write(self, data: bytes) -> None:
        with self._send_lock:
            if not self._sock:
                raise ConnectionError(f"not connected to {self.host}:{self.port} ({self.last_error})")
            self._sock.sendall(data)

    def _run(self) -> None:
        backoff = 1.0
        while True:
            try:
                sock = socket.create_connection((self.host, self.port), timeout=5)
                sock.settimeout(1.0)
                self._sock = sock
                with self._cv:
                    self.state.clear()  # the Core re-dumps everything on connect
                    self._last.clear()
                    self.connected = True
                    self._cv.notify_all()
                backoff = 1.0
                self._write(encode("/show"))  # show file XML; the rest of the state is pushed unasked
                self._read_loop(sock)
            except OSError as e:
                self.last_error = str(e)
            with self._cv:
                self.connected = False
            self._sock = None
            try:
                sock.close()
            except Exception:
                pass
            time.sleep(backoff)
            backoff = min(backoff * 2, 30.0)

    def _read_loop(self, sock: socket.socket) -> None:
        buf, last_hb = b"", time.monotonic()
        while True:
            if time.monotonic() - last_hb > 2.0:
                self._write(HEARTBEAT); last_hb = time.monotonic()
            try:
                chunk = sock.recv(65536)
            except socket.timeout:
                continue
            if not chunk:
                raise OSError("closed by Core")
            buf += chunk
            while len(buf) >= 4:
                n = struct.unpack_from("<I", buf)[0]
                if len(buf) < 4 + n:
                    break
                body, buf = buf[4:4 + n], buf[4 + n:]
                if n == 0:
                    continue  # heartbeat; ours go out on the timer above
                try:
                    addr, args = decode(body)
                except Exception:
                    continue
                with self._cv:
                    self._seq += 1
                    self.state[addr] = args
                    self._last[addr] = self._seq
                    self._cv.notify_all()
