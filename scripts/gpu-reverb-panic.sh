#!/usr/bin/env bash
# Emergency stop: kill every process of the app and remove the virtual sink.
set -u
SELF="$(readlink -f "$0" 2>/dev/null || echo "$0")"
HERE="$(dirname "$SELF")"
for pat in \
  "$HOME/.local/lib/gpu-audio/gui.py" \
  "$HOME/gpu-audio/gui.py" \
  "/usr/bin/python3 gui.py" \
  "python3 gui.py" \
  "$HOME/.local/lib/gpu-audio/fft_stream" \
  "$HOME/gpu-audio/fft_stream" \
  "$HOME/.local/lib/gpu-audio/fft_live" \
  "$HOME/gpu-audio/fft_live" \
  "ambience_stream.py" \
  "gpu-audio/multibus.py" \
  "gpu-reverb-daemon"; do
  pkill -TERM -f "$pat" 2>/dev/null || true
done
sleep 1
for pat in \
  "$HOME/.local/lib/gpu-audio/gui.py" \
  "$HOME/gpu-audio/gui.py" \
  "/usr/bin/python3 gui.py" \
  "python3 gui.py" \
  "$HOME/.local/lib/gpu-audio/fft_stream" \
  "$HOME/gpu-audio/fft_stream" \
  "$HOME/.local/lib/gpu-audio/fft_live" \
  "$HOME/gpu-audio/fft_live" \
  "ambience_stream.py" \
  "gpu-audio/multibus.py" \
  "gpu-reverb-daemon"; do
  pkill -KILL -f "$pat" 2>/dev/null || true
done
systemctl --user stop gpu-reverb.service 2>/dev/null || true
if [ -x "$HERE/gpu-reverb.sh" ]; then
  "$HERE/gpu-reverb.sh" stop >/dev/null 2>&1 || true
elif [ -x "$HOME/gpu-audio/scripts/gpu-reverb.sh" ]; then
  "$HOME/gpu-audio/scripts/gpu-reverb.sh" stop >/dev/null 2>&1 || true
fi
rm -f "$HOME/.cache/gpu-reverb/audio.pids" 2>/dev/null || true
echo "GPU Reverb: остановлено, sink убран, процессы убиты."
