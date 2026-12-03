# rodecaster-video-mcp

MCP server for the RØDECaster Video Core, over its unauthenticated OSC control port (TCP 10024).
Protocol notes: [miquelbaixas/rodecaster-video-linux docs/PROTOCOL.md](https://github.com/miquelbaixas/rodecaster-video-linux/blob/HEAD/docs/PROTOCOL.md) (MIT). Tested against a Core on firmware v1.4.04.1560. `phase0/probe.py` is the read-only probe used to dump a Core's state.

Register with Claude Code (replace the IP with your Core's address and the path with this checkout):

```bash
claude mcp add -s user rodecaster-video -e RCV_HOST=192.168.1.50 -- uv run --quiet --with 'mcp>=2.3,<3' python /path/to/rodecaster-video-mcp/server.py
```

Test the codec: `python3 test_rcv.py`

## Tool status on the Core

| Tool | Route | Status |
|---|---|---|
| status, get_state, list_scenes, list_inputs, list_audio_channels | pushed state + `/show` XML | verified read-only |
| switch_scene | `/device/button` 1-7 | verified on the Core (A→B→A, confirmed by `/show/pgmcurrent`) |
| switch_input | `/device/button` 8-13 | route matches the RØDECaster App (it sends the same presses). Core ignored both the App's and this server's presses for inputs 1 and 2 while they were NDI `disconnected` (button colour 13). Retest with a connected source |
| mute | `/audioSource/N/scene_mute` | verified on the Core (on/off, confirmed by fresh dump); Core-side mute, not synced to a Pro II |
| auto_switching | `/auto_switching/enabled` | verified on the Core (on/off ×2, confirmed by fresh dump) |
| set_fader | `/submix/stream/N/level` | verified on the Core (Scanner 0.5 → 0.0, confirmed by push to an observer connection); moves all six linked mixes for the channel |
| start_recording, stop_recording | `/show/record` | gated on `/show/recordEnabled = 1`; gate verified, route untested (no storage) |

The Core applies `scene_mute` and `auto_switching` writes without echoing them to the sender, and does not push them to other connected clients either (tested: an observer connection saw nothing within 3 s). Those tools confirm by reading a fresh connection's state dump, retrying for up to 5 s because the dump is sometimes incomplete (e.g. for 2-3 s after auto switching is turned on). Fader writes are the opposite: pushed to other clients, never in the dump, so `set_fader` confirms through an observer connection.
