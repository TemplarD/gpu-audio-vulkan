#!/usr/bin/env python3
"""Stereo test: 2-ch input, 2-ch IR, compare both channels with numpy."""
import numpy as np, struct, subprocess, sys, time, os

HERE = os.path.dirname(os.path.abspath(__file__))
SR = 48000
NIN = SR * 6
NIR = SR * 1

def write_wav_f32(path, x, sr=SR):
    x = np.asarray(x, dtype=np.float32)
    if x.ndim == 1: x = x[:, None]
    ch = x.shape[1]
    data = x.reshape(-1).tobytes()
    hdr = b'RIFF' + struct.pack('<I', 36 + len(data)) + b'WAVE'
    hdr += b'fmt ' + struct.pack('<IHHIIHH', 16, 3, ch, sr, sr * 4 * ch, 4 * ch, 32)
    hdr += b'data' + struct.pack('<I', len(data))
    open(path, 'wb').write(hdr + data)

def read_wav_f32(path):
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
                raise ValueError('unsupported')
            return x.reshape(-1, ch), sr
        pos += 8 + sz + (sz & 1)
    raise ValueError('bad wav')

rng = np.random.default_rng(11)
t = np.arange(NIN) / SR
L = 0.4*np.sin(2*np.pi*440*t) + 0.2*rng.standard_normal(NIN)
R = 0.4*np.sin(2*np.pi*523*t) + 0.2*rng.standard_normal(NIN)
x = np.stack([L, R], axis=1).astype(np.float32)

ti = np.arange(NIR) / SR
hL = (0.9*np.exp(-5.0*ti)*rng.standard_normal(NIR)).astype(np.float32)
hR = (0.9*np.exp(-7.0*ti)*rng.standard_normal(NIR)).astype(np.float32)
h = np.stack([hL, hR], axis=1)
h /= max(np.max(np.abs(hL)), np.max(np.abs(hR))) / 0.5

write_wav_f32('st_in.wav', x); write_wav_f32('st_ir.wav', h)

n = len(x) + len(h) - 1
nfft = 1 << int(np.ceil(np.log2(n)))
ref = np.stack([np.fft.irfft(np.fft.rfft(x[:,c], nfft)*np.fft.rfft(h[:,c], nfft), nfft)[:n]
                for c in range(2)], axis=1).astype(np.float32)

t0 = time.time()
r = subprocess.run(['./fft_conv','st_in.wav','st_ir.wav','st_out.wav'],
                   capture_output=True, text=True, cwd=os.path.dirname(os.path.abspath(__file__)))
print(r.stdout.strip())
if r.returncode: print(r.stderr[-2000:]); sys.exit(1)
out, sr = read_wav_f32(os.path.join(HERE, 'st_out.wav'))
m = min(len(out), len(ref))
for c in range(2):
    e = out[:m,c] - ref[:m,c]
    rms = float(np.sqrt(np.mean(e**2)))
    snr = 20*np.log10(np.sqrt(np.mean(ref[:m,c]**2))/(rms+1e-12))
    print(f"ch{c}: rms_err={rms:.3e} SNR={snr:.1f} dB")
print("OK" if all(abs(np.max(np.abs(out[:m,c]-ref[:m,c]))) < 1e-3 for c in range(2)) else "ПРОВАЛ")
