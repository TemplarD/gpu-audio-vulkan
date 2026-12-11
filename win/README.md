# Windows front-end

`fft_wasapi.exe` moves audio between WASAPI and the Vulkan engine
(`fft_stream.exe`). It does **not** contain Vulkan code: it writes 512-frame
float32 stereo blocks into the engine's stdin and reads processed blocks from
its stdout, then plays them.

Compile-checked with mingw-w64 (`wasapi.c`, `fft_wasapi.c`); runtime still needs
testing on a real Windows machine.

## Build

Из Linux одной командой:

```bash
./build.sh /tmp/fft_wasapi.exe
```

### Engine (`fft_stream.exe`)

MSVC (recommended):

```bat
cl /O2 fft_stream.c vulkan-1.lib /Fe:fft_stream.exe
glslc fft_fwd.comp -o fft_fwd.spv
glslc fft_inv.comp -o fft_inv.spv
glslc cmul_ring.comp -o cmul_ring.spv
```

Or CMake (see `CMakeLists.txt`). Put the `.spv` files next to the executable
(the engine loads them from the current directory).

### Front-end (`fft_wasapi.exe`)

mingw-w64:

```bash
x86_64-w64-mingw32-gcc -O2 -D_WIN32_WINNT=0x0601 fft_wasapi.c wasapi.c \
    -lole32 -luuid -o fft_wasapi.exe
```

MSVC:

```bat
cl /O2 fft_wasapi.c wasapi.c ole32.lib uuid.lib
```

## Run

Default loopback of the default render device (captures everything the system
plays):

```bat
fft_wasapi.exe --ir room.wav
```

> Feedback warning: loopback captures the endpoint mix, including our own
> processed playback. For a stable system-wide effect use a virtual cable.

Virtual cable (VB-Audio Cable or VoiceMeeter):

1. Set **CABLE Input** as the default playback device (applications play there).
2. Run:

```bat
fft_wasapi.exe --ir room.wav --capture-endpoint ^
  --capture-device "CABLE Output" --render-device "Speakers"
```

Blocks are 512 frames (10.7 ms at 48 kHz); WASAPI shared mode adds buffering.
The default device must expose **48 kHz float32 stereo** (typical for Windows
shared mode); otherwise the program exits with a format message.

## GUI

`gui_win.py` (Tkinter, included with Python on Windows) starts/stops
`fft_wasapi.exe`, selects the IR, mix/gain and devices:

```bat
python gui_win.py
```

## Wiring the engine manually

The engine speaks raw interleaved f32le on stdin/stdout, so any Windows audio
tool that can pipe float32 can use it:

```bat
arecord-equivalent | fft_stream.exe room.wav --channels 2 | player
```

`fft_stream.exe --status` prints `STATUS in out` RMS lines on stderr.
