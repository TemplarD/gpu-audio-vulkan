#!/usr/bin/env python3
"""Test 3D scene: 3 sources in different positions, verify panning per time window."""
import json, os, struct, subprocess, sys, tempfile
import numpy as np

SR = 48000
HERE = os.path.dirname(os.path.abspath(__file__))

def write_wav(path, x, sr=SR):
    x = np.asarray(x, dtype=np.float32)
    if x.ndim == 1: x = x[:, None]
    ch = x.shape[1]; data = x.reshape(-1).tobytes()
    hdr = b'RIFF' + struct.pack('<I', 36+len(data)) + b'WAVE'
    hdr += b'fmt ' + struct.pack('<IHHIIHH', 16, 3, ch, sr, sr*4*ch, 4*ch, 32)
    hdr += b'data' + struct.pack('<I', len(data))
    open(path, 'wb').write(hdr + data)

def read_wav(path):
    b = open(path, 'rb').read(); pos = 12; fmt=ch=sr=bits=0
    while pos+8 <= len(b):
        cid = b[pos:pos+4]; sz = struct.unpack('<I', b[pos+4:pos+8])[0]
        if cid == b'fmt ': fmt,ch,sr,br,ba,bits = struct.unpack('<HHIIHH', b[pos+8:pos+24])
        elif cid == b'data':
            x = np.frombuffer(b[pos+8:pos+8+sz], dtype='<f4').copy()
            return x.reshape(-1, ch), sr
        pos += 8+sz+(sz & 1)
    raise ValueError

rng = np.random.default_rng(5)
dur = 6.0
N = int(SR*dur)
t = np.arange(N)/SR

def burst(freq, start, length):
    x = np.zeros(N, dtype=np.float32)
    n0, n1 = int(start*SR), int((start+length)*SR)
    tt = np.arange(n1-n0)/SR
    env = np.exp(-2.0*tt)
    x[n0:n1] = (0.5*np.sin(2*np.pi*freq*tt)*env).astype(np.float32)
    return x

inputs = {
    'left.wav':  burst(300, 0.2, 1.2),
    'right.wav': burst(900, 1.8, 1.2),
    'center.wav':burst(600, 3.4, 1.2),
}
for name, x in inputs.items():
    write_wav(os.path.join(HERE, name), x)

# IR: короткий "комната"
ti = np.arange(int(0.8*SR))/SR
ir = (np.exp(-8*ti)*rng.standard_normal(len(ti))).astype(np.float32)
ir /= np.max(np.abs(ir))/0.4
write_wav(os.path.join(HERE, 'room.wav'), ir)

scene = {
    'output': os.path.join(HERE, 'scene_out.wav'),
    'listener': [0.0, 0.0],
    'sources': [
        {'input': os.path.join(HERE, 'left.wav'),  'ir': os.path.join(HERE, 'room.wav'), 'pos': [-3.0, 1.0]},
        {'input': os.path.join(HERE, 'right.wav'), 'ir': os.path.join(HERE, 'room.wav'), 'pos': [ 3.0, 1.0]},
        {'input': os.path.join(HERE, 'center.wav'),'ir': os.path.join(HERE, 'room.wav'), 'pos': [ 0.0, 2.0]},
    ],
}
js = os.path.join(HERE, 'scene.json')
json.dump(scene, open(js, 'w'), indent=1)

r = subprocess.run([sys.executable, os.path.join(HERE, 'scene3d.py'), js],
                   capture_output=True, text=True, cwd=HERE)
print(r.stdout.strip())
if r.returncode: print(r.stderr[-3000:]); sys.exit(1)

y, sr = read_wav(os.path.join(HERE, 'scene_out.wav'))
print('output', y.shape, sr)
def bal(t0, t1):
    a, b = int(t0*sr), int(t1*sr)
    eL = np.sqrt(np.mean(y[a:b,0]**2)); eR = np.sqrt(np.mean(y[a:b,1]**2))
    return eL, eR, (eL-eR)/(eL+eR+1e-12)
for name, (t0,t1) in [('left',(0.3,1.3)),('right',(1.9,2.9)),('center',(3.5,4.5))]:
    eL,eR,b = bal(t0,t1)
    print(f'{name:6s}: L={eL:.4f} R={eR:.4f} balance={b:+.2f}')
ok = True
eL,eR,b = bal(0.3,1.3);  ok &= b > 0.5
eL,eR,b = bal(1.9,2.9);  ok &= b < -0.5
eL,eR,b = bal(3.5,4.5);  ok &= abs(b) < 0.35
print('OK' if ok else 'ПРОВАЛ ПАНОРАМЫ')
