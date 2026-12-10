#!/usr/bin/env python3
"""3D geometry / HRTF interpolation / occlusion checks."""
import math, os, shutil, sys, tempfile
import numpy as np
import scene3d as s3

SR = 48000
HERE = os.path.dirname(os.path.abspath(__file__))


def main():
    # angles: front, right, left, elevation, distance
    for pos, want in [((0, 1, 0), (0, 0, 1)), ((1, 0, 0), (90, 0, 1)),
                      ((-1, 0, 0), (-90, 0, 1)), ((0, 1, 1), (0, 45, math.sqrt(2)))]:
        az, el, d = s3.angles(pos, (0, 0, 0))
        if abs(az - want[0]) > 1e-3 or abs(el - want[1]) > 1e-3 or abs(d - want[2]) > 1e-3:
            print('FAIL angles', pos, (az, el, d), want); return 1
    print('angles OK')

    entries = [
        {'az': -30, 'el': 0, 'ir_l': 'a', 'ir_r': 'a'},
        {'az': 30, 'el': 0, 'ir_l': 'a', 'ir_r': 'a'},
        {'az': 0, 'el': 45, 'ir_l': 'a', 'ir_r': 'a'},
    ]
    w = s3.hrtf_weights(entries, 0, 40)
    if abs(sum(x for _, x in w) - 1.0) > 1e-6 or w[0][0] is not entries[2]:
        print('FAIL weights', [(e['az'], e['el'], x) for e, x in w]); return 1
    print('hrtf weights OK:', [(e['az'], e['el'], round(x, 3)) for e, x in w])

    if not s3.blocked((0, 0), (0, 2), [[-1, 1, 1, 1]]):
        print('FAIL occlusion geometry'); return 1
    print('occlusion geometry OK')

    d = tempfile.mkdtemp(dir=HERE)
    try:
        x = (0.05 * np.random.default_rng(5).standard_normal(SR)).astype(np.float32)
        s3.write_wav_f32(os.path.join(d, 'n.wav'), x, SR)
        ir = os.path.join(HERE, 'test_ir.wav')
        hrtf = []
        for az in (-60, 0, 60):
            for el in (-30, 30):
                hrtf.append({'az': az, 'el': el, 'ir_l': ir, 'ir_r': ir})
        src = {'input': os.path.join(d, 'n.wav'), 'hrtf': hrtf, 'pos': [0.5, 2, 1]}
        y, sr, used = s3.process_source(src, d, 0, (0, 0, 0))
        if not used or y.shape[1] != 2 or not np.isfinite(y).all() or np.max(np.abs(y)) < 1e-4:
            print('FAIL hrtf convolution', y.shape, used); return 1
        print('hrtf 3D convolution OK:', y.shape, 'peak', round(float(np.max(np.abs(y))), 3))
    finally:
        shutil.rmtree(d, ignore_errors=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
