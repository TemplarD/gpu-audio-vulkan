#!/usr/bin/python3
"""multibus.py — several simultaneous output buses for GPU Reverb.

One shared input sink (`gpu_reverb`), N independent processing chains, each
with its own target device, IR and effect parameters. Useful for speakers +
headphones + a virtual cable, each with different reverb.

Config: ~/.config/gpu-reverb/outputs.json
{
  "outputs": [
    {"name": "Speakers", "target": "alsa_output...", "ir": "medium_room.wav",
     "mix": 0.35, "gain": 0.8, "lowcut": 80, "highcut": 0,
     "width": 1.0, "delay": 0, "feedback": 0, "drive": 0, "ring": 0,
     "tremolo": 0, "enabled": true}
  ]
}
"""
import json, os, shlex, signal, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
CONF = os.path.expanduser('~/.config/gpu-reverb/outputs.json')
STATE = os.path.expanduser('~/.cache/gpu-reverb-multi.json')
SHARE = os.path.expanduser('~/.local/share/gpu-audio')
IR_DIRS = [os.path.join(SHARE, 'irs'), os.path.join(HERE, 'irs')]
SINK = os.path.join(HERE, 'scripts', 'gpu-reverb.sh')
ENGINE = os.path.join(HERE, 'fft_stream')


def run(cmd, timeout=30):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout.strip(), r.stderr.strip()
    except Exception as e:
        return 1, '', f'{type(e).__name__}: {e}'


def default_sink():
    rc, out, _ = run(['wpctl', 'inspect', '@DEFAULT_AUDIO_SINK@'])
    for line in out.splitlines():
        if 'node.name' in line:
            return line.split('=', 1)[1].strip().strip('"')
    return ''


def ir_path(name):
    if os.path.isabs(name) and os.path.exists(name):
        return name
    for d in IR_DIRS:
        for cand in (name, name + '.wav'):
            p = os.path.join(d, cand)
            if os.path.exists(p):
                return p
    return None


def load_config():
    if not os.path.exists(CONF):
        sink = default_sink()
        cfg = {'outputs': [{
            'name': 'Main', 'target': sink, 'ir': 'medium_room.wav',
            'mix': 0.35, 'gain': 0.8, 'lowcut': 80, 'highcut': 0,
            'width': 1.0, 'delay': 0, 'feedback': 0, 'drive': 0, 'ring': 0,
            'tremolo': 0, 'enabled': True,
        }]}
        os.makedirs(os.path.dirname(CONF), exist_ok=True)
        json.dump(cfg, open(CONF, 'w'), indent=2)
        return cfg
    return json.load(open(CONF))


def save_state(pids):
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    json.dump({'pids': pids}, open(STATE, 'w'))


def status():
    try:
        pids = json.load(open(STATE)).get('pids', [])
    except Exception:
        pids = []
    alive = []
    for pid in pids:
        try:
            os.kill(pid, 0); alive.append(pid)
        except Exception:
            pass
    return {'running': bool(alive), 'pids': alive, 'config': CONF,
            'outputs': load_config().get('outputs', [])}


def stop():
    try:
        pids = json.load(open(STATE)).get('pids', [])
    except Exception:
        pids = []
    for pid in pids:
        try:
            os.killpg(os.getpgid(pid), signal.SIGTERM)
        except Exception:
            pass
    save_state([])
    print('stopped', len(pids), 'bus(es)')
    return 0


def build_cmd(o, target):
    ir = ir_path(str(o.get('ir', 'medium_room.wav')))
    if not ir:
        raise SystemExit(f'IR not found: {o.get("ir")}')
    args = [ENGINE, ir, '--channels', '2', '--mix', str(o.get('mix', 0.35)),
            '--gain', str(o.get('gain', 0.8)), '--lowcut', str(o.get('lowcut', 80)),
            '--highcut', str(o.get('highcut', 0)), '--width', str(o.get('width', 1.0)),
            '--delay', str(o.get('delay', 0)), '--feedback', str(o.get('feedback', 0)),
            '--drive', str(o.get('drive', 0)), '--ring', str(o.get('ring', 0)),
            '--tremolo', str(o.get('tremolo', 0)), '--guard', '--limit', '--warmup', '2']
    rec = ('pw-record --target gpu_reverb --properties stream.capture.sink=true '
           '--rate 48000 --channels 2 --format f32 -')
    play = (f'pw-play --target {shlex.quote(target)} --rate 48000 --channels 2 '
            f'--format f32 -')
    return f'{rec} | {shlex.quote(ENGINE)} ' + ' '.join(shlex.quote(a) for a in args[1:]) + f' | {play}'


def start():
    stop()
    if default_sink() == 'gpu_reverb':
        print('default sink is gpu_reverb — refusing (feedback loop)', file=sys.stderr)
        return 1
    rc, out, err = run(['bash', SINK, 'start'])
    if rc != 0:
        print(err or out, file=sys.stderr); return 1
    pids, errors = [], []
    for o in load_config().get('outputs', []):
        if not o.get('enabled', True):
            continue
        target = o.get('target') or ''
        if not target or target == 'gpu_reverb':
            errors.append(f'{o.get("name")}: invalid target {target!r}')
            continue
        try:
            cmd = build_cmd(o, target)
        except SystemExit as e:
            errors.append(f'{o.get("name")}: {e}')
            continue
        p = subprocess.Popen(['bash', '-c', cmd], start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        pids.append(p.pid)
        print(f'bus {o.get("name")}: {target} (pid {p.pid})')
    save_state(pids)
    if errors:
        print('\n'.join(errors), file=sys.stderr)
    return 0 if pids else 1


def main():
    if len(sys.argv) < 2:
        print('usage: multibus.py {start|stop|status|init|config}')
        return 2
    cmd = sys.argv[1]
    if cmd == 'start':
        return start()
    if cmd == 'stop':
        return stop()
    if cmd == 'status':
        print(json.dumps(status(), ensure_ascii=False, indent=2)); return 0
    if cmd == 'init':
        load_config(); print(CONF); return 0
    if cmd == 'config':
        print(CONF); return 0
    print('unknown command', file=sys.stderr); return 2


if __name__ == '__main__':
    sys.exit(main())
