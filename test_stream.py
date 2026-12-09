#!/usr/bin/env python3
"""Streaming test: pipe raw f32le through fft_stream, compare with offline result."""
import numpy as np, os, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE = os.path.join(HERE, 'fft_stream')

def read_wav_f32(path):
    b = open(path, 'rb').read(); pos = 12; fmt = ch = sr = bits = 0
    while pos + 8 <= len(b):
        cid = b[pos:pos+4]; sz = int.from_bytes(b[pos+4:pos+8], 'little')
        if cid == b'fmt ':
            fmt, ch, sr, br, ba, bits = (int.from_bytes(b[pos+8:pos+10], 'little'),
                int.from_bytes(b[pos+10:pos+12], 'little'), int.from_bytes(b[pos+12:pos+16], 'little'),
                0, 0, int.from_bytes(b[pos+22:pos+24], 'little'))
        elif cid == b'data':
            return np.frombuffer(b[pos+8:pos+8+sz], dtype='<f4').copy(), sr
        pos += 8 + sz + (sz & 1)
    raise ValueError

x, sr = read_wav_f32(os.path.join(HERE, 'test_in.wav'))
h, _ = read_wav_f32(os.path.join(HERE, 'test_ir.wav'))
x = x[:, 0] if x.ndim > 1 else x

# reference
n = len(x) + len(h) - 1
nfft = 1 << int(np.ceil(np.log2(n)))
ref = np.fft.irfft(np.fft.rfft(x, nfft) * np.fft.rfft(h, nfft), nfft)[:n]

raw = x.astype('<f4').tobytes()
t0 = time.time()
p = subprocess.run([ENGINE, os.path.join(HERE, 'test_ir.wav')],
                   input=raw, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
dt = time.time() - t0
if p.returncode:
    print(p.stderr.decode()[-2000:]); sys.exit(1)

y = np.frombuffer(p.stdout, dtype='<f4')
m = min(len(y), len(ref))
err = y[:m] - ref[:m]
rms = float(np.sqrt(np.mean(err**2)))
snr = 20*np.log10(np.sqrt(np.mean(ref[:m]**2)) / (rms + 1e-12))
print(p.stderr.decode().strip())
print(f"out frames: {len(y)} (ref {n}); compared {m}")
print(f"rms_err={rms:.3e}  SNR={snr:.1f} dB  wall={dt:.2f}s  audio={len(x)/sr:.1f}s  RTF={dt/(len(x)/sr):.3f}")
print("OK" if snr > 100 else "ПРОВАЛ")
