#!/usr/bin/python3
"""Live 3D UDP pan smoke test (right/left source)."""
import os, socket, subprocess, threading, time
import numpy as np

ir = os.path.expanduser('~/.local/share/gpu-audio/irs/medium_room.wav')
if not os.path.exists(ir):
    ir = os.path.join(os.path.dirname(__file__), 'test_ir.wav')
if not os.path.exists(ir):
    raise SystemExit('no IR for test')
x = (np.random.default_rng(5).standard_normal(4800 * 2) * 0.05).astype('<f4')
x = np.repeat(x, 2)


def run(pos):
    p = subprocess.Popen(['./fft_stream', ir, '--channels', '2', '--pos-udp', '9097'],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    def send():
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        for _ in range(30):
            s.sendto(pos.encode(), ('127.0.0.1', 9097))
            time.sleep(0.005)
    threading.Thread(target=send, daemon=True).start()
    out, err = p.communicate(x.tobytes(), timeout=20)
    y = np.frombuffer(out, dtype='<f4').reshape(-1, 2)
    assert p.returncode == 0 and np.isfinite(y).all()
    return float(np.sqrt((y[:, 0] ** 2).mean())), float(np.sqrt((y[:, 1] ** 2).mean()))

l1, r1 = run('1 1 0')
l2, r2 = run('-1 1 0')
assert r1 > l1 * 1.5, (l1, r1)
assert l2 > r2 * 1.5, (l2, r2)
print(f'live3d OK: right L/R {l1:.4f}/{r1:.4f}, left {l2:.4f}/{r2:.4f}')
