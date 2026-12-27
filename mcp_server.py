#!/usr/bin/python3
"""gpu-reverb MCP server (stdio, stdlib only).

Exposes the whole GPU Reverb app to Hermes/any MCP client: daemon control,
config, IR presets, effects, ambience scenes, offline scene/event rendering,
logs and status.

Add to Hermes:
  hermes mcp add gpu-reverb --command /usr/bin/python3 \
      --args /path/to/mcp_server.py
"""
import json, os, shutil, signal, socket, subprocess, sys, tempfile, time, shlex

HERE = os.path.dirname(os.path.abspath(__file__))
LIB = HERE
CONF = os.path.expanduser(os.environ.get('GPU_REVERB_CONFIG',
                                         '~/.config/gpu-reverb/config'))
SHARE = os.path.expanduser(os.environ.get('GPU_REVERB_SHARE',
                                          '~/.local/share/gpu-audio'))
IR_DIRS = [os.path.join(SHARE, 'irs'), os.path.join(HERE, 'irs')]
AMB_DIR = os.path.join(SHARE, 'ambience')
PY = '/usr/bin/python3' if os.path.exists('/usr/bin/python3') else sys.executable
SERVICE = 'gpu-reverb.service'

CONFIG_KEYS = {
    'IR': 'str', 'CHANNELS': 'int', 'MIX': 'float', 'GAIN': 'float',
    'LATENCY': 'str', 'LOWCUT': 'float', 'HIGHCUT': 'float', 'WIDTH': 'float',
    'DELAY': 'float', 'FEEDBACK': 'float', 'LIMITER': 'int', 'PINGPONG': 'int',
    'DRIVE': 'float', 'RING': 'float', 'TREMOLO': 'float',
    'POS_PORT': 'int', 'MIC_SINK': 'int',
    'MODE': 'str', 'LANG': 'str',
}
DEFAULTS = {
    'CHANNELS': '2', 'MIX': '0.35', 'GAIN': '0.8', 'LATENCY': '20ms',
    'LOWCUT': '80', 'HIGHCUT': '0', 'WIDTH': '1.0', 'DELAY': '0',
    'FEEDBACK': '0', 'LIMITER': '1', 'PINGPONG': '0', 'DRIVE': '0',
    'RING': '0', 'TREMOLO': '0', 'POS_PORT': '0', 'MIC_SINK': '0', 'MODE': 'pipewire',
    'LANG': 'ru',
}
AMB_PROC = None


def run(cmd, timeout=30, cwd=None):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=cwd)
        return r.returncode, r.stdout.strip(), r.stderr.strip()
    except Exception as e:
        return 1, '', f'{type(e).__name__}: {e}'


def read_config():
    d = dict(DEFAULTS)
    try:
        for line in open(CONF, encoding='utf-8'):
            line = line.strip()
            if '=' in line and not line.startswith('#'):
                k, v = line.split('=', 1)
                d[k.strip()] = v.strip()
    except Exception:
        pass
    return d


def write_config(updates):
    lines = []
    try:
        lines = open(CONF, encoding='utf-8').read().splitlines()
    except Exception:
        pass
    out, seen = [], set()
    for line in lines:
        s = line.strip()
        if '=' in s and not s.startswith('#'):
            k = s.split('=', 1)[0].strip()
            if k in updates:
                out.append(f'{k}={updates[k]}'); seen.add(k); continue
        out.append(line)
    for k, v in updates.items():
        if k not in seen:
            out.append(f'{k}={v}')
    os.makedirs(os.path.dirname(CONF), exist_ok=True)
    tmp = CONF + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        f.write('\n'.join(out) + '\n')
    os.replace(tmp, CONF)


def service_active():
    rc, out, _ = run(['systemctl', '--user', 'is-active', SERVICE])
    return out or 'unknown'


def default_sink():
    rc, out, _ = run(['wpctl', 'inspect', '@DEFAULT_AUDIO_SINK@'])
    for line in out.splitlines():
        if 'node.name' in line:
            return line.split('=', 1)[1].strip().strip('"')
    return ''


def sink_running():
    rc, _, _ = run(['bash', os.path.join(LIB, 'scripts', 'gpu-reverb.sh'), 'status'])
    return rc == 0


def ir_path(name_or_path):
    if not name_or_path:
        return None
    if os.path.isabs(name_or_path) and os.path.exists(name_or_path):
        return name_or_path
    for d in IR_DIRS:
        p = os.path.join(d, name_or_path)
        if os.path.exists(p):
            return p
        p2 = p + '.wav'
        if os.path.exists(p2):
            return p2
    return None


def format_status():
    cfg = read_config()
    ir = cfg.get('IR', '')
    info = {'service': service_active(), 'sink': sink_running(),
            'default_sink': default_sink(), 'config_file': CONF, 'config': cfg,
            'ir_exists': bool(ir and os.path.exists(ir)),
            'ambience_playing': AMB_PROC is not None and AMB_PROC.poll() is None}
    return json.dumps(info, ensure_ascii=False, indent=2)


def restart_if_active():
    if service_active() == 'active':
        run(['systemctl', '--user', 'restart', SERVICE], timeout=20)


def tool_status(_):
    return format_status()


def tool_start(_):
    rc, out, err = run(['systemctl', '--user', 'start', SERVICE], timeout=20)
    time.sleep(0.5)
    return (f'start rc={rc}\n{out}\n{err}\nservice={service_active()}\n' + format_status())


def tool_stop(_):
    rc, out, err = run(['systemctl', '--user', 'stop', SERVICE], timeout=20)
    return f'stop rc={rc}\n{out}\n{err}\nservice={service_active()}'


def tool_restart(_):
    rc, out, err = run(['systemctl', '--user', 'restart', SERVICE], timeout=20)
    time.sleep(0.5)
    return f'restart rc={rc}\n{out}\n{err}\nservice={service_active()}'


def tool_config(args):
    if args.get('action', 'get') == 'get' or not args:
        return format_status()
    updates = {}
    for k, v in args.items():
        if k in ('action',):
            continue
        k = k.upper()
        if k not in CONFIG_KEYS:
            return f'unknown key {k}; allowed: {", ".join(sorted(CONFIG_KEYS))}'
        updates[k] = str(v)
    if 'IR' in updates:
        p = ir_path(updates['IR'])
        if not p:
            return f'IR not found: {updates["IR"]}'
        updates['IR'] = p
    write_config(updates)
    restart_if_active()
    return format_status()


def tool_list_irs(_):
    found = []
    for d in IR_DIRS:
        if os.path.isdir(d):
            for f in sorted(os.listdir(d)):
                if f.lower().endswith('.wav'):
                    found.append(os.path.join(d, f))
    return '\n'.join(found) if found else 'no IRs; run generate_irs'


def tool_set_ir(args):
    p = ir_path(args.get('name', ''))
    if not p:
        return f'IR not found: {args.get("name")}'
    write_config({'IR': p})
    restart_if_active()
    return f'IR={p}\n{format_status()}'


def tool_effects(args):
    updates = {}
    for k in ('lowcut', 'highcut', 'width', 'delay', 'feedback', 'limiter', 'pingpong',
              'drive', 'ring', 'tremolo'):
        if k in args:
            updates[k.upper()] = args[k]
    if not updates:
        return format_status()
    write_config(updates)
    restart_if_active()
    return format_status()


def tool_language(args):
    lang = args.get('lang')
    if lang not in ('ru', 'en'):
        return 'lang must be ru or en'
    write_config({'LANG': lang})
    return f'LANG={lang} (GUI restart needed)'


def tool_position(args):
    x = float(args.get('x', 0.0)); y = float(args.get('y', 1.0)); z = float(args.get('z', 0.0))
    occl = float(args.get('occlusion', 0.0))
    port = int(args.get('port') or read_config().get('POS_PORT', 0) or 9000)
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.sendto(f'{x} {y} {z} {occl}'.encode(), ('127.0.0.1', port))
        s.close()
    except Exception as e:
        return f'position send failed: {e}'
    return f'position {x} {y} {z} occlusion={occl} -> 127.0.0.1:{port}'


def tool_render(args):
    path = args.get('path')
    if not path or not os.path.exists(path):
        return f'scene JSON not found: {path}'
    kind = args.get('kind', 'auto')
    try:
        data = json.load(open(path, encoding='utf-8'))
    except Exception as e:
        return f'bad JSON: {e}'
    if kind == 'auto':
        kind = 'events' if 'events' in data else 'scene'
    script = os.path.join(HERE, 'events3d.py' if kind == 'events' else 'scene3d.py')
    rc, out, err = run([PY, script, os.path.abspath(path)], timeout=300, cwd=HERE)
    return f'rc={rc}\n{out}\n{err}'


def tool_generate_ambience(args):
    scene = args.get('scene', 'forest')
    dur = float(args.get('duration', 30))
    os.makedirs(AMB_DIR, exist_ok=True)
    rc, out, err = run([PY, os.path.join(HERE, 'gen_ambience.py'),
                        '--out', AMB_DIR, '--duration', str(dur), '--scene', scene],
                       timeout=300, cwd=HERE)
    return f'rc={rc}\n{out}\n{err}'


def tool_play_ambience(args):
    global AMB_PROC
    scene = args.get('scene', 'forest')
    generative = bool(args.get('generative', False))
    stream = os.path.join(HERE, 'ambience_stream.py')
    path = os.path.join(AMB_DIR, f'ambience_{scene}.wav')
    if not generative and not os.path.exists(path):
        tool_generate_ambience({'scene': scene, 'duration': 30})
    if not generative and not os.path.exists(path):
        return f'could not generate {path}'
    if not sink_running():
        run(['bash', os.path.join(LIB, 'scripts', 'gpu-reverb.sh'), 'start'])
    stop_ambience()
    if generative and os.path.exists(stream):
        cmd = (f'{shlex.quote(PY)} {shlex.quote(stream)} --scene {shlex.quote(scene)} '
               f'| pw-play --target gpu_reverb --rate 48000 --channels 2 --format f32 -')
        AMB_PROC = subprocess.Popen(['bash', '-c', cmd], start_new_session=True,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return f'live generative bed {scene} (pid {AMB_PROC.pid})'
    # loop pw-play without --loop: restart it in a shell loop
    cmd = 'while :; do pw-play --target gpu_reverb -- "$1" >/dev/null 2>&1 || sleep 0.3; done'
    AMB_PROC = subprocess.Popen(['bash', '-c', cmd, 'bash', path],
                                start_new_session=True,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return f'playing {scene}: {path} (pid {AMB_PROC.pid})'


def stop_ambience():
    global AMB_PROC
    if AMB_PROC is not None:
        try:
            os.killpg(os.getpgid(AMB_PROC.pid), signal.SIGTERM)
        except Exception:
            pass
        try:
            AMB_PROC.wait(timeout=2)
        except Exception:
            pass
        AMB_PROC = None


def tool_stop_ambience(_):
    stop_ambience()
    return 'ambience stopped'


def tool_logs(args):
    n = int(args.get('lines', 80))
    rc, out, err = run(['journalctl', '--user', '-u', SERVICE, '-n', str(n), '--no-pager'])
    return out or err


def tool_multi_status(_):
    rc, out, err = run([PY, os.path.join(HERE, 'multibus.py'), 'status'], timeout=15)
    return out or err


def tool_multi_start(_):
    rc, out, err = run([PY, os.path.join(HERE, 'multibus.py'), 'start'], timeout=30)
    return out or err


def tool_multi_stop(_):
    rc, out, err = run([PY, os.path.join(HERE, 'multibus.py'), 'stop'], timeout=15)
    return out or err


def tool_multi_config(args):
    path = os.path.expanduser('~/.config/gpu-reverb/outputs.json')
    if args.get('action', 'get') == 'get' or 'json' not in args:
        try:
            return open(path, encoding='utf-8').read()
        except Exception:
            return json.dumps({'outputs': []})
    try:
        data = json.loads(args['json'])
        if not isinstance(data.get('outputs'), list):
            return 'outputs[] missing'
        os.makedirs(os.path.dirname(path), exist_ok=True)
        json.dump(data, open(path, 'w', encoding='utf-8'), ensure_ascii=False, indent=2)
        return f'wrote {path}'
    except Exception as e:
        return f'JSON error: {e}'


def tool_help(_):
    return __doc__


TOOLS = [
    {'name': 'gpu_status', 'description': 'Status: service, sink, default output, config, ambience.',
     'inputSchema': {'type': 'object', 'properties': {}}},
    {'name': 'gpu_start', 'description': 'Start the GPU Reverb daemon.', 'inputSchema': {'type': 'object', 'properties': {}}},
    {'name': 'gpu_stop', 'description': 'Stop the GPU Reverb daemon.', 'inputSchema': {'type': 'object', 'properties': {}}},
    {'name': 'gpu_restart', 'description': 'Restart the GPU Reverb daemon.', 'inputSchema': {'type': 'object', 'properties': {}}},
    {'name': 'gpu_config', 'description': 'Get or set config keys (IR, CHANNELS, MIX, GAIN, LATENCY, LOWCUT, HIGHCUT, WIDTH, DELAY, FEEDBACK, DRIVE, RING, TREMOLO, POS_PORT, LIMITER, PINGPONG, MODE, LANG).',
     'inputSchema': {'type': 'object', 'properties': {
         'action': {'type': 'string', 'enum': ['get', 'set']},
         'IR': {'type': 'string'}, 'CHANNELS': {'type': 'integer'},
         'MIX': {'type': 'number'}, 'GAIN': {'type': 'number'},
         'LATENCY': {'type': 'string'}, 'LOWCUT': {'type': 'number'},
         'HIGHCUT': {'type': 'number'}, 'WIDTH': {'type': 'number'},
         'DELAY': {'type': 'number'}, 'FEEDBACK': {'type': 'number'},
         'DRIVE': {'type': 'number'}, 'RING': {'type': 'number'},
         'TREMOLO': {'type': 'number'},
         'POS_PORT': {'type': 'integer'},
         'LIMITER': {'type': 'integer'}, 'PINGPONG': {'type': 'integer'},
         'MODE': {'type': 'string', 'enum': ['pipewire', 'alsa']},
         'LANG': {'type': 'string', 'enum': ['ru', 'en']}}}},
    {'name': 'gpu_list_irs', 'description': 'List available IR WAV files.', 'inputSchema': {'type': 'object', 'properties': {}}},
    {'name': 'gpu_set_ir', 'description': 'Select an IR by preset name or path.',
     'inputSchema': {'type': 'object', 'properties': {'name': {'type': 'string'}}, 'required': ['name']}},
    {'name': 'gpu_effects', 'description': 'Set effects and restart the daemon if running.',
     'inputSchema': {'type': 'object', 'properties': {
         'lowcut': {'type': 'number'}, 'highcut': {'type': 'number'},
         'width': {'type': 'number'}, 'delay': {'type': 'number'},
         'feedback': {'type': 'number'}, 'limiter': {'type': 'integer'},
         'pingpong': {'type': 'integer'}, 'drive': {'type': 'number'},
         'ring': {'type': 'number'}, 'tremolo': {'type': 'number'}}}},
    {'name': 'gpu_language', 'description': 'Set GUI language (ru/en).',
     'inputSchema': {'type': 'object', 'properties': {'lang': {'type': 'string', 'enum': ['ru', 'en']}}, 'required': ['lang']}},
    {'name': 'gpu_position', 'description': 'Send a live 3D source position to fft_stream (x y z [occlusion]) over UDP.',
     'inputSchema': {'type': 'object', 'properties': {'x': {'type': 'number'}, 'y': {'type': 'number'},
                                                      'z': {'type': 'number'}, 'occlusion': {'type': 'number'},
                                                      'port': {'type': 'integer'}}}},
    {'name': 'gpu_render', 'description': 'Render a scene/events JSON to WAV via scene3d.py/events3d.py.',
     'inputSchema': {'type': 'object', 'properties': {'path': {'type': 'string'},
                                                      'kind': {'type': 'string', 'enum': ['auto', 'scene', 'events']}},
                     'required': ['path']}},
    {'name': 'gpu_generate_ambience', 'description': 'Generate ambience (highway/forest/bog/underwater/rain).',
     'inputSchema': {'type': 'object', 'properties': {'scene': {'type': 'string'},
                                                      'duration': {'type': 'number'}}, 'required': ['scene']}},
    {'name': 'gpu_play_ambience', 'description': 'Loop an ambience bed into the GPU Reverb sink; generative=true synthesizes endlessly.',
     'inputSchema': {'type': 'object', 'properties': {'scene': {'type': 'string'},
                                                      'generative': {'type': 'boolean'}}, 'required': ['scene']}},
    {'name': 'gpu_stop_ambience', 'description': 'Stop the ambience bed.', 'inputSchema': {'type': 'object', 'properties': {}}},
    {'name': 'gpu_logs', 'description': 'Recent journalctl logs for the daemon.',
     'inputSchema': {'type': 'object', 'properties': {'lines': {'type': 'integer'}}}},
    {'name': 'gpu_multi_status', 'description': 'Status of simultaneous output buses.',
     'inputSchema': {'type': 'object', 'properties': {}}},
    {'name': 'gpu_multi_start', 'description': 'Start all enabled output buses.',
     'inputSchema': {'type': 'object', 'properties': {}}},
    {'name': 'gpu_multi_stop', 'description': 'Stop all output buses.',
     'inputSchema': {'type': 'object', 'properties': {}}},
    {'name': 'gpu_multi_config', 'description': 'Get or set outputs.json (simultaneous devices, per-bus IR/effects).',
     'inputSchema': {'type': 'object', 'properties': {
         'action': {'type': 'string', 'enum': ['get', 'set']},
         'json': {'type': 'string'}}}},
    {'name': 'gpu_help', 'description': 'Show MCP server help.', 'inputSchema': {'type': 'object', 'properties': {}}},
]

HANDLERS = {
    'gpu_status': tool_status, 'gpu_start': tool_start, 'gpu_stop': tool_stop,
    'gpu_restart': tool_restart, 'gpu_config': tool_config,
    'gpu_list_irs': tool_list_irs, 'gpu_set_ir': tool_set_ir,
    'gpu_effects': tool_effects, 'gpu_language': tool_language,
    'gpu_position': tool_position,
    'gpu_render': tool_render, 'gpu_generate_ambience': tool_generate_ambience,
    'gpu_play_ambience': tool_play_ambience, 'gpu_stop_ambience': tool_stop_ambience,
    'gpu_logs': tool_logs, 'gpu_multi_status': tool_multi_status,
    'gpu_multi_start': tool_multi_start, 'gpu_multi_stop': tool_multi_stop,
    'gpu_multi_config': tool_multi_config, 'gpu_help': tool_help,
}


def send(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + '\n')
    sys.stdout.flush()


def handle(msg):
    if not isinstance(msg, dict):
        return
    method = msg.get('method')
    mid = msg.get('id')
    if method == 'initialize':
        send({'jsonrpc': '2.0', 'id': mid, 'result': {
            'protocolVersion': msg.get('params', {}).get('protocolVersion', '2024-11-05'),
            'capabilities': {'tools': {'listChanged': False}},
            'serverInfo': {'name': 'gpu-reverb', 'version': '1.0.0'}}})
    elif method == 'tools/list':
        send({'jsonrpc': '2.0', 'id': mid, 'result': {'tools': TOOLS}})
    elif method == 'tools/call':
        params = msg.get('params', {})
        name = params.get('name')
        args = params.get('arguments') or {}
        fn = HANDLERS.get(name)
        if not fn:
            send({'jsonrpc': '2.0', 'id': mid, 'result': {
                'content': [{'type': 'text', 'text': f'unknown tool: {name}'}], 'isError': True}})
            return
        try:
            text = fn(args)
            send({'jsonrpc': '2.0', 'id': mid, 'result': {
                'content': [{'type': 'text', 'text': str(text)}], 'isError': False}})
        except Exception as e:
            send({'jsonrpc': '2.0', 'id': mid, 'result': {
                'content': [{'type': 'text', 'text': f'{type(e).__name__}: {e}'}], 'isError': True}})
    elif method == 'ping':
        send({'jsonrpc': '2.0', 'id': mid, 'result': {}})
    elif method in ('notifications/initialized', 'notifications/cancelled'):
        pass
    elif mid is not None:
        send({'jsonrpc': '2.0', 'id': mid, 'error': {'code': -32601, 'message': f'Method not found: {method}'}})


def main():
    inp = sys.stdin.buffer
    while True:
        line = inp.readline()
        if not line:
            break
        if line.lower().startswith(b'content-length:'):
            try:
                n = int(line.split(b':', 1)[1].strip())
                inp.readline()  # blank line
                data = inp.read(n)
                handle(json.loads(data.decode('utf-8')))
            except Exception:
                continue
        else:
            try:
                handle(json.loads(line.decode('utf-8')))
            except Exception:
                continue
    stop_ambience()
    return 0


if __name__ == '__main__':
    sys.exit(main())
