#!/usr/bin/python3
"""gen_irs.py — generate synthetic impulse responses (example IRs).

Usage: python3 gen_irs.py [out_dir]

Pure stdlib (no numpy): each IR is a decaying noise tail plus early reflections,
optionally low-passed. Good enough to hear what convolution reverb does; for
serious work record a real room or use an IR library.
"""
import math, os, random, struct, sys
from array import array

SR = 48000

PRESETS = {
    # name: (duration s, decay 1/s, cutoff Hz, early reflections [(t, gain), ...], echo)
    'small_room':  (0.45, 10.0, 12000, [(0.006, 0.55), (0.011, 0.40), (0.017, 0.30), (0.023, 0.22)], 0),
    'medium_room': (1.00,  6.0,  9000, [(0.010, 0.55), (0.019, 0.40), (0.031, 0.28), (0.047, 0.20)], 0),
    'large_hall':  (2.50,  1.7,  6000, [(0.015, 0.45), (0.028, 0.35), (0.043, 0.25), (0.061, 0.18)], 0),
    'cathedral':   (4.00,  0.9,  3500, [(0.020, 0.35), (0.037, 0.28), (0.058, 0.20)], 0),
    'plate':       (1.20,  4.5, 16000, [], 0),
    'slapback':    (0.35,  9.0,  9000, [(0.006, 0.5)], 0.090),
}


def lowpass(x, cutoff):
    a = 1.0 - math.exp(-2.0 * math.pi * cutoff / SR)
    y = 0.0
    out = array('f')
    for v in x:
        y += a * (v - y)
        out.append(y)
    return out


def make_ir(name):
    dur, decay, cutoff, ers, echo = PRESETS[name]
    n = int(dur * SR)
    rng = random.Random((hash(name) & 0xffff) ^ 0x5A5A)
    # diffuse tail: noise with exponential envelope
    x = array('f', (rng.uniform(-1.0, 1.0) * math.exp(-decay * i / SR) for i in range(n)))
    # small pre-delay gap (2 ms) for a sense of distance
    gap = int(0.002 * SR)
    if gap < n:
        for i in range(gap):
            x[i] = 0.0
    # early reflections
    for t, g in ers:
        pos = gap + int(t * SR)
        if pos < n:
            x[pos] += g * (1.0 if rng.random() > 0.5 else -1.0)
    # single slap echo
    if echo:
        pos = gap + int(echo * SR)
        if pos < n:
            x[pos] += 0.6
    # damping
    x = lowpass(x, cutoff)
    # normalize to unit energy: white-noise gain ≈ 1, no +20 dB surprise
    energy = math.sqrt(sum(v * v for v in x)) or 1.0
    scale = 1.0 / energy
    for i in range(len(x)):
        x[i] *= scale
    return x


def write_wav(path, samples):
    data = samples.tobytes()
    hdr = b'RIFF' + struct.pack('<I', 36 + len(data)) + b'WAVE'
    hdr += b'fmt ' + struct.pack('<IHHIIHH', 16, 3, 1, SR, SR * 4, 4, 32)
    hdr += b'data' + struct.pack('<I', len(data))
    with open(path, 'wb') as f:
        f.write(hdr)
        f.write(data)


def main():
    out = sys.argv[1] if len(sys.argv) > 1 else 'irs'
    os.makedirs(out, exist_ok=True)
    for name in PRESETS:
        path = os.path.join(out, name + '.wav')
        write_wav(path, make_ir(name))
        print(f'{path}  ({PRESETS[name][0]:.2f} s)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
