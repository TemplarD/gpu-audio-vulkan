#!/usr/bin/env python3
"""scene3d.py — 3D-аудио сцена поверх GPU FFT-свёртки (fft_conv).

Сцена (JSON):
{
  "output": "scene.wav",
  "sources": [
    {"input": "voice.wav", "ir": "room.wav", "pos": [-3.0, 1.0]},   # x,y в метрах
    {"input": "rain.wav",  "ir": "hrir_l.wav", "pos": [ 2.0, 2.0]}
  ]
}

Для каждого источника:
  - свёртка с IR на GPU (fft_conv);
  - затухание по расстоянию 1/(1+d/d0);
  - equal-power панорама по азимуту;
  - ITD (межушная задержка) ~ head_width/343 * sin(az);
  - суммирование в стереовыход.
"""
import json, math, os, struct, subprocess, sys, tempfile, time
import numpy as np

ENGINE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fft_conv')
SR = 48000
HEAD_WIDTH = 0.18      # м
SPEED_SOUND = 343.0    # м/с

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
    if x.ndim == 1: x = x[:, None]
    ch = x.shape[1]
    data = x.reshape(-1).tobytes()
    hdr = b'RIFF' + struct.pack('<I', 36 + len(data)) + b'WAVE'
    hdr += b'fmt ' + struct.pack('<IHHIIHH', 16, 3, ch, sr, sr*4*ch, 4*ch, 32)
    hdr += b'data' + struct.pack('<I', len(data))
    open(path, 'wb').write(hdr + data)

def process_source(src, tmpdir, idx):
    """GPU-свёртка одного источника -> (stereo ndarray, sr).

    Если заданы ir_l/ir_r — каждый канал сворачивается со своим IR
    (совместимо с HRTF-датасетами: левое/правое ухо).
    """
    ir_l = src.get('ir_l')
    ir_r = src.get('ir_r')
    if ir_l and ir_r:
        ql = os.path.join(tmpdir, f'src{idx}_l.wav')
        qr = os.path.join(tmpdir, f'src{idx}_r.wav')
        for ir, out in ((ir_l, ql), (ir_r, qr)):
            r = subprocess.run([ENGINE, src['input'], ir, out], capture_output=True, text=True)
            if r.returncode != 0:
                print(r.stderr[-1500:], file=sys.stderr); sys.exit(1)
        yl, sr = read_wav(ql)
        yr, _ = read_wav(qr)
        n = min(len(yl), len(yr))
        y = np.stack([yl[:n, 0], yr[:n, 0]], axis=1)
        return y, sr

    out = os.path.join(tmpdir, f'src{idx}.wav')
    r = subprocess.run([ENGINE, src['input'], src['ir'], out],
                       capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stderr[-1500:], file=sys.stderr)
        sys.exit(1)
    y, sr = read_wav(out)
    if y.shape[1] == 1:
        y = np.repeat(y, 2, axis=1)
    return y, sr

def spatialize(y, sr, pos, listener=(0.0, 0.0)):
    """Дистанция + equal-power панорама + ITD. pos=(x,y) в метрах, x вправо, y вперёд."""
    dx = pos[0] - listener[0]
    dy = pos[1] - listener[1]
    d = math.hypot(dx, dy)
    az = math.atan2(dx, max(dy, 1e-6))          # -pi/2..pi/2 (вправо положительно)
    g = 1.0 / (1.0 + d / 1.5)                    # distance attenuation
    # equal-power pan
    pan = (az + math.pi / 2) / math.pi           # 0..1
    gL = math.cos(pan * math.pi / 2) * g
    gR = math.sin(pan * math.pi / 2) * g
    # ITD: дальнее ухо задерживается
    itd = (HEAD_WIDTH / SPEED_SOUND) * math.sin(az)   # сек, >0 => правый ближе
    delay = itd * sr
    n = len(y)
    out = np.zeros_like(y)
    out[:, 0] = y[:, 0] * gL
    out[:, 1] = y[:, 1] * gR
    if delay >= 0:
        dly = int(round(delay))
        if dly > 0:
            out[dly:, 0] = y[:-dly, 0] * gL
    else:
        dly = int(round(-delay))
        if dly > 0:
            out[dly:, 1] = y[:-dly, 1] * gR
    return out

def main():
    if len(sys.argv) < 2:
        print('usage: scene3d.py scene.json'); return 1
    scene = json.load(open(sys.argv[1]))
    sources = scene['sources']
    out_path = scene.get('output', 'scene.wav')
    listener = tuple(scene.get('listener', [0.0, 0.0]))

    t0 = time.time()
    mix = None
    sr_out = None
    with tempfile.TemporaryDirectory(dir=os.path.dirname(os.path.abspath(__file__))) as tmp:
        for i, src in enumerate(sources):
            y, sr = process_source(src, tmp, i)
            if sr_out is None:
                sr_out = sr
            elif sr != sr_out:
                raise SystemExit('sample rates differ between sources')
            sp = spatialize(y, sr, tuple(src.get('pos', [0.0, 1.0])), listener)
            if mix is None:
                mix = sp
            else:
                m = min(len(mix), len(sp))
                mix = np.pad(mix, ((0, max(0, len(sp)-len(mix))), (0,0)))
                mix[:len(sp), :] += sp[:len(mix), :]
            d = math.hypot(src.get('pos',[0,0])[0], src.get('pos',[0,0])[1])
            print(f"source {i}: {os.path.basename(src['input'])} pos={src.get('pos')} "
                  f"dist={d:.2f} m -> {sp.shape[1]}ch {len(sp)} frames")
    if mix is None or sr_out is None:
        print('no sources'); return 1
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
