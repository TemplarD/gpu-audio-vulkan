# Windows port plan

The DSP engine is plain C + Vulkan 1.1 and does not depend on Linux. What is
Linux-specific is only the audio I/O and service plumbing.

## What already works unchanged

- `fft_fwd.comp`, `fft_inv.comp`, `cmul_accum.comp`, `cmul_ring.comp`,
  `overlap_add.comp` — SPIR-V shaders (build with `glslc`).
- `fft_conv.c` — WAV→WAV convolution (file I/O only).
- `fft_stream.c` — stdin/stdout streaming. On Windows set `_setmode(_fileno(stdin),
  _O_BINARY)` and the same code works; `fread`/`fwrite` are portable.
- `vk_fir.c` — benchmark.
- `scene3d.py` — pure Python + subprocess.
- `gui.py` — Tkinter, available in the standard Python installer.

Build with MSVC or MinGW: `cl /O2 fft_stream.c vulkan-1.lib` (plus `setargv`),
shaders with the Vulkan SDK's `glslc.exe`. Keep the `.spv` files next to the
executables, or add a shader search path relative to the executable.

## Audio I/O: WASAPI instead of ALSA

Add `wasapi.c` with:

1. `CoInitializeEx(NULL, COINIT_MULTITHREADED)`.
2. `IMMDeviceEnumerator::GetDefaultAudioEndpoint(eRender, eConsole, ...)`.
3. **Capture (system audio)**: activate `IAudioClient` on the *render* endpoint and
   initialize with `AUDCLNT_STREAMFLAGS_LOOPBACK` (shared mode, 48 kHz, float32).
   This gives a copy of everything the system plays, without a virtual cable.
4. **Playback**: a second `IAudioClient` on the default render endpoint
   (`AUDCLNT_STREAMFLAGS_EVENTCALLBACK`), float32 stereo.
5. Loop: `IAudioCaptureClient::GetBuffer` → 512-frame blocks → `fft_stream`
   logic (or link the engine as a library) → `IAudioRenderClient::GetBuffer`.
6. If the endpoint is 44.1 kHz, either request 48 kHz shared mode (WASAPI will
   resample) or add a simple resampler.

Latency: shared mode typically 10–30 ms; exclusive mode (`AUDCLNT_STREAMFLAGS_
EXCLUSIVE`) gives lower latency but locks the device.

### True system-wide insertion

WASAPI loopback captures what is played, but applications still send audio to the
normal endpoint. To insert reverb for *all* apps without changing their output:

- **Virtual cable** (VB-Audio Cable, VoiceMeeter): set "CABLE Input" as default
  playback, capture "CABLE Output" (a recording device) in our app, render to the
  real device. This is the easiest and works on any Windows version.
- **Process loopback** (Windows 10 2004+): `ActivateAudioInterfaceAsync` with
  `AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK` captures a process tree directly
  and can be combined with a virtual endpoint.
- **APO** (Audio Processing Object): a COM DLL inserted into the endpoint's
  effects chain by the driver; true system-wide and lowest latency, but requires
  driver signing/infrastructure and is the most invasive option.

## Packaging

- Build a portable folder: `gpu-reverb.exe`, `fft_conv.exe`, `*.spv`, `gui.pyw`,
  `default_ir.wav`.
- GUI: `gui.pyw` (no console) or PyInstaller one-file build.
- Installer: Inno Setup / WiX; copy to `%LOCALAPPDATA%\GPU Reverb`, create a
  Start-menu shortcut, optionally a "Run at login" shortcut in `shell:startup`.
- No systemd: use a startup shortcut or a Windows service wrapper
  (e.g. NSSM) if a background daemon is required.

## Effort estimate

| Piece | Size |
|---|---|
| `wasapi.c` capture+playback, event loop | ~400 lines C++/C |
| stereo engine reuse (`fft_stream` as a library or child process) | ~100 lines glue |
| build files (CMake, MSVC) | ~50 lines |
| installer + GUI packaging | ~1 day |
| APO variant (optional) | weeks, driver signing |

The engine itself (Vulkan, FFT convolution) needs no changes — only the audio
front-end and packaging are Windows-specific.
