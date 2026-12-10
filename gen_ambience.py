#!/usr/bin/env python3
"""gen_ambience.py — procedural stereo ambience beds for streamers.

Scenes: highway, forest, bog, underwater (plus rain).
Usage:
  python3 gen_ambience.py --out ambience --duration 30
  python3 gen_ambience.py --scene forest --duration 60 --out .

Pure numpy (system python3 has numpy); writes float32 WAV, 48 kHz stereo.
These are beds, not full 3D scenes: place one in the GPU Reverb sink behind
your voice, or use scene3d/events3d for positioned events.
"""
import argparse, math, os, struct, sys
import numpy as np

SR = 48000


def lowpass(x, fc, order=2):
    f = np.fft.rfftfreq(len(x), 1.0 / SR)
    h = 1.0 / (1.0 + (f / max(fc, 1.0)) ** order)
    return np.fft.irfft(np.fft.rfft(x) * h, n=len(x))


def highpass(x, fc, order=2):
    return x - lowpass(x, fc, order)


def bandpass(x, lo, hi):
    return highpass(lowpass(x, hi), lo)


def fade(x, sec=0.05):
    n = max(1, int(sec * SR))
    if len(x) > 2 * n:
        x[:n] *= np.linspace(0, 1, n)
        x[-n:] *= np.linspace(1, 0, n)
    return x


def pan_add(L, R, mono, start, pan):
    """Equal-power pan, pan in [-1, 1], add at sample start."""
    n = len(mono)
    s = max(0, start)
    e = min(len(L), s + n)
    if e <= s:
        return
    m = mono[:e - s]
    a = (pan + 1.0) * math.pi / 4.0
    L[s:e] += m * math.cos(a)
    R[s:e] += m * math.sin(a)


def env(n, attack=0.01, release=0.2):
    a = max(1, int(attack * SR)); r = max(1, int(release * SR))
    e = np.ones(n)
    a = min(a, n); r = min(r, n)
    e[:a] = np.linspace(0, 1, a)
    e[-r:] *= np.linspace(1, 0, r)
    return e


def chirp(dur, f0, f1, amp=0.3):
    n = int(dur * SR); t = np.arange(n) / SR
    f = np.linspace(f0, f1, n)
    phase = 2 * np.pi * np.cumsum(f) / SR
    return (amp * np.sin(phase) * env(n, 0.005, 0.04)).astype(np.float64)


def make_highway(dur, rng):
    n = int(dur * SR)
    rumble = lowpass(rng.standard_normal(n), 90) * 0.35
    rumble += lowpass(rng.standard_normal(n), 350) * 0.12
    L = rumble.copy(); R = rumble.copy()
    # multi-lane passes: band-passed noise with a distance envelope and pan sweep
    t = 0.8
    while t < dur - 1.0:
        length = rng.uniform(0.8, 2.2)
        m = int(length * SR)
        car = bandpass(rng.standard_normal(m), 250, 2200)
        car *= env(m, 0.15, 0.5) * rng.uniform(0.12, 0.28)
        pan = rng.uniform(-0.9, 0.9)
        pan_add(L, R, car, int(t * SR), pan)
        t += rng.uniform(0.8, 2.6)
    return L, R


def make_forest(dur, rng):
    n = int(dur * SR)
    wind = lowpass(rng.standard_normal(n), 700) * 0.12
    L = wind.copy(); R = wind.copy()
    # birds: short FM chirps around the listener
    t = rng.uniform(0.2, 1.0)
    while t < dur - 0.3:
        f0 = rng.uniform(1800, 3800)
        c = chirp(rng.uniform(0.07, 0.22), f0, f0 * rng.uniform(1.1, 1.8), rng.uniform(0.08, 0.18))
        pan_add(L, R, c, int(t * SR), rng.uniform(-0.95, 0.95))
        t += rng.uniform(0.25, 1.8)
    # insects: high band noise with slow AM
    ins = bandpass(rng.standard_normal(n), 4500, 9000)
    am = 0.5 + 0.5 * np.sin(2 * np.pi * rng.uniform(4, 9) * np.arange(n) / SR)
    L += ins * am * 0.025; R += ins * am * 0.025
    return L, R


def make_bog(dur, rng):
    n = int(dur * SR)
    wind = lowpass(rng.standard_normal(n), 500) * 0.10
    L = wind.copy(); R = wind.copy()
    # frogs: low croaks (short bursts of low square-ish tone)
    t = rng.uniform(0.1, 0.8)
    while t < dur - 0.2:
        m = int(rng.uniform(0.05, 0.16) * SR)
        f = rng.uniform(90, 240)
        croak = np.sin(2 * np.pi * f * np.arange(m) / SR) * env(m, 0.005, 0.03)
        croak *= (0.10 + 0.08 * rng.random())
        pan_add(L, R, croak, int(t * SR), rng.uniform(-0.8, 0.8))
        t += rng.uniform(0.2, 0.9)
    # insects + water drips
    ins = bandpass(rng.standard_normal(n), 3000, 7000) * 0.02
    L += ins; R += ins
    t = rng.uniform(0.2, 1.0)
    while t < dur - 0.1:
        d = chirp(0.04, rng.uniform(900, 1800), rng.uniform(400, 900), 0.06)
        pan_add(L, R, d, int(t * SR), rng.uniform(-0.7, 0.7))
        t += rng.uniform(0.4, 2.0)
    return L, R


def make_underwater(dur, rng):
    n = int(dur * SR)
    rumble = lowpass(rng.standard_normal(n), 120) * 0.30
    L = rumble.copy(); R = rumble.copy()
    # whale-like low sweep
    for _ in range(max(1, int(dur / 12))):
        start = rng.uniform(0.5, max(0.6, dur - 3))
        c = chirp(rng.uniform(1.5, 3.0), rng.uniform(90, 140), rng.uniform(200, 320), 0.12)
        pan_add(L, R, c, int(start * SR), rng.uniform(-0.5, 0.5))
    # dolphin clicks / bubbles
    t = rng.uniform(0.2, 0.8)
    while t < dur - 0.1:
        c = chirp(rng.uniform(0.03, 0.09), rng.uniform(1800, 5000), rng.uniform(4000, 9000), 0.08)
        pan_add(L, R, c, int(t * SR), rng.uniform(-0.9, 0.9))
        t += rng.uniform(0.15, 0.8)
    # muffled bubbles
    bub = bandpass(rng.standard_normal(n), 250, 1600) * 0.03
    L += lowpass(bub, 1200); R += lowpass(bub, 1200)
    return lowpass(L, 4000), lowpass(R, 4000)


def make_rain(dur, rng):
    n = int(dur * SR)
    rain = highpass(rng.standard_normal(n), 1200) * 0.12
    L = rain.copy(); R = rain.copy()
    for _ in range(int(dur * 8)):
        m = int(rng.uniform(0.01, 0.04) * SR)
        d = np.sin(2 * np.pi * rng.uniform(500, 1500) * np.arange(m) / SR) * env(m, 0.001, 0.02) * 0.05
        pan_add(L, R, d, int(rng.uniform(0, max(0, dur - 0.1)) * SR), rng.uniform(-1, 1))
    return L, R


SCENES = {
    'highway': make_highway,
    'forest': make_forest,
    'bog': make_bog,
    'underwater': make_underwater,
    'rain': make_rain,
}


def write_wav(path, L, R):
    x = np.stack([L, R], axis=1).astype(np.float32)
    data = x.reshape(-1).tobytes()
    hdr = b'RIFF' + struct.pack('<I', 36 + len(data)) + b'WAVE'
    hdr += b'fmt ' + struct.pack('<IHHIIHH', 16, 3, 2, SR, SR * 8, 8, 32)
    hdr += b'data' + struct.pack('<I', len(data))
    with open(path, 'wb') as f:
        f.write(hdr); f.write(data)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', default='ambience')
    ap.add_argument('--duration', type=float, default=30.0)
    ap.add_argument('--scene', action='append', choices=sorted(SCENES))
    ap.add_argument('--seed', type=int, default=1234)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    for name in (args.scene or sorted(SCENES)):
        rng = np.random.default_rng(args.seed + sum(map(ord, name)))
        L, R = SCENES[name](args.duration, rng)
        peak = max(float(np.max(np.abs(L))), float(np.max(np.abs(R))), 1e-9)
        g = 0.85 / peak
        L = fade(L * g); R = fade(R * g)
        path = os.path.join(args.out, f'ambience_{name}.wav')
        write_wav(path, L, R)
        print(f'{path}  {args.duration:.1f}s  peak=0.85  rms={np.sqrt((L*L+R*R).mean()/2):.4f}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
