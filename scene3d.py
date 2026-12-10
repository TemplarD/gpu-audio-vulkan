#!/usr/bin/env python3
"""scene3d.py — 3D audio scene on top of GPU FFT convolution (fft_conv).

Scene JSON (v2):
{
  "output": "scene.wav",
  "listener": [0, 0],
  "walls": [[x1,y1,x2,y2], ...],          # optional occlusion geometry
  "sources": [
    {"input": "voice.wav", "ir": "room.wav", "pos": [-3, 1]},
    {"input": "rain.wav", "ir_l": "hrtf_l.wav", "ir_r": "hrtf_r.wav", "pos": [2, 2]},
    {"input": "car.wav", "hrtf": [{"az": -30, "ir_l": "...", "ir_r": "..."},
                                  {"az":  30, "ir_l": "...", "ir_r": "..."}],
     "pos": [2, 1]}
  ]
}

Per source:
  - GPU convolution with IR (single, per-ear, or interpolated HRTF pair);
  - distance attenuation 1/(1+d/1.5);
  - equal-power pan + ITD (or HRTF, which already carries direction);
  - occlusion: wall between listener and source -> gain + low-pass;
  - sum to stereo.
"""
import json, math, os, struct, subprocess, sys, tempfile, time
import numpy as np

ENGINE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fft_conv')
SR = 48000
HEAD_WIDTH = 0.18      # m
SPEED_SOUND = 343.0    # m/s


def read_wav(path):
    b = open(path, 'rb').read()
    pos = 12; fmt = ch = sr = bits = 0
    while pos + 8 <= len(b):
        cid = b[pos:pos+4]; sz = struct.unpack('<I', b[pos+4:pos+8])[0]
        if cid == b'fmt ':
            fmt, ch, sr, br, ba, bits = struct.unpack('<HHIIHH', b[pos+8:pos+24])
        elif cid == b'data':
            data = b[pos+8:pos+8+sz]
            if fmt == 3 and bits == 32:
                x = np.frombuffer(data, dtype='<f4').copy()
            elif fmt == 1 and bits == 16:
                x = np.frombuffer(data, dtype='<i2').astype(np.float32) / 32768.0
            else:
                raise ValueError(f'{path}: unsupported wav')
            return x.reshape(-1, ch), sr
        pos += 8 + sz + (sz & 1)
    raise ValueError('bad wav')


def write_wav_f32(path, x, sr):
    x = np.asarray(x, dtype=np.float32)
    if x.ndim == 1:
        x = x[:, None]
    ch = x.shape[1]
    data = x.reshape(-1).tobytes()
    hdr = b'RIFF' + struct.pack('<I', 36 + len(data)) + b'WAVE'
    hdr += b'fmt ' + struct.pack('<IHHIIHH', 16, 3, ch, sr, sr*4*ch, 4*ch, 32)
    hdr += b'data' + struct.pack('<I', len(data))
    open(path, 'wb').write(hdr + data)


def conv_pair(inp, ir_l, ir_r, tmp, tag):
    """Two GPU convolutions (left/right ear) -> stereo array."""
    ql = os.path.join(tmp, tag + '_l.wav')
    qr = os.path.join(tmp, tag + '_r.wav')
    for ir, out in ((ir_l, ql), (ir_r, qr)):
        r = subprocess.run([ENGINE, inp, ir, out], capture_output=True, text=True)
        if r.returncode != 0:
            print(r.stderr[-1500:], file=sys.stderr)
            sys.exit(1)
    yl, sr = read_wav(ql)
    yr, _ = read_wav(qr)
    n = min(len(yl), len(yr))
    return np.stack([yl[:n, 0], yr[:n, 0]], axis=1), sr


def process_source(src, tmpdir, idx, listener=(0.0, 0.0)):
    """GPU convolution -> (stereo ndarray, sr, used_hrtf)."""
    inp = src['input']
    pos = src.get('pos', [0.0, 1.0])
    az = math.degrees(math.atan2(pos[0] - listener[0], max(pos[1] - listener[1], 1e-6)))

    hrtf = src.get('hrtf')
    if hrtf:
        entries = sorted(hrtf, key=lambda e: e['az'])
        lo = hi = None
        for e in entries:
            if e['az'] <= az:
                lo = e
            if e['az'] >= az and hi is None:
                hi = e
        if lo is None:
            lo = hi = entries[0]
        elif hi is None:
            hi = entries[-1]
        if lo is hi or abs(hi['az'] - lo['az']) < 1e-6:
            w = [(lo, 1.0)]
        else:
            t = (az - lo['az']) / (hi['az'] - lo['az'])
            t = max(0.0, min(1.0, t))
            w = [(lo, 1.0 - t), (hi, t)]
        out = None
        sr = None
        for k, (e, wk) in enumerate(w):
            y, sr = conv_pair(inp, e['ir_l'], e['ir_r'], tmpdir, f'src{idx}_h{k}')
            out = y * wk if out is None else out + y * wk
        return out, sr, True

    if src.get('ir_l') and src.get('ir_r'):
        y, sr = conv_pair(inp, src['ir_l'], src['ir_r'], tmpdir, f'src{idx}')
        return y, sr, True

    out = os.path.join(tmpdir, f'src{idx}.wav')
    r = subprocess.run([ENGINE, inp, src['ir'], out], capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stderr[-1500:], file=sys.stderr)
        sys.exit(1)
    y, sr = read_wav(out)
    if y.shape[1] == 1:
        y = np.repeat(y, 2, axis=1)
    return y, sr, False


def seg_hit(p1, p2, q1, q2):
    """Segment p1-p2 intersects q1-q2 (2D)."""
    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])
    d1 = cross(q1, q2, p1)
    d2 = cross(q1, q2, p2)
    d3 = cross(p1, p2, q1)
    d4 = cross(p1, p2, q2)
    return ((d1 > 0) != (d2 > 0)) and ((d3 > 0) != (d4 > 0))


def blocked(listener, pos, walls):
    for w in walls or []:
        q1 = (w[0], w[1]); q2 = (w[2], w[3])
        if seg_hit(listener, pos, q1, q2):
            return True
    return False


def lowpass_stereo(y, sr, cutoff):
    a = 1.0 - math.exp(-2.0 * math.pi * cutoff / sr)
    out = np.empty_like(y)
    st = np.zeros(y.shape[1])
    for i in range(len(y)):
        st += a * (y[i] - st)
        out[i] = st
    return out


def spatialize(y, sr, pos, listener=(0.0, 0.0), hrtf=False, walls=None):
    dx = pos[0] - listener[0]
    dy = pos[1] - listener[1]
    d = math.hypot(dx, dy)
    az = math.atan2(dx, max(dy, 1e-6))
    g = 1.0 / (1.0 + d / 1.5)

    if hrtf:
        # HRTF already encodes direction: distance gain only, no pan/ITD
        out = y * g
    else:
        pan = (az + math.pi / 2) / math.pi
        gL = math.cos(pan * math.pi / 2) * g
        gR = math.sin(pan * math.pi / 2) * g
        out = np.zeros_like(y)
        out[:, 0] = y[:, 0] * gL
        out[:, 1] = y[:, 1] * gR
        itd = (HEAD_WIDTH / SPEED_SOUND) * math.sin(az)
        delay = itd * sr
        if delay >= 0:
            dly = int(round(delay))
            if 0 < dly < len(y):
                out[dly:, 0] = y[:-dly, 0] * gL
        else:
            dly = int(round(-delay))
            if 0 < dly < len(y):
                out[dly:, 1] = y[:-dly, 1] * gR

    if blocked(listener, pos, walls):
        out = lowpass_stereo(out, sr, 900.0) * 0.45
    return out


def main():
    if len(sys.argv) < 2:
        print('usage: scene3d.py scene.json')
        return 1
    scene = json.load(open(sys.argv[1]))
    sources = scene['sources']
    out_path = scene.get('output', 'scene.wav')
    listener = tuple(scene.get('listener', [0.0, 0.0]))
    walls = scene.get('walls', [])

    t0 = time.time()
    mix = None
    sr_out = None
    with tempfile.TemporaryDirectory(dir=os.path.dirname(os.path.abspath(__file__))) as tmp:
        for i, src in enumerate(sources):
            y, sr, used_hrtf = process_source(src, tmp, i, listener)
            if sr_out is None:
                sr_out = sr
            elif sr != sr_out:
                raise SystemExit('sample rates differ between sources')
            sp = spatialize(y, sr, tuple(src.get('pos', [0.0, 1.0])), listener,
                            hrtf=used_hrtf, walls=walls)
            if mix is None:
                mix = sp
            else:
                pad = max(0, len(sp) - len(mix))
                mix = np.pad(mix, ((0, pad), (0, 0)))
                mix[:len(sp), :] += sp[:len(mix), :]
            pos = src.get('pos', [0, 0])
            d = math.hypot(pos[0] - listener[0], pos[1] - listener[1])
            occ = ' OCCLUDED' if blocked(listener, tuple(pos), walls) else ''
            print(f"source {i}: {os.path.basename(src['input'])} pos={pos} "
                  f"dist={d:.2f} m{' hrtf' if used_hrtf else ''}{occ} -> {sp.shape[1]}ch {len(sp)} frames")
    if mix is None or sr_out is None:
        print('no sources')
        return 1
    peak = float(np.max(np.abs(mix)))
    if peak > 0.999:
        mix *= 0.999 / peak
        print(f"normalized (peak was {peak:.3f})")
    write_wav_f32(out_path, mix, sr_out)
    print(f"wrote {out_path}: {mix.shape[0]} frames, {mix.shape[1]} ch @ {sr_out} Hz, "
          f"wall {time.time()-t0:.2f} s")
    return 0


if __name__ == '__main__':
    sys.exit(main())
