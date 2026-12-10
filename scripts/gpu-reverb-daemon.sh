#!/usr/bin/env bash
# gpu-reverb-daemon.sh — PipeWire → GPU reverb + effects → speakers.
# Config: ~/.config/gpu-reverb/config
#   IR, CHANNELS, MIX, GAIN, LATENCY, LOWCUT, HIGHCUT, WIDTH, DELAY, FEEDBACK,
#   LIMITER, PINGPONG
set -u

SELF="$(cd "$(dirname "$0")" && pwd)"
LIB="$(cd "$SELF/.." && pwd)"
CONF="${XDG_CONFIG_HOME:-$HOME/.config}/gpu-reverb/config"
[ -f "$CONF" ] && . "$CONF"

IR="${IR:-$LIB/../../share/gpu-audio/irs/medium_room.wav}"
CHANNELS="${CHANNELS:-2}"
MIX="${MIX:-0.35}"
GAIN="${GAIN:-0.8}"
LATENCY="${LATENCY:-20ms}"
LOWCUT="${LOWCUT:-80}"
HIGHCUT="${HIGHCUT:-0}"
WIDTH="${WIDTH:-1.0}"
DELAY="${DELAY:-0}"
FEEDBACK="${FEEDBACK:-0}"
DRIVE="${DRIVE:-0}"
RING="${RING:-0}"
TREMOLO="${TREMOLO:-0}"
LIMITER="${LIMITER:-1}"
PINGPONG="${PINGPONG:-0}"

if [ ! -f "$IR" ]; then
    echo "gpu-reverb: IR not found: $IR" >&2
    exit 1
fi

TARGET="$(wpctl inspect @DEFAULT_AUDIO_SINK@ 2>/dev/null | sed -n 's/.*node.name = "\(.*\)"/\1/p' | head -1)"
if [ -z "$TARGET" ]; then
    echo "gpu-reverb: cannot determine default sink; set real speakers as default." >&2
    exit 1
fi
if [ "$TARGET" = "gpu_reverb" ]; then
    echo "gpu-reverb: default sink is gpu_reverb — feedback loop. Set real speakers as default." >&2
    exit 1
fi

"$SELF/gpu-reverb.sh" start || exit 1
cleanup() { "$SELF/gpu-reverb.sh" stop >/dev/null 2>&1; }
trap cleanup EXIT
trap 'cleanup; exit 0' INT TERM

PLAY=(pw-play --rate 48000 --channels "$CHANNELS" --format f32 --latency "$LATENCY")
[ -n "$TARGET" ] && PLAY+=(--target "$TARGET")
PLAY+=(-)

FX=(--lowcut "$LOWCUT" --highcut "$HIGHCUT" --width "$WIDTH" --delay "$DELAY" --feedback "$FEEDBACK" --drive "$DRIVE" --ring "$RING" --tremolo "$TREMOLO" --guard)
[ "$LIMITER" = "1" ] && FX+=(--limit)
[ "$PINGPONG" = "1" ] && FX+=(--pingpong)

cd "$LIB" || exit 1
pw-record --target gpu_reverb --properties 'stream.capture.sink=true' \
    --rate 48000 --channels "$CHANNELS" --format f32 --latency "$LATENCY" - \
  | ./fft_stream "$IR" --channels "$CHANNELS" --status --mix "$MIX" --gain "$GAIN" "${FX[@]}" --warmup 2 \
  | "${PLAY[@]}"
