#!/usr/bin/env bash
# install.sh — install gpu-audio-vulkan into ~/.local (or $PREFIX).
set -euo pipefail
cd "$(dirname "$0")"

PREFIX="${PREFIX:-$HOME/.local}"
LIB="$PREFIX/lib/gpu-audio"
BIN="$PREFIX/bin"
SHARE="${XDG_DATA_HOME:-$HOME/.local/share}/gpu-audio"
CONF="${XDG_CONFIG_HOME:-$HOME/.config}/gpu-reverb"
UNITDIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
APPS="${XDG_DATA_HOME:-$HOME/.local/share}/applications"

make

mkdir -p "$LIB/scripts" "$BIN" "$SHARE" "$SHARE/ambience" "$CONF" "$UNITDIR" "$APPS"
cp vk_fir fft_conv fft_stream fft_live *.spv gui.py scene_viz.py scene3d.py events3d.py gen_irs.py gen_ambience.py ambience_stream.py multibus.py mcp_server.py ambisonic.py validate_scene.py style.css room3d.py room_editor.py "$LIB/"
rm -rf "$LIB/rooms"; cp -r rooms "$LIB/rooms"
cp scripts/*.sh "$LIB/scripts/"
chmod +x "$LIB/scripts/"*.sh "$LIB/fft_stream" "$LIB/fft_live" "$LIB/fft_conv" "$LIB/vk_fir"

# default IR (0.8 s decaying noise), only if absent
if [ ! -f "$SHARE/default_ir.wav" ]; then
    python3 - "$SHARE/default_ir.wav" <<'PY'
import sys, struct, numpy as np
sr = 48000
t = np.arange(sr) / sr
rng = np.random.default_rng(42)
x = (np.exp(-6.0 * t) * rng.standard_normal(sr)).astype(np.float32)
x /= np.sqrt((x * x).sum()) / 0.5
data = x.tobytes()
hdr = b'RIFF' + struct.pack('<I', 36 + len(data)) + b'WAVE'
hdr += b'fmt ' + struct.pack('<IHHIIHH', 16, 3, 1, sr, sr * 4, 4, 32)
hdr += b'data' + struct.pack('<I', len(data))
open(sys.argv[1], 'wb').write(hdr + data)
PY
fi

# example IRs (synthetic presets) — regenerate on every install so level fixes apply
/usr/bin/python3 "$LIB/gen_irs.py" "$SHARE/irs" >/dev/null 2>&1 || true

# streamer ambience beds
/usr/bin/python3 "$LIB/gen_ambience.py" --out "$SHARE/ambience" --duration 30 >/dev/null 2>&1 || true

# config
if [ ! -f "$CONF/config" ]; then
    IR_DEFAULT="$SHARE/irs/medium_room.wav"
    [ -f "$IR_DEFAULT" ] || IR_DEFAULT="$SHARE/default_ir.wav"
    cat > "$CONF/config" <<EOF
IR=$IR_DEFAULT
CHANNELS=2
MIX=0.35
GAIN=0.8
LATENCY=20ms
LOWCUT=80
HIGHCUT=0
WIDTH=1.0
DELAY=0
FEEDBACK=0
DRIVE=0
RING=0
TREMOLO=0
POS_PORT=0
MIC_SINK=0
LIMITER=1
PINGPONG=0
MODE=pipewire
ALSA_WARNED=0
LANG=ru
EOF
elif [ -f "$SHARE/irs/medium_room.wav" ] && grep -q '^IR=.*default_ir.wav$' "$CONF/config"; then
    # миграция старого конфига на пример IR
    sed -i "s|^IR=.*default_ir.wav$|IR=$SHARE/irs/medium_room.wav|" "$CONF/config"
fi

# add keys introduced after the first install
if [ -f "$CONF/config" ]; then
    for kv in LOWCUT=0 HIGHCUT=0 WIDTH=1.0 DELAY=0 FEEDBACK=0 DRIVE=0 RING=0 TREMOLO=0 POS_PORT=0 MIC_SINK=0 LIMITER=1 PINGPONG=0 MODE=pipewire ALSA_WARNED=0 LANG=ru; do
        key="${kv%%=*}"
        grep -q "^$key=" "$CONF/config" || echo "$kv" >> "$CONF/config"
    done
    # safer defaults for configs that still have the old "wet/loud" values
    sed -i 's/^MIX=0\.8$/MIX=0.35/; s/^GAIN=1\.0$/GAIN=0.8/; s/^LOWCUT=0$/LOWCUT=80/' "$CONF/config"
fi

# CLI wrapper
cat > "$BIN/gpu-reverb" <<EOF
#!/usr/bin/env bash
LIB="$LIB"
CONF="$CONF/config"
case "\${1:-status}" in
  start)   systemctl --user start gpu-reverb.service ;;
  stop)    systemctl --user stop gpu-reverb.service ;;
  restart) systemctl --user restart gpu-reverb.service ;;
  enable)  systemctl --user enable --now gpu-reverb.service ;;
  disable) systemctl --user disable --now gpu-reverb.service ;;
  status)  systemctl --user --no-pager status gpu-reverb.service || true
           "\$LIB/scripts/gpu-reverb.sh" status || true ;;
  logs)    journalctl --user -u gpu-reverb.service -n 120 --no-pager ;;
  panic|stop-all) "\$LIB/scripts/gpu-reverb-panic.sh" ;;
  config)  "\${EDITOR:-nano}" "\$CONF/config" ;;
  *) echo "usage: gpu-reverb {start|stop|restart|enable|disable|status|logs|panic|config}" >&2; exit 2 ;;
esac
EOF

# GUI wrapper — system python3 has PyGObject (python3-gi), Hermes venv does not
PY=/usr/bin/python3
if ! "$PY" -c 'import gi' 2>/dev/null; then PY=python3; fi
cat > "$BIN/gpu-reverb-gui" <<EOF
#!/usr/bin/env bash
cd "$LIB" && exec $PY gui.py
EOF
chmod +x "$BIN/gpu-reverb" "$BIN/gpu-reverb-gui"
cat > "$BIN/gpu-reverb-room" <<EOF
#!/usr/bin/env bash
cd "$LIB" && exec $PY room_editor.py "\$@"
EOF
chmod +x "$BIN/gpu-reverb-room"
cat > "$BIN/gpu-reverb-mcp" <<EOF
#!/usr/bin/env bash
exec /usr/bin/python3 "$LIB/mcp_server.py"
EOF
chmod +x "$BIN/gpu-reverb-mcp"
cat > "$BIN/gpu-reverb-multi" <<EOF
#!/usr/bin/env bash
exec /usr/bin/python3 "$LIB/multibus.py" "\$@"
EOF
chmod +x "$BIN/gpu-reverb-multi"

# systemd user unit
cat > "$UNITDIR/gpu-reverb.service" <<EOF
[Unit]
Description=GPU convolution reverb (Vulkan)
After=pipewire.service wireplumber.service

[Service]
Type=simple
ExecStart=$LIB/scripts/gpu-reverb-daemon.sh
Restart=on-failure
RestartSec=3
SuccessExitStatus=143

[Install]
WantedBy=default.target
EOF

# desktop entry
cat > "$APPS/gpu-reverb.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=GPU Reverb
Comment=Vulkan convolution reverb
Exec=$BIN/gpu-reverb-gui
Icon=audio-card
Terminal=false
Categories=AudioVideo;Audio;
EOF

systemctl --user daemon-reload 2>/dev/null || true
# restart a running daemon so it picks up new code/IRs/config
if systemctl --user is-active --quiet gpu-reverb.service 2>/dev/null; then
    systemctl --user restart gpu-reverb.service 2>/dev/null || true
fi

echo "installed to $PREFIX"
echo "  $BIN/gpu-reverb-gui        # GUI"
echo "  $BIN/gpu-reverb status     # daemon control"
echo "  config: $CONF/config"
echo "  unit:   $UNITDIR/gpu-reverb.service"
