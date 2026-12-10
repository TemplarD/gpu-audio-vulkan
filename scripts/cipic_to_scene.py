#!/usr/bin/python3
"""Convert one CIPIC subject's .mat HRIRs into a scene3d HRTF index.

Usage:
  PYTHONPATH=/path/to/scipy python3 scripts/cipic_to_scene.py \
      --mat ~/.local/share/gpu-audio/hrtf/standard_hrir_database/subject_003/hrir_final.mat \
      --out ~/.local/share/gpu-audio/hrtf/wav/subject_003

Requires scipy (`pip install --target ... scipy` or system python3-scipy).
CIPIC stores 25 azimuths x 50 elevations x 200 taps at 44.1 kHz.
"""
import argparse, json, os, struct, wave
import numpy as np
try:
    from scipy.io import loadmat
except Exception as e:
    raise SystemExit(f'scipy is required: {e}')

AZ = [-80, -65, -55, -45, -40, -35, -30, -25, -20, -15, -10, -5, 0,
      5, 10, 15, 20, 25, 30, 35, 40, 45, 55, 65, 80]
EL = [-45, -39, -34, -29, -24, -19, -14, -9, -4, 1, 6, 12, 18, 24, 30,
      36, 42, 48, 54, 60, 66, 72, 78, 84, 90, 96, 102, 108, 114, 120,
      126, 132, 138, 144, 150, 156, 162, 168, 174, 180, 186, 192, 198,
      204, 210, 216, 222, 228, 234, 240]
SR = 44100


def write_wav(path, x):
    x = np.asarray(x, dtype='<f4').reshape(-1)
    with wave.open(path, 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(4)
        w.setframerate(SR)
        w.writeframes(x.tobytes())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--mat', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--subject', default='')
    args = ap.parse_args()
    m = loadmat(args.mat)
    left, right = m['hrir_l'], m['hrir_r']
    if left.shape[:2] != (len(AZ), len(EL)):
        raise SystemExit(f'unexpected CIPIC shape {left.shape}')
    os.makedirs(args.out, exist_ok=True)
    subject = args.subject or os.path.basename(os.path.dirname(args.mat))
    entries = []
    for i, az in enumerate(AZ):
        for j, el in enumerate(EL):
            name = f'{subject}_az{az:+03d}_el{el:+03d}'
            lp = os.path.join(args.out, name + '_l.wav')
            rp = os.path.join(args.out, name + '_r.wav')
            write_wav(lp, left[i, j, :])
            write_wav(rp, right[i, j, :])
            entries.append({'az': az, 'el': el, 'ir_l': os.path.abspath(lp),
                            'ir_r': os.path.abspath(rp)})
    index = os.path.join(args.out, 'hrtf_index.json')
    with open(index, 'w') as f:
        json.dump({'subject': subject, 'rate': SR, 'hrtf': entries}, f, indent=1)
    print(f'{len(entries)} pairs -> {args.out}')
    print(f'index: {index}')


if __name__ == '__main__':
    main()
