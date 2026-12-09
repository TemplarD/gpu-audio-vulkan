# Positional audio with scene3d.py

`scene3d.py` renders a scene of mono sources into stereo. Each source is
convolved with its own impulse response on the GPU, then placed in space.

## Scene format

```json
{
  "output": "scene_out.wav",
  "listener": [0.0, 0.0],
  "sources": [
    {"input": "voice.wav", "ir": "room.wav", "pos": [-3.0, 1.0]},
    {"input": "rain.wav", "ir_l": "hrtf_l.wav", "ir_r": "hrtf_r.wav", "pos": [2.0, 2.0]}
  ]
}
```

- `pos: [x, y]` — metres, **x to the right, y forward** from the listener.
- `ir` — one impulse response for both ears (room, plate, cabinet, ...).
- `ir_l` / `ir_r` — per-ear IRs (HRTF dataset, binaural room).
- `listener` — optional listener position; distances/azimuths are relative to it.

## What the mixer does per source

1. **Convolution** — mono source ⊗ IR (GPU, partitioned FFT). A stereo IR is
   split per channel; a mono IR is used for both.
2. **Distance attenuation** — `g = 1 / (1 + d/1.5)` (d in metres).
3. **Azimuth / panning** — `az = atan2(dx, dy)`, equal-power gains
   `gL = cos(pan·π/2)`, `gR = sin(pan·π/2)`, where `pan = (az + π/2)/π`.
4. **ITD** — interaural time difference `(head_width / c) · sin(az)`, applied as
   a delay to the far ear (head width 0.18 m, c = 343 m/s → up to ~0.5 ms).
5. **Sum** — all sources are added to the stereo bus and peak-normalised if
   needed.

`scene_viz.py scene.json map.svg` draws the top-down map and prints distance,
azimuth, gains and ITD for every source — useful to check a scene before
rendering.

## Creating material

- **Room IR**: record a balloon pop / sine sweep in the room and deconvolve, or
  use an IR library. Any mono/stereo WAV works; `fft_conv` resamples if rates
  differ.
- **HRTF**: CIPIC, MIT KEMAR and IRCAM datasets provide per-ear impulse
  responses for many azimuths/elevations. Pick the pair closest to the source
  direction and set `ir_l`/`ir_r`. For moving sources, crossfade between
  neighbouring HRTF pairs (not implemented yet).
- **Stems**: keep sources dry and mono; the scene does the placement. Use
  short fades to avoid clicks at file boundaries.

## Visualisation ideas

- **Top-down map** (`scene_viz.py`, implemented): listener, sources, distance
  rings, pan gains, ITD table. Export to SVG and convert to PNG for docs.
- **Live radar** (future): a GTK/canvas window fed by the same scene state,
  showing sources moving and level meters per source.
- **Spectrogram / waveform** of the rendered bus: `sox` or `ffmpeg` showwavespic
  for quick inspection; `songsee` for mel/spectral views.
- **In-game style**: draw the map over a game minimap or a DAW timeline; the
  scene JSON is stable and easy to animate frame by frame.

## Limitations

- No occlusion/obstruction, air absorption or Doppler yet — they would be extra
  filters/rays per source.
- HRTF support is "pick a static pair"; no real-time HRTF interpolation.
- Panning assumes a symmetric head; no near-field head-shadow model beyond ITD.
- The live PipeWire path is a stereo reverb; positional mixing is offline
  (`scene3d.py`) or interactive via the engine CLI.

These are deliberate next steps: occlusion via ray casting, HRTF interpolation,
and a live scene editor.
