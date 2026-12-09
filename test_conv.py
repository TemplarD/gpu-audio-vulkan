#!/usr/bin/env python3
"""Generate test WAVs, run GPU FFT convolution, compare with numpy reference."""
import numpy as np, struct, subprocess, sys, time, os

HERE = os.path.dirname(os.path.abspath(__file__))
SR = 48000
NIN = SR * 6      # 6 s input
NIR = SR * 1      # 1 s impulse response

def write_wav_f32(path, x, sr=SR):
    x = np.asarray(x, dtype=np.float32).ravel()
    data = x.tobytes()
    hdr = b'RIFF' + struct.pack('<I', 36 + len(data)) + b'WAVE'
    hdr += b'fmt ' + struct.pack('<IHHIIHH', 16, 3, 1, sr, sr * 4, 4, 32)
    hdr += b'data' + struct.pack('<I', len(data))
    open(path, 'wb').write(hdr + data)

def read_wav_f32(path):
    b = open(path, 'rb').read()
    assert b[:4] == b'RIFF' and b[8:12] == b'WAVE'
    pos = 12
    while pos + 8 <= len(b):
        cid = b[pos:pos+4]; sz = struct.unpack('<I', b[pos+4:pos+8])[0]
        if cid == b'fmt ':
            fmt, ch, sr, br, ba, bits = struct.unpack('<HHIIHH', b[pos+8:pos+24])
        elif cid == b'data':
            data = b[pos+8:pos+8+sz]
            if fmt == 3 and bits == 32:
                return np.frombuffer(data, dtype='<f4').copy(), sr, ch
            elif fmt == 1 and bits == 16:
                return np.frombuffer(data, dtype='<i2').astype(np.float32) / 32768.0, sr, ch
        pos += 8 + sz + (sz & 1)
    raise ValueError('bad wav')

rng = np.random.default_rng(7)
t = np.arange(NIN) / SR
x = 0.45 * np.sin(2*np.pi*440*t) + 0.25 * np.sin(2*np.pi*1234*t) + 0.03 * rng.standard_normal(NIN)
x = np.clip(x, -1, 1).astype(np.float32)

ti = np.arange(NIR) / SR
h = (0.9 * np.exp(-6.0 * ti) * rng.standard_normal(NIR)).astype(np.float32)
h /= np.max(np.abs(h)) / 0.5

write_wav_f32('test_in.wav', x)
write_wav_f32('test_ir.wav', h)

# numpy reference (FFT convolution)
n = len(x) + len(h) - 1
nfft = 1 << int(np.ceil(np.log2(n)))
ref = np.fft.irfft(np.fft.rfft(x, nfft) * np.fft.rfft(h, nfft), nfft)[:n].astype(np.float32)

t0 = time.time()
r = subprocess.run(['./fft_conv', 'test_in.wav', 'test_ir.wav', 'test_out.wav'],
                   capture_output=True, text=True, cwd=os.path.dirname(os.path.abspath(__file__)))
dt = time.time() - t0
print(r.stdout.strip())
if r.returncode != 0:
    print(r.stderr[-3000:]); sys.exit(1)

out, sr2, ch2 = read_wav_f32(os.path.join(HERE, 'test_out.wav'))
m = min(len(out), len(ref))
out, ref = out[:m], ref[:m]
err = out - ref
rms = float(np.sqrt(np.mean(err**2)))
peak = float(np.max(np.abs(ref)))
snr = 20*np.log10(np.sqrt(np.mean(ref**2)) / (rms + 1e-12))
print(f"frames: gpu={len(out)} ref={n}  rms_err={rms:.3e}  peak={peak:.3f}  SNR={snr:.1f} dB  wall={dt:.2f}s")
print("OK" if snr > 60 else "ПРОВАЛ (SNR < 60 dB)")
