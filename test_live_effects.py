#!/usr/bin/python3
"""Offline check of fft_live (ALSA path) effects and peak stream."""
import os, subprocess, tempfile
import numpy as np

ir = os.path.expanduser('~/.local/share/gpu-audio/irs/medium_room.wav')
if not os.path.exists(ir):
    raise SystemExit('no IR')
x = (np.random.default_rng(11).standard_normal(24000) * 0.05).astype('<f4')
with tempfile.TemporaryDirectory() as d:
    inp = os.path.join(d, 'in.f32'); open(inp, 'wb').write(x.tobytes())
    outs = []
    for name, extra in (('dry', []), ('ring', ['--ring', '30'])):
        out = os.path.join(d, name + '.f32')
        p = subprocess.run(['./fft_live', '--ir', ir, '--input', inp, '--output', out,
                            '--seconds', '0.3', '--viz'] + extra,
                           capture_output=True, timeout=30)
        assert p.returncode == 0, p.stderr.decode()[-500:]
        y = np.fromfile(out, dtype='<f4')
        assert np.isfinite(y).all()
        viz = sum(1 for l in p.stderr.decode().splitlines() if l.startswith('VIZ '))
        assert viz > 0, 'no VIZ from fft_live'
        outs.append(float(np.sqrt((y * y).mean())))
    assert abs(outs[0] - outs[1]) > 1e-4, outs
    print(f'live effects OK: dry={outs[0]:.4f} ring={outs[1]:.4f}')
