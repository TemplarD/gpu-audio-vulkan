#!/usr/bin/env bash
# gpu-reverb.sh — virtual PipeWire sink for GPU convolution reverb.
#
#   ./gpu-reverb.sh start    create sink "GPU Reverb" (apps can select it)
#   ./gpu-reverb.sh stop     remove it
#   ./gpu-reverb.sh status   exit 0 if present
#
# Audio chain:
#   apps -> [GPU Reverb sink] -> monitor capture -> fft_stream -> default sink
set -u

NAME="${GPU_REVERB_NAME:-gpu_reverb}"
DESC="${GPU_REVERB_DESC:-GPU Reverb}"

exists() {
    pw-cli ls Node 2>/dev/null | grep -q "node.name = \"$NAME\""
}

case "${1:-status}" in
    start)
        if exists; then
            echo "already running: $NAME"
            exit 0
        fi
        pw-cli create-node adapter "{ factory.name=support.null-audio-sink \
node.name=$NAME node.description=\"$DESC\" media.class=Audio/Sink \
object.linger=1 audio.position=[FL FR] }" >/dev/null 2>&1
        sleep 0.3
        if exists; then echo "created: $NAME"; else echo "failed to create $NAME" >&2; exit 1; fi
        ;;
    stop)
        if exists; then
            pw-cli destroy "$NAME" >/dev/null 2>&1
            echo "removed: $NAME"
        else
            echo "not running: $NAME"
        fi
        ;;
    status)
        if exists; then echo "running: $NAME"; exit 0; else echo "not running"; exit 1; fi
        ;;
    *)
        echo "usage: $0 {start|stop|status}" >&2
        exit 2
        ;;
esac
