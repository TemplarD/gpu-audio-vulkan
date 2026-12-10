#!/usr/bin/env python3
"""Validation: events3d places events at the requested times."""
import json, os, shutil, subprocess, sys, tempfile
import numpy as np
import scene3d as s3

SR = 48000
HERE = os.path.dirname(os.path.abspath(__file__))


def main():
    d = tempfile.mkdtemp(dir=HERE)
    try:
        click = np.zeros(2400, np.float32); click[0] = 1.0
        s3.write_wav_f32(os.path.join(d, 'click.wav'), click, SR)
        ir = np.zeros(SR, np.float32); ir[0] = 1.0
        s3.write_wav_f32(os.path.join(d, 'ir.wav'), ir, SR)
        times = [0.25, 0.75, 1.25]
        scene = {
            'output': os.path.join(d, 'events.wav'),
            'duration': 1.8,
            'default_ir': os.path.join(d, 'ir.wav'),
            'events': [{'t': t, 'input': os.path.join(d, 'click.wav'),
                        'pos': [-1 + 2 * i, 1]} for i, t in enumerate(times)],
        }
        path = os.path.join(d, 'events.json')
        json.dump(scene, open(path, 'w'))
        r = subprocess.run([sys.executable, os.path.join(HERE, 'events3d.py'), path],
                           capture_output=True, text=True)
        if r.returncode != 0:
            print(r.stdout, r.stderr); return 1
        y, sr = s3.read_wav(scene['output'])
        for t in times:
            a = int(round(t * sr))
            seg = np.abs(y[a:a + 240, 0])
            peak = a + int(np.argmax(seg))
            if abs(peak - a) > 2 or seg.max() < 0.01:
                print(f'FAIL: event at {t}s peak {peak/sr:.4f}s'); return 1
        print(f'events OK: {len(times)} events at {times} s, {len(y)} frames, {sr} Hz')
        return 0
    finally:
        shutil.rmtree(d, ignore_errors=True)


if __name__ == '__main__':
    sys.exit(main())
