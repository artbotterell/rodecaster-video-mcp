"""MCP server for the RØDECaster Video Core over its OSC control port.

Env: RCV_HOST (required), RCV_PORT (default 10024). stdio transport only:
the Core has no auth, so this server opens no listener of its own.
"""
from __future__ import annotations

import os
import time
import xml.etree.ElementTree as ET

from mcp.server.mcpserver import MCPServer  # mcp 2.x
from mcp.server.mcpserver.exceptions import ToolError  # message reaches the client

from rcv import PORT, Client, snapshot

mcp = MCPServer("rodecaster-video")
core = Client(os.environ["RCV_HOST"], int(os.environ.get("RCV_PORT", PORT)))
# Second connection: the Core pushes a client's fader writes to the *other*
# clients but not back to the sender, and levels never appear in a dump.
observer = Client(core.host, core.port)

SCENES = "ABCDEFG"   # buttons 1-7
INPUT_BUTTON0 = 7    # inputs 1-6 are buttons 8-13


def _need() -> None:
    if not core.wait_connected(5):
        raise ToolError(f"not connected to Core at {core.host}:{core.port}: {core.last_error}")


def _show() -> ET.Element:
    """Fresh show-file XML (scene, input and channel names live only here)."""
    _need()
    seq = core.send("/show")
    args = core.wait_for("/show", lambda a: bool(a), seq, 5) or core.state.get("/show")
    if not args:
        raise ToolError("Core did not return the show file")
    return ET.fromstring(args[0])


def _channel(name: str) -> int:
    """Audio channel name → OSC index (XML index + 1)."""
    for i, v in enumerate(_show().find("AudioMixer/audiosources")):
        if v.findtext("enabled") == "true" and (v.findtext("name") or "").lower() == name.lower():
            return i + 1
    raise ToolError(f"no enabled audio channel named {name!r}; see list_audio_channels")


def _press(button: int, confirm_addr: str, want: list) -> str:
    _need()
    if core.state.get(confirm_addr) == want:
        return f"already {confirm_addr} = {want}"
    seq = core.send("/device/button", button, 1)
    core.send("/device/button", button, 0)
    got = core.wait_for(confirm_addr, lambda a: a == want, seq)
    return f"confirmed {confirm_addr} = {got}" if got else f"sent; no {confirm_addr} = {want} within 2 s (now {core.state.get(confirm_addr)})"


# -- read ---------------------------------------------------------------

@mcp.tool()
def status() -> dict:
    """Connection, program/preview source, recording state."""
    core.wait_connected(5)
    g = core.state.get
    return {
        "connected": core.connected, "host": core.host, "error": core.last_error or None,
        "program": g("/show/pgmcurrent"), "preview": g("/show/pvwcurrent"),
        "recording": g("/show/record"), "record_enabled": g("/show/recordEnabled"),
        "auto_switching": g("/auto_switching/enabled"),
        "disk": g("/diskStatus/1/disk"),
    }


@mcp.tool()
def get_state(prefix: str = "") -> dict:
    """Raw mirror of Core state: OSC address → last pushed args, filtered by address prefix.
    Fader levels appear only after they change; their absence does not mean 0."""
    _need()
    return {a: v for a, v in sorted(core.state.items()) if a.startswith(prefix) and a != "/show"}


@mcp.tool()
def list_scenes() -> list[dict]:
    """Scenes A-G with their names."""
    return [{"scene": SCENES[i], "name": s.get("name") or ""} for i, s in enumerate(_show().find("Scenes"))][:7]


@mcp.tool()
def list_inputs() -> list[dict]:
    """Video inputs 1-6 with their names."""
    return [{"input": i + 1, "name": v.findtext("name")} for i, v in enumerate(_show().find("VideoInputs"))]


@mcp.tool()
def list_audio_channels() -> list[dict]:
    """Enabled audio channels in mixer order, with the index used by set_fader/mute."""
    rows = [{"name": v.findtext("name"), "position": int(v.findtext("position") or 0), "index": i + 1}
            for i, v in enumerate(_show().find("AudioMixer/audiosources")) if v.findtext("enabled") == "true"]
    return sorted(rows, key=lambda r: r["position"])


# -- write --------------------------------------------------------------

@mcp.tool()
def switch_scene(scene: str) -> str:
    """Put scene A-G on program."""
    s = scene.strip().upper()
    if len(s) != 1 or s not in SCENES:
        raise ToolError("scene must be one letter A-G")
    n = SCENES.index(s) + 1
    return _press(n, "/show/pgmcurrent", ["scene", n])


@mcp.tool()
def switch_input(input: int) -> str:
    """Put video input 1-6 on program. Button route from the protocol doc; not yet confirmed on the Core."""
    if not 1 <= input <= 6:
        raise ToolError("input must be 1-6")
    return _press(INPUT_BUTTON0 + input, "/show/pgmcurrent", ["videoIn", input])


def _write_confirmed(addr: str, value) -> str:
    """Always send, then confirm from a fresh connection's state dump.

    The Core applies scene_mute and auto_switching writes without echoing them
    to the sender, so the mirror can't be trusted to skip or confirm a write.
    """
    _need()
    core.send(addr, value)
    time.sleep(0.3)
    got = snapshot(core.host, [addr], core.port).get(addr)
    if got is None:
        return f"sent {addr} = {value}; not in the Core's state dump, so unconfirmed"
    core.state[addr] = got  # keep the mirror honest
    ok = got == [value]
    return f"{'confirmed' if ok else 'MISMATCH:'} {addr} = {got}" + ("" if ok else f" (sent {value})")


@mcp.tool()
def set_fader(channel: str, level: float) -> str:
    """Set a channel's stream-mix fader, 0.0-1.0. Linked mixes (recording, monitor, ndi, ...) follow it."""
    if not 0.0 <= level <= 1.0:
        raise ToolError("level must be 0.0-1.0")
    addr = f"/submix/stream/{_channel(channel)}/level"
    if not observer.wait_connected(5):
        raise ToolError(f"observer connection not ready: {observer.last_error}")
    mark = observer.mark()
    core.send(addr, float(level))
    got = observer.wait_for(addr, lambda a: abs(a[0] - level) < 1e-3, mark, 2.0)
    return f"confirmed {addr} = {got}" if got else f"sent {addr} = {level}; no push seen within 2 s, so unconfirmed"


@mcp.tool()
def mute(channel: str, muted: bool) -> str:
    """Mute or unmute an audio channel on the Core's mixer (scene mute)."""
    return _write_confirmed(f"/audioSource/{_channel(channel)}/scene_mute", int(muted))


@mcp.tool()
def auto_switching(enabled: bool) -> str:
    """Turn automatic camera switching on or off."""
    return _write_confirmed("/auto_switching/enabled", int(enabled))


def _record(on: bool) -> str:
    _need()
    # Gate: the Core reports recordEnabled 0 with no storage attached, and the
    # RØDECaster App sends nothing for REC in that state (phase 0 capture).
    # A stop is always let through while the Core says it is recording.
    if core.state.get("/show/recordEnabled") != [1] and not (not on and core.state.get("/show/record") == [1]):
        raise ToolError(f"recording unavailable: /show/recordEnabled = {core.state.get('/show/recordEnabled')} (no storage attached?)")
    return _write_confirmed("/show/record", int(on))


@mcp.tool()
def start_recording() -> str:
    """Start recording. Refuses unless the Core reports recordEnabled = 1. Route not yet confirmed on the Core."""
    return _record(True)


@mcp.tool()
def stop_recording() -> str:
    """Stop recording. Allowed whenever the Core reports it is recording. Route not yet confirmed on the Core."""
    return _record(False)


if __name__ == "__main__":
    mcp.run()
