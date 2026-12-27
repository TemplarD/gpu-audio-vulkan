# gpu-audio-vulkan

GPU audio DSP on plain **Vulkan compute** — no OpenCL, no vendor SDK, no proprietary
drivers. FIR convolution, FFT convolution reverb (offline WAV and streaming), and a
simple 3D scene mixer.

Built for Linux + Mesa/RADV, but the code only uses core Vulkan 1.1 features, so it
runs on any Vulkan-capable GPU (AMD, NVIDIA, Intel, even llvmpipe — slowly).

## Features

| Tool | What it does |
|---|---|
| `vk_fir` | Direct FIR benchmark: throughput, GFLOPS, realtime stream count |
| `fft_conv` | WAV→WAV convolution reverb: mono/stereo, any IR length, FFT-based |
| `fft_stream` | Streaming stereo convolution + EQ/width/echo/limiter: raw f32le stdin → stdout |
| `fft_live` | Native ALSA capture → GPU reverb → ALSA playback (dlopen, no dev headers) |
| `scene3d.py` | 3D scene: IR/HRTF, distance, pan, ITD, occlusion, HRTF interpolation |
| `events3d.py` | Event timeline: per-event time/position/gain/IR → spatial mix |
| `scene_viz.py` | Top-down SVG map of a scene: distances, azimuths, gains, ITD |
| `gen_ambience.py` | Procedural streamer beds: highway, forest, bog, underwater, rain |
| `ambience_stream.py` | Endless generative ambience (raw f32) for live playback |
| `multibus.py` | Several simultaneous outputs, each with its own IR/effects |
| `mcp_server.py` | MCP server: full app control (20 tools) |
| `gui.py` | GTK3 panel (RU/EN, dark neon UI): IR presets, effects, scenes, meters, help |

The FFT engine uses uniform partitioned convolution (frequency-domain delay line,
FFT size 1024, block 512) with overlap-add.

## Requirements

- Vulkan 1.1 loader + headers (`libvulkan-dev` / `vulkan-headers`)
- A C compiler and `make`
- `glslc` (from shaderc) or `glslangValidator` to build the shaders
- Python 3 + numpy for the test scripts

## Build

```bash
make            # builds vk_fir, fft_conv, fft_stream and all .spv shaders
make test       # runs the four validation scripts (needs numpy)
```

## Usage

### FIR benchmark

```bash
./vk_fir 512 1048576 20      # taps samples iterations
```

### Offline convolution reverb

```bash
./fft_conv input.wav impulse.wav output.wav
```

Input may be mono or stereo; the IR may be mono (applied to both channels) or
stereo. Different sample rates are handled by linear IR resampling.

### Streaming (real-time capable)

`fft_stream` reads raw interleaved float32 from stdin and writes raw float32 to
stdout. Latency is one block (512 samples ≈ 10.7 ms at 48 kHz) plus GPU time.

```bash
# file → reverb → file (mono)
ffmpeg -i in.wav -f f32le -ac 1 -ar 48000 - | \
  ./fft_stream impulse.wav > out.f32le
ffmpeg -f f32le -ac 1 -ar 48000 -i out.f32le out.wav

# stereo + effects
pw-record --channels 2 --format f32 - | \
  ./fft_stream impulse.wav --channels 2 --mix 0.35 --gain 1.0 \
    --lowcut 80 --highcut 12000 --width 1.2 \
    --delay 120 --feedback 0.3 --limit | \
  pw-play --channels 2 --format f32 -
```

Effect flags: `--lowcut HZ`, `--highcut HZ`, `--width 0..2`, `--delay MS`,
`--feedback 0..0.9`, `--limit` (soft limiter), `--pingpong`.

### 3D scene

```json
{
  "output": "scene_out.wav",
  "listener": [0.0, 0.0],
  "walls": [[-1.0, 1.0, 1.0, 1.0]],
  "sources": [
    {"input": "voice.wav", "ir": "room.wav", "pos": [-3.0, 1.0]},
    {"input": "rain.wav",  "ir_l": "hrtf_l.wav", "ir_r": "hrtf_r.wav", "pos": [2.0, 2.0]},
    {"input": "car.wav", "hrtf": [
      {"az": -30, "el": 0, "ir_l": "hrtf_m30_l.wav", "ir_r": "hrtf_m30_r.wav"},
      {"az":  30, "el": 45, "ir_l": "hrtf_p30e45_l.wav", "ir_r": "hrtf_p30e45_r.wav"}
    ], "pos": [1.0, 2.0, 1.0]}
  ]
}
```

A source may use a single `ir` (applied to both channels), per-ear `ir_l`/`ir_r`
(e.g. CIPIC / MIT KEMAR), or an `hrtf` list of azimuth/elevation-tagged pairs;
the nearest pairs are blended by (az, el). Positions may be 3D (`[x,y,z]`).
Walls occlude sources: line-of-sight blocked → −7 dB and a 900 Hz low-pass.

```bash
python3 scene3d.py scene.json
python3 scene_viz.py scene.json scene_map.svg   # top-down map + gains/ITD table
```

Each source is convolved on the GPU with its own IR, then attenuated by distance,
panned with equal-power law, delayed by a simple ITD, and summed to stereo.
See `docs/positional-audio.md` for authoring, HRTF datasets and visualisation.

### Event timeline (sound events)

```json
{
  "output": "events.wav", "duration": 5.0, "listener": [0, 0],
  "default_ir": "room.wav",
  "events": [
    {"t": 0.5, "input": "step.wav", "pos": [-2, 1], "gain": 1.0},
    {"t": 1.2, "input": "door.wav", "pos": [ 3, 0.5], "gain": 0.8}
  ]
}
```

```bash
python3 events3d.py events.json
```

One JSON event = one sound object at a time and position; each event is convolved,
spatialized (pan/ITD or HRTF, distance, occlusion), placed and summed. This is the
minimal object/event layer described in `docs/spatial-audio-dimensions.md`.

## Install (Linux)

```bash
./install.sh                 # builds and installs into ~/.local
gpu-reverb-gui               # GUI
gpu-reverb enable            # start daemon at login (systemd --user)
gpu-reverb start|stop|status # control it now
```

`install.sh` puts binaries and shaders into `~/.local/lib/gpu-audio`, creates a
default IR and six example IRs in `~/.local/share/gpu-audio/irs/`, generates
five ambience beds in `~/.local/share/gpu-audio/ambience/`, writes
`~/.config/gpu-reverb/config` (`IR`, `CHANNELS`, `MIX`, `GAIN`, `LATENCY`,
`LOWCUT`, `HIGHCUT`, `WIDTH`, `DELAY`, `FEEDBACK`, `LIMITER`, `PINGPONG`, `MODE`, `LANG`),
installs the `gpu-reverb.service` user unit, the `gpu-reverb-mcp` wrapper and a
desktop entry. The daemon creates the “GPU Reverb” sink, captures its monitor,
processes stereo on the GPU and plays to the default sink. See `docs/irs.md` for
`docs/irs.md` for IR basics and recipes, `docs/PROJECT.md` for the project map/roadmap,
`docs/streamer-scenes.md` for ambience scenes, `docs/multi-output.md` for
simultaneous devices and `docs/convolution-occlusion-hrtf.md` for the DSP math.
HRTF datasets: `docs/hrtf-datasets.md`.

**Important:** do not set “GPU Reverb” as the *default* output. Keep the real
speakers as default and select “GPU Reverb” only inside applications. If the
default sink is `gpu_reverb`, the daemon/GUI refuses to start (feedback loop →
growing hum).

## Native system audio (Linux)

### PipeWire virtual sink (system-wide)

```bash
scripts/gpu-reverb.sh start      # create sink "GPU Reverb"
# select "GPU Reverb" as output in any application
pw-record --target gpu_reverb --properties 'stream.capture.sink=true' \
  --rate 48000 --channels 2 --format f32 - | \
  ./fft_stream room.wav --channels 2 --status | \
  pw-play --rate 48000 --channels 2 --format f32 -
scripts/gpu-reverb.sh stop
```

### ALSA (microphone/line → speakers)

`fft_live` opens ALSA devices directly through `dlopen("libasound.so.2")`, so no
`libasound-dev` package is needed:

```bash
./fft_live --ir room.wav                      # default capture -> default playback
./fft_live --ir room.wav --tone 440           # test tone instead of capture
./fft_live --ir room.wav --guard              # feedback guard (recommended)
```

ALSA mic → speakers is an acoustic loop: use **headphones** (the GUI warns
about this). With `--guard`, sustained peaks above 4 cut the gain to mute.

### GUI

```bash
python3 gui.py
```

The panel selects the IR (with six presets), dry/wet and gain, mode (PipeWire
virtual sink or ALSA devices), effects (low/high cut, stereo width, echo,
limiter, ping-pong) and a streamer scene (highway/forest/bog/underwater/rain).
It starts/stops processing, shows input/output RMS meters, opens the IR folder
and has built-in RU/EN help. The UI language is selectable in the top bar and
saved as `LANG=` in the config. On launch it creates the virtual sink
automatically; **Start** then feeds `pw-record → fft_stream → pw-play` (stereo)
to the real default sink. Changing mix/gain/effects/IR or the mode while running
restarts only the processing stage (about 0.5 s dropout) and is saved to the
config. **Scene → ▶ Bed** starts processing if needed and loops the ambience
into the same sink, so the streamer’s voice and the environment share one reverb.

## MCP server

`mcp_server.py` exposes the whole app over MCP (stdio, stdlib only):

```bash
gpu-reverb-mcp        # installed wrapper
# or: /usr/bin/python3 mcp_server.py
hermes mcp add gpu-reverb --command /usr/bin/python3 \
  --args ~/.local/lib/gpu-audio/mcp_server.py
```

20 tools: `gpu_status`, `gpu_start/stop/restart`, `gpu_config`,
`gpu_list_irs`, `gpu_set_ir`, `gpu_effects`, `gpu_language`, `gpu_position`, `gpu_render`,
`gpu_generate_ambience`, `gpu_play_ambience`, `gpu_stop_ambience`, `gpu_logs`,
`gpu_multi_status`, `gpu_multi_start`, `gpu_multi_stop`, `gpu_multi_config`,
`gpu_help`. After adding, run `/reload-mcp` (or start a new session) to load
them. This is how an agent can fully configure the app: IR, gain/mix, effects,
scenes, daemon lifecycle and offline renders.

## Windows

The DSP engine is portable Vulkan/C code; only the audio I/O layer changes
(WASAPI instead of ALSA/PipeWire). `win/` contains a compile-checked WASAPI
front-end (`fft_wasapi.c` + `wasapi.c`), with device selection, virtual-cable
support, build files and a Tkinter GUI (`win/gui_win.py`). See
`docs/windows.md` and `win/README.md`.

## Validation

All tests compare the GPU result against a numpy FFT convolution reference and
require float32 WAV output.

| Test | Result |
|---|---|
| `test_conv.py` — mono 6 s, IR 1 s | SNR **127.2 dB**, exact length |
| `test_stereo.py` — stereo 6 s, IR 1 s | SNR **125.5 / 127.6 dB** |
| `test_stream.py` — mono streaming vs offline | SNR **127.2 dB** |
| `test_stream_stereo.py` — stereo streaming | SNR **125–128 dB** |
| `test_scene.py` — 3 sources | pan balances **+0.72 / −0.72 / 0.00** |
| `test_events.py` — 3 timed events | peaks at **0.25 / 0.75 / 1.25 s** |
| `test_scene3d.py` — az/el geometry, HRTF weights, 3D convolution | OK |
| `test_scene_schema.py` — scene JSON v2 validator | OK |
| `test_ambisonic.py` — FOA encode/decode/rotate/quad | OK |
| `test_viz.py` — 32-bin peak stream | 113 frames, finite |
| `test_live3d.py` — UDP right/left pan | OK |
| `test_live_effects.py` — `fft_live` ALSA effects + VIZ | OK |
| `test_room3d.py` — room format, media, multiple listeners, trajectories | OK |
| `test_extremes.py` — 0/max effects, mono/stereo, guard | OK, no failures |

## 3D room editor

`gpu-reverb-room` opens a GTK3 3D room editor/visualizer:

- perspective room, walls, floor grid, medium tint;
- listeners (multiple; outputs sum) and sources (file, tone, noise, PipeWire, player/monitor);
- trajectories with keyframes, playback preview and drag-to-edit;
- effect profiles (mix, filter, delay, drive, ring, tremolo, limiter) and per-source gain;
- room media: air, helium, CO2, methane, water, or custom gas;
- ready scenarios in `rooms/` (`studio`, `cave`, `underwater`, `gas_chamber`,
  `moving_source`, `empty`);
- **▶ Render WAV** writes to `~/.cache/gpu-reverb/renders/`;
- unavailable controls are disabled and dimmed.

CLI:

```bash
python3 room3d.py rooms/studio.json --validate
python3 room3d.py rooms/studio.json --out studio.wav
```

See `docs/room-format.md`.

## Benchmarks

Measured on AMD R9 Fury (Fiji, RADV, 4 GB VRAM):

| Workload | Time | Realtime factor |
|---|---|---|
| FIR 64 taps | 1309 Msamples/s | 168 GFLOPS |
| FIR 512 taps | 427 Msamples/s | 437 GFLOPS |
| FIR 2048 taps | 119 Msamples/s | 489 GFLOPS |
| 6 s mono, IR 1 s (offline) | 0.047 s | 127× |
| 6 s stereo, IR 1 s (offline) | 0.093 s | 64× |
| 6 s mono, IR 3 s (offline) | 0.249 s | 24× |
| streaming, IR 1 s | 23× realtime | per-block dispatch |
| 3D scene, 3×6 s, IR 0.8 s | 0.54 s wall | ~11× |

The engine can run alongside other GPU workloads (e.g. an LLM server). There is no
CU reservation/QoS: during a heavy LLM prefill the audio throughput roughly halves.

## Portability

- Core Vulkan 1.1 compute only: storage buffers, push constants, one compute queue.
- Shared memory per workgroup: 8 KB (`vec2[1024]`), below Vulkan's guaranteed 16 KB.
- fp32 only; no fp16, no ray tracing, no extensions required.
- Tested on RADV (Fiji). Should work on NVIDIA, Intel, mobile Vulkan GPUs; on
  llvmpipe/lavapipe it runs correctly but far slower.

## Limitations

- Live 3D panning (UDP x/y/z, distance, occlusion) is implemented in
  `fft_stream --pos-udp`; full moving per-ear HRTF and a multi-source live
  mixer are still future work. Positional rendering (`scene3d.py`,
  `events3d.py`) is offline.
- ALSA microphone path (`fft_live`) is mono.
- HRTF supports 3D positions (`[x,y,z]`) and az/el pairs with weighted interpolation,
  but CIPIC/KEMAR are not bundled in git (see `docs/hrtf-datasets.md`);
  occlusion is a gain + 900 Hz low-pass,
  no diffraction.
- `fft_stream` uses host-visible buffers (simple, slower than device-local +
  staging); FFT size fixed at 1024 (block 512).
- ALSA mic→speakers is an acoustic loop; use headphones. `--guard` mutes when
  feedback runs away.
- Windows front-end is compile-checked but not run on a real Windows machine.

## Background: AMD TrueAudio

The original AMD TrueAudio (2013) was a dedicated Tensilica HiFi EP DSP inside
some GCN GPUs. It was used by a handful of games (Thief, Murdered: Soul Suspect,
Lichdom: Battlemage, Star Citizen) via a Wwise plugin, and AMD retired driver
support for it in 2016. Its successor, TrueAudio Next, moved the same idea to
OpenCL compute on GPU cores and was later archived.

On Linux, the DSP is not exposed for discrete GPUs: the kernel's `amdgpu_acp`
driver only handles APU audio (I2S/PCM), there is no ACP firmware for these
GPUs, and TrueAudio Next requires an OpenCL runtime. See `docs/trueaudio.md`
for the full investigation and what programming the DSP would require.

This project implements the practical alternative: the same class of audio DSP
(FFT/FIR convolution, mixing, spatialization) on GPU cores, but through Vulkan
instead of OpenCL, and on Linux.

## License

MIT — see `LICENSE`.
