#!/usr/bin/env python3
"""Stereo streaming test: two channels through fft_stream --channels 2."""
import numpy as np, struct, subprocess, sys, os, time

HERE = os.path.dirname(os.path.abspath(__file__))
SR = 48000

def write_wav(path, x, sr=SR):
    x = np.asarray(x, dtype=np.float32)
    if x.ndim == 1: x = x[:, None]
    ch = x.shape[1]; data = x.reshape(-1).tobytes()
    hdr = b'RIFF' + struct.pack('<I', 36 + len(data)) + b'WAVE'
    hdr += b'fmt ' + struct.pack('<IHHIIHH', 16, 3, ch, sr, sr*4*ch, 4*ch, 32)
    hdr += b'data' + struct.pack('<I', len(data))
    open(path, 'wb').write(hdr + data)

def read_wav(path):
    b = open(path, 'rb').read(); pos = 12; fmt = ch = sr = bits = 0
    while pos + 8 <= len(b):
        cid = b[pos:pos+4]; sz = struct.unpack('<I', b[pos+4:pos+8])[0]
        if cid == b'fmt ':
            fmt, ch, sr, br, ba, bits = struct.unpack('<HHIIHH', b[pos+8:pos+24])
        elif cid == b'data':
            return np.frombuffer(b[pos+8:pos+8+sz], dtype='<f4').copy().reshape(-1, ch), sr
        pos += 8 + sz + (sz & 1)
    raise ValueError

rng = np.random.default_rng(21)
N = SR * 6
t = np.arange(N) / SR
x = np.stack([0.4*np.sin(2*np.pi*440*t) + 0.05*rng.standard_normal(N),
              0.4*np.sin(2*np.pi*660*t) + 0.05*rng.standard_normal(N)], axis=1).astype(np.float32)
ti = np.arange(SR) / SR
h = np.stack([(np.exp(-6*ti)*rng.standard_normal(SR)).astype(np.float32),
              (np.exp(-4*ti)*rng.standard_normal(SR)).astype(np.float32)], axis=1)
h /= max(np.max(np.abs(h[:,0])), np.max(np.abs(h[:,1]))) / 0.5
write_wav(os.path.join(HERE, 'st2_in.wav'), x)
write_wav(os.path.join(HERE, 'st2_ir.wav'), h)

p = subprocess.run([os.path.join(HERE, 'fft_stream'), os.path.join(HERE, 'st2_ir.wav'), '--channels', '2'],
                   input=x.astype('<f4').tobytes(), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
if p.returncode:
    print(p.stderr.decode()[-2000:]); sys.exit(1)
y = np.frombuffer(p.stdout, dtype='<f4').reshape(-1, 2)
n = len(x) + len(h) - 1
nfft = 1 << int(np.ceil(np.log2(n)))
ok = True
for c in range(2):
    ref = np.fft.irfft(np.fft.rfft(x[:,c], nfft) * np.fft.rfft(h[:,c], nfft), nfft)[:n]
    m = min(len(y), len(ref)); e = y[:m, c] - ref[:m]
    snr = 20*np.log10(np.sqrt(np.mean(ref[:m]**2)) / (np.sqrt(np.mean(e**2)) + 1e-12))
    print(f"ch{c}: frames={len(y)} SNR={snr:.1f} dB")
    ok &= snr > 100
print(p.stderr.decode().strip().splitlines()[-1])
print("OK" if ok else "ПРОВАЛ")
