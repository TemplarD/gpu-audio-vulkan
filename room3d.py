#!/usr/bin/python3
"""room3d.py — 3D audio room format, propagation, trajectories and renderer.

Room JSON (version 1):
{
  "version": 1, "name": "Studio",
  "room": {"size": [8, 6, 3], "ir": "medium_room.wav",
           "walls": [[x1,y1,x2,y2,z0,z1], ...]},
  "medium": {"preset": "air", "absorption_db_m": 0.02, "lp_hz": 18000,
             "scatter": 0.0},
  "listeners": [{"id": "L1", "pos": [2, 2, 1.6], "yaw": 0, "gain": 1.0,
                 "output": "l1.wav"}],
  "profiles": {"dry": {"ir": "", "mix": 0.2, "lowcut": 80, "highcut": 0,
                       "delay": 0, "feedback": 0, "drive": 0, "ring": 0,
                       "tremolo": 0, "width": 1.0, "gain": 1.0, "limiter": 1}},
  "sources": [{"id": "s1", "kind": "tone", "input": "tone:440",
               "pos": [1, 1, 1.4], "gain": 0.5, "profile": "dry",
               "loop": true, "trajectory": [{"t": 0, "pos": [1,1,1.4]},
                                             {"t": 2, "pos": [4,4,1.4]}]}],
  "duration": 6.0
}

Coordinates: x right, y forward, z up (metres).  Media: air, helium, co2,
methane, water, or a custom gas/liquid.  Effects are applied by Python/numpy
in this offline renderer; the live PipeWire/ALSA engine is separate.
"""
import json
import math
import os
import re
import struct
import subprocess
import sys
import tempfile
import time
import wave
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
IR_DIR = os.path.expanduser('~/.local/share/gpu-audio/irs')
SR = 48000
HEAD_WIDTH = 0.18
SPEED_AIR = 343.0
PI = math.pi


def finite3(v):
    return isinstance(v, (list, tuple)) and len(v) == 3 and all(
        isinstance(x, (int, float)) and math.isfinite(float(x)) for x in v)


def resolve(path, base=None):
    if not path:
        return ''
    p = os.path.expanduser(str(path))
    if os.path.isabs(p):
        return p
    for root in (base, HERE, IR_DIR):
        if root and os.path.exists(os.path.join(root, p)):
            return os.path.join(root, p)
    return os.path.join(base or HERE, p)


# ---------------------------------------------------------------- media
MEDIA_PRESETS = {
    'air':     dict(speed=343.0, density=1.20, absorption_db_m=0.02, lp_hz=18000, scatter=0.0, color='#6ea8ff'),
    'helium':  dict(speed=965.0, density=0.18, absorption_db_m=0.01, lp_hz=20000, scatter=0.0, color='#9fe7ff'),
    'co2':     dict(speed=267.0, density=1.80, absorption_db_m=0.08, lp_hz=16000, scatter=0.0, color='#c7b38a'),
    'methane': dict(speed=430.0, density=0.72, absorption_db_m=0.05, lp_hz=17000, scatter=0.0, color='#b6d49a'),
    'water':   dict(speed=1480.0, density=1000.0, absorption_db_m=0.003, lp_hz=14000, scatter=0.15, color='#3f8cff'),
}


def normalize_medium(m):
    """Return a complete medium dict; derive gas speed from molar mass/T."""
    m = dict(m or {})
    preset = m.get('preset', 'air')
    out = dict(MEDIA_PRESETS.get(preset, MEDIA_PRESETS['air']))
    out['preset'] = preset
    temp_c = float(m.get('temp_c', 20.0))
    temp_k = temp_c + 273.15
    if m.get('speed') is not None and float(m['speed']) > 0:
        out['speed'] = float(m['speed'])
    if m.get('density') is not None and float(m['density']) > 0:
        out['density'] = float(m['density'])
    for k in ('absorption_db_m', 'lp_hz', 'scatter'):
        if m.get(k) is not None:
            out[k] = float(m[k])
    if m.get('molar_mass_g') and m.get('gamma'):
        # ideal gas: c = sqrt(gamma R T / M), p=101325 Pa; gas law wins for custom gas
        M = float(m['molar_mass_g']) / 1000.0
        gamma = float(m['gamma'])
        out['speed'] = math.sqrt(gamma * 8.3144626 * temp_k / M)
        out['density'] = 101325.0 * M / (8.3144626 * temp_k)
    out['speed'] = max(1.0, float(out['speed']))
    out['absorption_db_m'] = max(0.0, float(out['absorption_db_m']))
    out['lp_hz'] = max(20.0, float(out['lp_hz']))
    out['scatter'] = min(1.0, max(0.0, float(out['scatter'])))
    out['color'] = m.get('color', out.get('color', '#6ea8ff'))
    return out


# ---------------------------------------------------------------- wav IO
def read_wav(path):
    b = open(path, 'rb').read()
    pos = 12
    fmt = ch = sr = bits = 0
    while pos + 8 <= len(b):
        cid = b[pos:pos + 4]
        sz = struct.unpack('<I', b[pos + 4:pos + 8])[0]
        if cid == b'fmt ':
            fmt, ch, sr, br, ba, bits = struct.unpack('<HHIIHH', b[pos + 8:pos + 24])
        elif cid == b'data':
            data = b[pos + 8:pos + 8 + sz]
            if fmt == 3 and bits == 32:
                x = np.frombuffer(data, dtype='<f4').copy()
            elif fmt == 1 and bits == 16:
                x = np.frombuffer(data, dtype='<i2').astype(np.float32) / 32768.0
            else:
                raise ValueError(f'{path}: unsupported wav')
            return x.reshape(-1, ch), sr
        pos += 8 + sz + (sz & 1)
    raise ValueError('bad wav')


def write_wav_f32(path, x, sr=SR):
    x = np.asarray(x, dtype=np.float32)
    if x.ndim == 1:
        x = x[:, None]
    data = x.reshape(-1).tobytes()
    hdr = b'RIFF' + struct.pack('<I', 36 + len(data)) + b'WAVE'
    hdr += b'fmt ' + struct.pack('<IHHIIHH', 16, 3, x.shape[1], sr, sr * 4 * x.shape[1], 4 * x.shape[1], 32)
    hdr += b'data' + struct.pack('<I', len(data))
    open(path, 'wb').write(hdr + data)


def resample(x, sr_in, sr_out):
    if sr_in == sr_out or len(x) == 0:
        return x
    n = int(round(len(x) * sr_out / sr_in))
    idx = np.linspace(0, len(x) - 1, n)
    if x.ndim == 1:
        return np.interp(idx, np.arange(len(x)), x).astype(np.float32)
    return np.stack([np.interp(idx, np.arange(len(x)), x[:, c]) for c in range(x.shape[1])],
                    axis=1).astype(np.float32)


def stereo(x):
    x = np.asarray(x, dtype=np.float32)
    if x.ndim == 1:
        x = x[:, None]
    if x.shape[1] == 1:
        x = np.repeat(x, 2, axis=1)
    elif x.shape[1] > 2:
        x = x[:, :2]
    return x


def fit_duration(x, sr, seconds, loop=True):
    n = max(1, int(round(seconds * sr)))
    if len(x) >= n:
        return x[:n]
    if loop and len(x) > 0:
        reps = int(math.ceil(n / len(x)))
        return np.tile(x, (reps, 1))[:n]
    return np.pad(x, ((0, n - len(x)), (0, 0)))


# ---------------------------------------------------------------- validation
def validate_room(data):
    errs = []
    if not isinstance(data, dict):
        return ['room: top-level must be an object']
    if int(data.get('version', 1)) != 1:
        errs.append('room: version must be 1')
    room = data.get('room', {})
    if not isinstance(room, dict):
        errs.append('room: "room" must be an object')
        room = {}
    size = room.get('size', [8, 6, 3])
    if not finite3(size) or any(float(x) <= 0 for x in size):
        errs.append('room.size must be [width, depth, height] > 0')
    for name in ('listeners', 'sources'):
        if name in data and not isinstance(data[name], list):
            errs.append(f'{name} must be an array')
    listeners = data.get('listeners', [])
    if not listeners:
        errs.append('at least one listener is required')
    for i, l in enumerate(listeners):
        if not isinstance(l, dict):
            errs.append(f'listeners[{i}] must be an object')
            continue
        if not finite3(l.get('pos', [0, 0, 1.6])):
            errs.append(f'listeners[{i}].pos must be [x,y,z]')
        if 'yaw' in l:
            try:
                float(l['yaw'])
            except Exception:
                errs.append(f'listeners[{i}].yaw must be numeric')
    for i, s in enumerate(data.get('sources', [])):
        if not isinstance(s, dict):
            errs.append(f'sources[{i}] must be an object')
            continue
        if 'pos' in s and not finite3(s['pos']):
            errs.append(f'sources[{i}].pos must be [x,y,z]')
        for k in ('trajectory', 'events'):
            if k in s and not isinstance(s[k], list):
                errs.append(f'sources[{i}].{k} must be an array')
        for j, k in enumerate(s.get('trajectory', [])):
            if not isinstance(k, dict):
                errs.append(f'sources[{i}].trajectory[{j}] must be an object')
                continue
            if not isinstance(k.get('t', 0), (int, float)):
                errs.append(f'sources[{i}].trajectory[{j}].t must be numeric')
            if not finite3(k.get('pos', [0, 0, 0])):
                errs.append(f'sources[{i}].trajectory[{j}].pos must be [x,y,z]')
        if 'input' in s and not isinstance(s['input'], str):
            errs.append(f'sources[{i}].input must be a string')
        if 'gain' in s:
            try:
                float(s['gain'])
            except Exception:
                errs.append(f'sources[{i}].gain must be numeric')
    profs = data.get('profiles', {})
    if not isinstance(profs, dict):
        errs.append('profiles must be an object')
    for name, p in (profs.items() if isinstance(profs, dict) else []):
        if not isinstance(p, dict):
            errs.append(f'profiles.{name} must be an object')
            continue
        for k in ('mix', 'lowcut', 'highcut', 'delay', 'feedback', 'drive', 'ring',
                  'tremolo', 'width', 'gain'):
            if k in p:
                try:
                    float(p[k])
                except Exception:
                    errs.append(f'profiles.{name}.{k} must be numeric')
    med = data.get('medium', {})
    if med and not isinstance(med, dict):
        errs.append('medium must be an object')
    walls = room.get('walls', [])
    if not isinstance(walls, list):
        errs.append('room.walls must be an array')
    else:
        for i, w in enumerate(walls):
            if not (isinstance(w, list) and len(w) in (4, 6) and
                    all(isinstance(v, (int, float)) for v in w)):
                errs.append(f'room.walls[{i}] must be [x1,y1,x2,y2] or [...,z0,z1]')
    if data.get('duration') is not None:
        try:
            if float(data['duration']) <= 0:
                errs.append('duration must be > 0')
        except Exception:
            errs.append('duration must be numeric')
    return errs


# ---------------------------------------------------------------- geometry
def angles(pos, listener, yaw=0.0):
    dx = float(pos[0]) - float(listener[0])
    dy = float(pos[1]) - float(listener[1])
    dz = (float(pos[2]) if len(pos) > 2 else 0.0) - (float(listener[2]) if len(listener) > 2 else 0.0)
    d = math.sqrt(dx * dx + dy * dy + dz * dz)
    az = math.degrees(math.atan2(dx, dy if abs(dy) > 1e-9 else 1e-9) - math.radians(float(yaw)))
    el = math.degrees(math.atan2(dz, max(math.hypot(dx, dy), 1e-6)))
    return az, el, d


def seg_hit(p1, p2, q1, q2):
    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])
    d1 = cross(q1, q2, p1)
    d2 = cross(q1, q2, p2)
    d3 = cross(p1, p2, q1)
    d4 = cross(p1, p2, q2)
    return ((d1 > 0) != (d2 > 0)) and ((d3 > 0) != (d4 > 0))


def blocked_3d(listener, pos, walls, height=3.0):
    lz = float(listener[2]) if len(listener) > 2 else 0.0
    pz = float(pos[2]) if len(pos) > 2 else 0.0
    mz = (lz + pz) * 0.5
    for w in walls or []:
        z0, z1 = (float(w[4]), float(w[5])) if len(w) >= 6 else (0.0, float(height))
        if not (z0 <= mz <= z1):
            continue
        if seg_hit(listener, pos, (float(w[0]), float(w[1])), (float(w[2]), float(w[3]))):
            return True
    return False


def _catmull(p0, p1, p2, p3, u):
    return 0.5 * ((2 * p1) + (-p0 + p2) * u + (2 * p0 - 5 * p1 + 4 * p2 - p3) * u * u +
                  (-p0 + 3 * p1 - 3 * p2 + p3) * u * u * u)


def sample_trajectory(src, t):
    """Evaluate source position/gain at time t (seconds).

    trajectory_type: linear (default), smooth (Catmull-Rom), step, orbit.
    orbit uses {"center":[x,y,z], "radius":m, "period":s, "phase":rad}.
    """
    traj = src.get('trajectory') or []
    base_pos = src.get('pos', [0.0, 0.0, 0.0])
    base_gain = float(src.get('gain', 1.0))
    kind = src.get('trajectory_type', 'linear')
    orbit = src.get('orbit')
    if kind == 'orbit' or (orbit and not traj):
        o = orbit or {}
        c = o.get('center', base_pos)
        r = float(o.get('radius', 2.0))
        period = max(0.05, float(o.get('period', 4.0)))
        ph = float(o.get('phase', 0.0))
        if src.get('trajectory_loop', True) is False and t > period:
            tt = period
        else:
            tt = t % period
        a = 2 * PI * tt / period + ph
        pos = [float(c[0]) + r * math.cos(a), float(c[1]) + r * math.sin(a),
               float(c[2]) if len(c) > 2 else float(base_pos[2] if len(base_pos) > 2 else 0.0)]
        return pos, base_gain
    if not traj:
        return list(base_pos), base_gain
    keys = sorted((float(k.get('t', 0.0)), k) for k in traj)
    if src.get('trajectory_loop') and keys and keys[-1][0] > 0:
        t = t % keys[-1][0]
    if t <= keys[0][0]:
        k = keys[0][1]
        return list(k.get('pos', base_pos)), float(k.get('gain', base_gain))
    if t >= keys[-1][0]:
        k = keys[-1][1]
        return list(k.get('pos', base_pos)), float(k.get('gain', base_gain))
    for idx, (a, b) in enumerate(zip(keys, keys[1:])):
        if a[0] <= t <= b[0]:
            span = b[0] - a[0]
            f = 0.0 if span <= 0 else (t - a[0]) / span
            pa = a[1].get('pos', base_pos)
            pb = b[1].get('pos', base_pos)
            ga = float(a[1].get('gain', base_gain))
            gb = float(b[1].get('gain', base_gain))
            if kind == 'step':
                return list(pa), ga
            if kind == 'smooth':
                p0 = keys[max(0, idx - 1)][1].get('pos', base_pos)
                p3 = keys[min(len(keys) - 1, idx + 2)][1].get('pos', base_pos)
                pos = [_catmull(float(p0[i]), float(pa[i]), float(pb[i]), float(p3[i]), f)
                       for i in range(3)]
            else:
                pos = [float(pa[i]) + (float(pb[i]) - float(pa[i])) * f for i in range(3)]
            return pos, ga + (gb - ga) * f
    return list(base_pos), base_gain


# ---------------------------------------------------------------- audio sources
def _synthetic(kind, spec, seconds, sr=SR):
    n = max(1, int(round(seconds * sr)))
    t = np.arange(n, dtype=np.float32) / sr
    if kind == 'tone':
        m = re.search(r'([-+]?\d+(?:\.\d+)?)', spec or '440')
        f = float(m.group(1)) if m else 440.0
        x = 0.18 * np.sin(2 * PI * f * t)
        return stereo(x.astype(np.float32))
    if kind == 'noise':
        rng = np.random.default_rng(12345)
        x = 0.08 * rng.standard_normal(n).astype(np.float32)
        return stereo(x)
    raise ValueError(kind)


def capture_pipewire(target, seconds, tmpdir, sr=SR, monitor=False):
    """Capture a PipeWire source (or sink monitor) to float WAV."""
    target = target or '@DEFAULT_AUDIO_SOURCE@'
    out = os.path.join(tmpdir, 'capture_%d.f32' % int(time.time() * 1000))
    args = ['pw-record', '--target', target, '--channels', '2', '--rate', str(sr),
            '--format', 'f32']
    if monitor:
        args += ['--properties', 'stream.capture.sink=true']
    args += ['-']
    p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        raw, _ = p.communicate(timeout=max(0.2, seconds))
    except subprocess.TimeoutExpired:
        p.terminate()
        try:
            raw, _ = p.communicate(timeout=1)
        except Exception:
            p.kill()
            raw = b''
    if not raw:
        raise RuntimeError(f'pipewire capture empty: {target}')
    x = np.frombuffer(raw[:len(raw) - (len(raw) % 8)], dtype='<f4').reshape(-1, 2).copy()
    return np.clip(x, -4, 4), sr


def load_source_audio(src, tmpdir, duration, base_dir=None):
    kind = src.get('kind', 'file')
    spec = src.get('input', '')
    if kind == 'tone' or (kind == 'file' and str(spec).startswith('tone:')):
        return _synthetic('tone', spec, duration or 2.0), SR
    if kind == 'noise' or str(spec).startswith('noise:'):
        return _synthetic('noise', spec, duration or 2.0), SR
    if kind in ('pipewire', 'player'):
        monitor = kind == 'player' or bool(src.get('monitor'))
        x, sr = capture_pipewire(spec or '@DEFAULT_AUDIO_SINK@', max(0.5, duration or 2.0),
                                 tmpdir, monitor=monitor)
        return x, sr
    path = resolve(spec, base_dir)
    if not os.path.exists(path):
        raise FileNotFoundError(f'source input not found: {path}')
    x, sr = read_wav(path)
    return stereo(resample(x, sr, SR)), SR


def path_for(src, profile, room, base_dir):
    for p in (src.get('ir'), profile.get('ir') if profile else None,
              room.get('ir'), (room.get('room') or {}).get('ir')):
        if p:
            q = resolve(p, base_dir)
            if os.path.exists(q):
                return q
    return ''


def conv_gpu(audio, sr, ir_path, tmpdir, tag):
    """Convolve stereo/np array with a mono/stereo IR using fft_conv."""
    from scene3d import process_source  # local import keeps room3d usable without numpy? no
    inp = os.path.join(tmpdir, f'{tag}_in.wav')
    write_wav_f32(inp, audio, sr)
    y, ysr, used = process_source({'input': inp, 'ir': ir_path}, tmpdir, tag)
    return stereo(y), ysr


# ---------------------------------------------------------------- effects
def _one_pole_hp(x, sr, cutoff):
    a = 1.0 - math.exp(-2 * PI * cutoff / sr)
    y = np.empty_like(x)
    st = 0.0
    for i in range(len(x)):
        st += a * (x[i] - st)
        y[i] = x[i] - st
    return y


def _one_pole_lp(x, sr, cutoff):
    a = 1.0 - math.exp(-2 * PI * cutoff / sr)
    y = np.empty_like(x)
    st = 0.0
    for i in range(len(x)):
        st += a * (x[i] - st)
        y[i] = st
    return y


def apply_effects(dry, wet, sr, p):
    """Apply profile effects; dry/wet are stereo arrays."""
    mix = float(p.get('mix', 1.0))
    mix = max(0.0, min(1.0, mix))
    n = min(len(dry), len(wet))
    if n == 0:
        return np.zeros((0, 2), dtype=np.float32)
    y = dry[:n] * (1.0 - mix) + wet[:n] * mix
    low = float(p.get('lowcut', 0) or 0)
    high = float(p.get('highcut', 0) or 0)
    width = float(p.get('width', 1.0) or 1.0)
    if width != 1.0:
        mid = (y[:, 0] + y[:, 1]) * 0.5
        side = (y[:, 0] - y[:, 1]) * 0.5 * width
        y = np.stack([mid + side, mid - side], axis=1)
    y = y.astype(np.float32)
    for c in range(2):
        if low > 0:
            y[:, c] = _one_pole_hp(y[:, c], sr, low)
        if high > 0:
            y[:, c] = _one_pole_lp(y[:, c], sr, high)
    delay = float(p.get('delay', 0) or 0)
    feedback = max(0.0, min(0.95, float(p.get('feedback', 0) or 0)))
    if delay > 0:
        d = max(1, int(round(delay * sr / 1000.0)))
        buf = np.zeros((d, 2), dtype=np.float32)
        out = np.empty_like(y)
        idx = 0
        for i in range(len(y)):
            dl = buf[idx].copy()
            out[i] = y[i] + dl
            buf[idx] = y[i] + dl * feedback
            idx = (idx + 1) % d
        y = out
    drive = float(p.get('drive', 0) or 0)
    if drive > 0:
        g = 1.0 + 8.0 * drive
        y = np.tanh(y * g) / (1.0 + 3.0 * drive)
    ring = float(p.get('ring', 0) or 0)
    trem = float(p.get('tremolo', 0) or 0)
    if ring > 0 or trem > 0:
        t = np.arange(len(y), dtype=np.float32) / sr
        if ring > 0:
            y = y * np.cos(2 * PI * ring * t)[:, None]
        if trem > 0:
            y = y * (1.0 - 0.45 * (1.0 + np.sin(2 * PI * trem * t)))[:, None]
    gain = float(p.get('gain', 1.0) if p.get('gain') is not None else 1.0)
    y = y * gain
    if int(p.get('limiter', 1) or 0):
        y = np.tanh(y)
    return y.astype(np.float32)


def source_effects(src, profile, room, audio, sr, tmpdir, tag, base_dir):
    ir = path_for(src, profile, room, base_dir)
    dry = stereo(audio)
    if ir:
        wet, _ = conv_gpu(dry, sr, ir, tmpdir, tag)
        n = min(len(dry), len(wet))
        dry, wet = dry[:n], wet[:n]
    else:
        wet = dry
    if not profile:
        profile = {}
    return apply_effects(dry, wet, sr, {**profile, 'mix': profile.get('mix', 1.0 if ir else 0.0)})


# ---------------------------------------------------------------- spatial render
def spatialize_source(y, sr, src, listener, walls, medium, room_height=3.0):
    """Time-varying block spatialization; returns stereo array same length."""
    out = np.zeros_like(y, dtype=np.float32)
    lpos = listener.get('pos', [0.0, 0.0, 1.6])
    yaw = float(listener.get('yaw', 0.0))
    lgain = float(listener.get('gain', 1.0))
    spd = float(medium['speed'])
    lip = (lpos[2] if len(lpos) > 2 else 0.0)
    has_traj = bool(src.get('trajectory')) or src.get('trajectory_type') == 'orbit' or bool(src.get('orbit'))
    # Static path: apply propagation delay exactly.
    if not has_traj:
        pos = src.get('pos', [0.0, 0.0, 0.0])
        az, el, dist = angles(pos, lpos, yaw)
        if dist < 1e-6:
            pan = 0.0
            dist = 0.0
        else:
            pan = (math.atan2(float(pos[0]) - float(lpos[0]),
                             (float(pos[1]) - float(lpos[1])) or 1e-9)
                   - math.radians(yaw))
        delay = int(round(min(0.5, (dist / max(spd, 1e-6))) * sr))
        att = (1.0 / (1.0 + dist / 1.5)) * (10.0 ** (-float(medium['absorption_db_m']) * dist / 20.0))
        sgain = float(src.get('gain', 1.0))
        if blocked_3d(lpos, pos, walls, room_height):
            att *= 0.45
            occl = True
        else:
            occl = False
        gL = math.cos((pan + PI / 2) / 2.0) * att * lgain * sgain
        gR = math.sin((pan + PI / 2) / 2.0) * att * lgain * sgain
        out[:, 0] = y[:, 0] * gL
        out[:, 1] = y[:, 1] * gR
        if delay > 0:
            # delay is relative to the medium's speed versus normal audio time
            base_delay = int(round(min(0.5, dist / SPEED_AIR) * sr))
            extra = max(0, delay - base_delay)
            if 0 < extra < len(out):
                out = np.concatenate([np.zeros((extra, 2), np.float32), out[:-extra]], axis=0)
        if occl:
            for c in range(2):
                out[:, c] = _one_pole_lp(out[:, c], sr, 900.0)
        # frequency-dependent medium attenuation/scattering
        lp = float(medium.get('lp_hz', 18000.0)) / (1.0 + float(medium.get('scatter', 0.0)) * dist * 0.35)
        if lp < 17500.0:
            for c in range(2):
                out[:, c] = _one_pole_lp(out[:, c], sr, max(500.0, lp))
        return out
    blk = 256
    lz = float(lpos[2]) if len(lpos) > 2 else 0.0
    for st in range(0, len(y), blk):
        en = min(len(y), st + blk)
        t = st / sr
        pos, sgain = sample_trajectory(src, t)
        dx = float(pos[0]) - float(lpos[0])
        dy = float(pos[1]) - float(lpos[1])
        dist = math.sqrt(dx * dx + dy * dy + (float(pos[2]) - lz) ** 2)
        pan = math.atan2(dx, dy if abs(dy) > 1e-9 else 1e-9) - math.radians(yaw)
        att = (1.0 / (1.0 + dist / 1.5)) * (10.0 ** (-float(medium['absorption_db_m']) * dist / 20.0))
        if blocked_3d(lpos, pos, walls, room_height):
            att *= 0.45
        att *= sgain * lgain
        gL = math.cos((pan + PI / 2) / 2.0) * att
        gR = math.sin((pan + PI / 2) / 2.0) * att
        out[st:en, 0] = y[st:en, 0] * gL
        out[st:en, 1] = y[st:en, 1] * gR
    return out


# ---------------------------------------------------------------- render
def render_room(room, output=None, base_dir=None, verbose=True):
    errs = validate_room(room)
    if errs:
        raise ValueError('; '.join(errs))
    base = base_dir or HERE
    med = normalize_medium(room.get('medium', {}))
    walls = room.get('room', {}).get('walls', [])
    height = float(room.get('room', {}).get('size', [8, 6, 3])[2])
    listeners = room.get('listeners', []) or [{'id': 'L1', 'pos': [0, 0, 1.6]}]
    sources = room.get('sources', [])
    duration = float(room.get('duration') or 0.0)
    tmp_owner = tempfile.mkdtemp(prefix='room3d_', dir=HERE)
    t0 = time.time()
    try:
        # determine timeline length from file sources if omitted
        if duration <= 0:
            duration = 5.0
            for s in sources:
                if s.get('kind', 'file') == 'file' and s.get('input') and not str(s.get('input')).startswith(('tone:', 'noise:')):
                    p = resolve(s['input'], base)
                    if os.path.exists(p):
                        try:
                            x, sr = read_wav(p)
                            duration = max(duration, len(x) / max(1, sr))
                        except Exception:
                            pass
        if verbose:
            print(f'room3d: {room.get("name", "room")} {duration:.2f}s medium={med["preset"]} '
                  f'c={med["speed"]:.1f}m/s listeners={len(listeners)} sources={len(sources)}', flush=True)
        mixed = None
        sr_out = SR
        per_listener = {i: None for i in range(len(listeners))}
        for si, src in enumerate(sources):
            kind = src.get('kind', 'file')
            try:
                raw, sr = load_source_audio(src, tmp_owner, duration, base)
            except Exception as e:
                if verbose:
                    print(f'  source {si} ({src.get("id", "?")}): {e} — skipped', file=sys.stderr)
                continue
            raw = fit_duration(stereo(raw), sr, duration, loop=bool(src.get('loop', True)))
            prof = (room.get('profiles') or {}).get(src.get('profile', ''), {}) if src.get('profile') else {}
            y = source_effects(src, prof, room, raw, sr, tmp_owner, f'src{si}', base)
            y = fit_duration(y, sr, duration, loop=False)
            for li, lis in enumerate(listeners):
                sp = spatialize_source(y, sr, src, lis, walls, med, height)
                if per_listener[li] is None:
                    per_listener[li] = sp
                else:
                    per_listener[li] += sp
                if verbose:
                    p0, _ = sample_trajectory(src, 0.0)
                    az, el, d = angles(p0, lis.get('pos', [0, 0, 1.6]), float(lis.get('yaw', 0)))
                    print(f'  src {src.get("id", si)} -> {lis.get("id", li)}: az={az:.0f}° el={el:.0f}° d={d:.2f}m '
                          f'c={med["speed"]:.0f} occl={"yes" if blocked_3d(lis.get("pos", [0,0,1.6]), p0, walls, height) else "no"}',
                          flush=True)
            if verbose:
                print(f'  src {src.get("id", si)}: {kind} {os.path.basename(str(src.get("input", ""))) or src.get("input", "")} '
                      f'{duration:.2f}s profile={src.get("profile", "—")}', flush=True)
        finals = [x for x in per_listener.values() if x is not None]
        if not finals:
            raise RuntimeError('no renderable sources')
        n = max(len(x) for x in finals)
        mixed = np.zeros((n, 2), dtype=np.float32)
        for x in finals:
            mixed[:len(x)] += x
        peak = float(np.max(np.abs(mixed))) if len(mixed) else 0.0
        if peak > 0.999:
            mixed *= 0.999 / peak
            if verbose:
                print(f'  normalized peak {peak:.3f}')
        out = output or room.get('output') or os.path.join(base, 'room_render.wav')
        if not os.path.isabs(out):
            out = os.path.join(base, out)
        write_wav_f32(out, mixed, sr_out)
        for li, lis in enumerate(listeners):
            if lis.get('output') and per_listener[li] is not None:
                p = resolve(lis['output'], base)
                os.makedirs(os.path.dirname(p) or '.', exist_ok=True)
                write_wav_f32(p, per_listener[li], sr_out)
        if verbose:
            print(f'wrote {out}: {len(mixed)} frames, 2 ch @ {sr_out} Hz, wall {time.time()-t0:.2f}s', flush=True)
        return {'output': out, 'frames': len(mixed), 'sr': sr_out, 'peak': peak,
                'listeners': [lis.get('id', str(i)) for i, lis in enumerate(listeners)]}
    finally:
        import shutil
        shutil.rmtree(tmp_owner, ignore_errors=True)


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description='GPU Reverb 3D room renderer')
    ap.add_argument('room', help='room JSON')
    ap.add_argument('--out', help='output WAV')
    ap.add_argument('--validate', action='store_true')
    ap.add_argument('--print', dest='show', action='store_true', help='print normalized JSON')
    args = ap.parse_args(argv)
    try:
        data = json.load(open(args.room, encoding='utf-8'))
    except Exception as e:
        print(f'room JSON: {e}', file=sys.stderr)
        return 1
    errs = validate_room(data)
    if errs:
        print('\n'.join(errs), file=sys.stderr)
        return 1
    if args.validate:
        print(f'OK: {len(data.get("sources", []))} sources, '
              f'{len(data.get("listeners", []))} listeners, '
              f'{len(data.get("profiles", {}))} profiles')
        return 0
    if args.show:
        print(json.dumps({'medium': normalize_medium(data.get('medium', {}))}, ensure_ascii=False, indent=2))
        return 0
    try:
        render_room(data, output=args.out, base_dir=os.path.dirname(os.path.abspath(args.room)))
    except Exception as e:
        print(f'render: {e}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
