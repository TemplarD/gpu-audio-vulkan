#!/usr/bin/python3
"""Check that fft_stream emits a finite 32-bin peak stream for the GUI."""
import os, subprocess, tempfile
import numpy as np

ir = os.path.expanduser('~/.local/share/gpu-audio/irs/medium_room.wav')
if not os.path.exists(ir):
    ir = os.path.join(os.path.dirname(__file__), 'test_ir.wav')
if not os.path.exists(ir):
    raise SystemExit('no IR for test')
x = (np.random.default_rng(7).standard_normal(4800 * 2) * 0.1).astype('<f4')
p = subprocess.run(['./fft_stream', ir, '--channels', '2', '--viz'],
                   input=np.repeat(x, 2).tobytes(), capture_output=True, timeout=30)
lines = [l for l in p.stderr.decode('utf-8', 'replace').splitlines() if l.startswith('VIZ ')]
assert p.returncode == 0, p.returncode
assert lines, 'no VIZ lines'
vals = np.array([float(v) for v in lines[0].split()[1:]])
assert vals.size == 64, vals.size
assert np.isfinite(vals).all()
assert np.isfinite(np.frombuffer(p.stdout, dtype='<f4')).all()
print(f'viz OK: {len(lines)} frames, 32 peaks x 2 channels')
