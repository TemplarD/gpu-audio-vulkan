#!/usr/bin/env python3
"""Boundary tests for fft_stream effects: 0/max values, mono/stereo, guard."""
import os, subprocess, sys
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
IR = os.path.join(HERE, 'irs', 'medium_room.wav')
SR = 48000


def run(args, x, channels):
    p = subprocess.run([os.path.join(HERE, 'fft_stream'), IR, '--channels', str(channels)] + args,
                       input=x.astype('<f4').tobytes(), stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, timeout=30)
    y = np.frombuffer(p.stdout, dtype='<f4')
    return p, y


def main():
    rng = np.random.default_rng(11)
    mono = (0.08 * rng.standard_normal(SR)).astype(np.float32)
    stereo = np.repeat(mono, 2)
    cases = [
        ['--mix', '0'], ['--mix', '1'], ['--gain', '0'], ['--gain', '3'],
        ['--lowcut', '0'], ['--lowcut', '500'], ['--highcut', '0'], ['--highcut', '20000'],
        ['--width', '0'], ['--width', '2'],
        ['--delay', '0'], ['--delay', '300', '--feedback', '0'],
        ['--delay', '300', '--feedback', '0.9'], ['--delay', '300', '--feedback', '0.9', '--pingpong'],
        ['--drive', '0'], ['--drive', '1'], ['--ring', '0'], ['--ring', '60'],
        ['--tremolo', '0'], ['--tremolo', '12'],
        ['--mix', '0.35', '--gain', '0.8', '--lowcut', '80', '--highcut', '16000',
         '--width', '1.2', '--delay', '120', '--feedback', '0.3', '--limit', '--guard'],
        ['--mix', '1', '--gain', '3', '--delay', '300', '--feedback', '0.9', '--limit'],
        ['--limit', '--guard', '--warmup', '2'],
    ]
    bad = 0
    for ch, sig in ((1, mono), (2, stereo)):
        for args in cases:
            p, y = run(args, sig, ch)
            finite = bool(np.isfinite(y).all()) if len(y) else False
            peak = float(np.max(np.abs(y))) if len(y) else 0.0
            ok = p.returncode == 0 and finite and len(y) >= len(sig) - 1024
            if '--limit' in args and peak > 1.01:
                ok = False
            # guard must not mute a normal, moderate signal
            if '--guard' in args and peak < 1e-3:
                ok = False
            print(f'{"OK" if ok else "FAIL"} ch={ch} {" ".join(args)} rc={p.returncode} '
                  f'len={len(y)} peak={peak:.3f}')
            if not ok:
                bad += 1
                print('  stderr:', p.stderr.decode()[-400:])
    # hot signal: guard must attenuate/mute, not overflow
    hot = np.repeat((3.0 * np.sin(2 * np.pi * 440 * np.arange(SR) / SR)).astype(np.float32), 2)
    p, y = run(['--mix', '1', '--gain', '1', '--guard', '--limit'], hot, 2)
    peak = float(np.max(np.abs(y))) if len(y) else 0
    guard = b'GUARD' in p.stderr
    ok = p.returncode == 0 and bool(np.isfinite(y).all()) and guard and peak <= 1.01
    print(f'{"OK" if ok else "FAIL"} hot guard: peak={peak:.3f} guard={guard}')
    print('FAILURES:', bad + (0 if ok else 1))
    return 1 if bad or not ok else 0


if __name__ == '__main__':
    sys.exit(main())
