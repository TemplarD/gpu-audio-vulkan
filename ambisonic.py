#!/usr/bin/python3
"""First-order ambisonics (FOA) helpers for GPU Reverb.

B-format is (W, X, Y, Z), SN3D-ish:
  W = mono * 1/sqrt(2)
  X = mono * cos(az) * cos(el)   (front)
  Y = mono * sin(az) * cos(el)   (right)
  Z = mono * sin(el)             (up)

The module is deliberately dependency-free (numpy only) and works offline or
with streamed chunks. It is the FOA building block for a future HOA/scene-v2
renderer.
"""
import math
import numpy as np


def encode_foa(mono, az=0.0, el=0.0, gain=1.0):
    """Encode a mono signal (N,) or (N,1) to (N,4) FOA."""
    x = np.asarray(mono, dtype=np.float32).reshape(-1) * float(gain)
    w = x * (1.0 / math.sqrt(2.0))
    c = math.cos(float(el))
    return np.stack((w, x * math.cos(float(az)) * c,
                     x * math.sin(float(az)) * c,
                     x * math.sin(float(el))), axis=1)


def rotate_foa(b, yaw):
    """Rotate a first-order B-format scene around Z (yaw radians)."""
    b = np.asarray(b, dtype=np.float32)
    if b.ndim != 2 or b.shape[1] != 4:
        raise ValueError('expected (N,4) FOA')
    c, s = math.cos(float(yaw)), math.sin(float(yaw))
    out = b.copy()
    out[:, 1] = b[:, 1] * c + b[:, 2] * s
    out[:, 2] = -b[:, 1] * s + b[:, 2] * c
    return out


def decode_stereo(b, speaker_az=(-30.0, 30.0)):
    """Decode FOA to a stereo pair using two virtual cardioid speakers."""
    b = np.asarray(b, dtype=np.float32)
    if b.ndim != 2 or b.shape[1] != 4:
        raise ValueError('expected (N,4) FOA')
    w, x, y, z = b[:, 0], b[:, 1], b[:, 2], b[:, 3]
    out = np.empty((b.shape[0], 2), dtype=np.float32)
    for k, az in enumerate(speaker_az):
        a = math.radians(float(az))
        out[:, k] = 0.5 * (w + x * math.cos(a) + y * math.sin(a))
    return out


def decode_quad(b):
    """Decode FOA to four horizontal virtual speakers (FL, FR, RL, RR)."""
    b = np.asarray(b, dtype=np.float32)
    w, x, y, _ = b[:, 0], b[:, 1], b[:, 2], b[:, 3]
    out = np.empty((b.shape[0], 4), dtype=np.float32)
    for k, az in enumerate((-45.0, 45.0, -135.0, 135.0)):
        a = math.radians(az)
        out[:, k] = 0.5 * (w + x * math.cos(a) + y * math.sin(a))
    return out


if __name__ == '__main__':
    import argparse
    ap = argparse.ArgumentParser(description='FOA encode/decode demo')
    ap.add_argument('--az', type=float, default=0.0)
    ap.add_argument('--el', type=float, default=0.0)
    ap.add_argument('--seconds', type=float, default=1.0)
    args = ap.parse_args()
    t = np.arange(int(48000 * args.seconds), dtype=np.float32) / 48000
    mono = np.sin(2 * math.pi * 440 * t).astype(np.float32)
    b = encode_foa(mono, args.az, args.el)
    st = decode_stereo(b)
    print('mono', mono.shape, 'foa', b.shape, 'stereo', st.shape)
    print('energy', float(np.mean(b * b)), 'stereo L/R',
          float(np.sqrt(np.mean(st[:, 0] ** 2))),
          float(np.sqrt(np.mean(st[:, 1] ** 2))))
