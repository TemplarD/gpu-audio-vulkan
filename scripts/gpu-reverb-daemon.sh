#!/usr/bin/env bash
# gpu-reverb-daemon.sh — long-running PipeWire → GPU reverb → speakers pipeline.
# Reads ~/.config/gpu-reverb/config (IR, CHANNELS, MIX, GAIN, LATENCY).
set -u

SELF="$(cd "$(dirname "$0")" && pwd)"
LIB="$(cd "$SELF/.." && pwd)"
CONF="${XDG_CONFIG_HOME:-$HOME/.config}/gpu-reverb/config"
[ -f "$CONF" ] && . "$CONF"

IR="${IR:-$LIB/../../share/gpu-audio/default_ir.wav}"
CHANNELS="${CHANNELS:-2}"
MIX="${MIX:-0.8}"
GAIN="${GAIN:-1.0}"
LATENCY="${LATENCY:-20ms}"

if [ ! -f "$IR" ]; then
    echo "gpu-reverb: IR not found: $IR" >&2
    exit 1
fi

"$SELF/gpu-reverb.sh" start || exit 1
cleanup() { "$SELF/gpu-reverb.sh" stop >/dev/null 2>&1; }
trap cleanup EXIT
trap 'cleanup; exit 0' INT TERM

cd "$LIB" || exit 1
pw-record --target gpu_reverb --properties 'stream.capture.sink=true' \
    --rate 48000 --channels "$CHANNELS" --format f32 --latency "$LATENCY" - \
  | ./fft_stream "$IR" --channels "$CHANNELS" --status --mix "$MIX" --gain "$GAIN" \
  | pw-play --rate 48000 --channels "$CHANNELS" --format f32 --latency "$LATENCY" -
