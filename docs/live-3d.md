# Live 3D (UDP positions)

`fft_stream` can pan a live stream in real time. Positions arrive as UDP
datagrams on loopback; no recompilation or scene file is needed.

## Enable

- GUI: **Сцена → Live 3D (UDP)**, port `9000` (default).
- CLI:
  ```bash
  pw-record --target gpu_reverb --properties 'stream.capture.sink=true' ... \
    | ./fft_stream medium_room.wav --channels 2 --pos-udp 9000 \
    | pw-play --target <real-sink> ...
  ```

## Coordinates

```
x y z [occlusion]
```

- `x` — right (+) / left (−), metres
- `y` — front (+) / back (−), metres
- `z` — up (+) / down (−), metres
- `occlusion` — optional 0..1; 1 = heavy obstruction (−~7 dB)
- listener at `(0,0,0)`, looking toward `+y`

```bash
printf '1 2 0 0\n' | nc -u -w0 127.0.0.1 9000   # right/front
printf -- '-1 1 0 0.6\n' | nc -u -w0 127.0.0.1 9000
```

The engine uses equal-power panning, distance attenuation and the occlusion
gain. It is intentionally light; per-ear HRTF convolution is still the offline
`scene3d.py` path (CPU/GPU), because moving HRTF filters need a different
partitioned-convolution design.

MCP: `gpu_position` with `x/y/z/occlusion/port` sends the same datagram, so an
agent can move a source while audio is running.

## Safety

Live 3D is only applied when the sink capture is verified as `gpu_reverb`.
If the sink disappears or capture falls back to the system output, the GUI
stops the pipeline (`err_capture`) instead of creating a feedback loop.
