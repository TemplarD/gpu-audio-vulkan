#!/usr/bin/env python3
"""ambience_stream.py — endless procedural stereo ambience to stdout (raw f32).

Usage:
  python3 ambience_stream.py --scene forest | \
    pw-play --target gpu_reverb --rate 48000 --channels 2 --format f32 -

Unlike ambience_*.wav (fixed 30 s), this keeps synthesizing new chunks, so the
bed never repeats exactly. Used by the GUI "∞ Live bed" toggle and MCP.
"""
import argparse, os, signal, sys
import numpy as np
import gen_ambience as ga

SR = 48000


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--scene', default='forest', choices=sorted(ga.SCENES))
    ap.add_argument('--chunk', type=float, default=4.0, help='seconds per generated chunk')
    ap.add_argument('--seed', type=int, default=7)
    ap.add_argument('--level', type=float, default=0.10, help='target RMS')
    args = ap.parse_args()
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    out = sys.stdout.buffer
    n = 0
    try:
        while True:
            rng = np.random.default_rng(args.seed + n * 131)
            L, R = ga.SCENES[args.scene](args.chunk, rng)
            # crossfade edges (small dip avoids a hard click at chunk joins)
            ga.fade(L, 0.02); ga.fade(R, 0.02)
            rms = float(np.sqrt((L * L + R * R).mean() / 2.0)) or 1e-9
            g = args.level / rms
            x = np.stack([L * g, R * g], axis=1).astype('<f4')
            np.clip(x, -0.98, 0.98, out=x)
            out.write(x.tobytes())
            out.flush()
            n += 1
    except (BrokenPipeError, KeyboardInterrupt):
        return 0


if __name__ == '__main__':
    sys.exit(main())
