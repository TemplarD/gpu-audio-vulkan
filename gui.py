#!/usr/bin/python3
"""GPU Reverb — GTK3 control panel (RU/EN).

Modes:
  * PipeWire: virtual sink "GPU Reverb"; apps output to it, the monitor is
    captured, processed on the GPU and played to the real default sink.
  * ALSA: fft_live captures from a mic/line and plays to a device.

Post effects: low/high cut, stereo width, delay/echo, soft limiter.
"""
import os, signal, subprocess, sys, threading, queue, struct, shlex, json, atexit, fcntl, socket, time
from array import array
import gi
gi.require_version('Gtk', '3.0')
from gi.repository import Gtk, Gdk, GLib

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE = os.path.join(HERE, 'fft_stream')
LIVE = os.path.join(HERE, 'fft_live')
SINK_SH = os.path.join(HERE, 'scripts', 'gpu-reverb.sh')
CONF = os.path.expanduser('~/.config/gpu-reverb/config')
OUTPUTS_CONF = os.path.expanduser('~/.config/gpu-reverb/outputs.json')
CACHE = os.path.expanduser('~/.cache/gpu-reverb')
PID_FILE = os.path.join(CACHE, 'audio.pids')
LOCK_FILE = os.path.join(CACHE, 'gui.lock')
APP_LOG = os.path.join(CACHE, 'app.log')
MULTI = os.path.join(HERE, 'multibus.py')
RATE = 48000


def trace(msg):
    try:
        os.makedirs(CACHE, exist_ok=True)
        with open(APP_LOG, 'a', encoding='utf-8') as f:
            f.write(f'{time.strftime("%H:%M:%S")} [{os.getpid()}] {msg}\n')
    except Exception:
        pass


def _child_setup():
    """Ask Linux to kill audio children if the GUI dies unexpectedly."""
    try:
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        libc.prctl(1, signal.SIGTERM)  # PR_SET_PDEATHSIG
    except Exception:
        pass


def kill_old_guis():
    """Remove old GUI instances that predate the single-instance lock."""
    me = os.getpid()
    for name in os.listdir('/proc'):
        if not name.isdigit():
            continue
        pid = int(name)
        if pid == me:
            continue
        try:
            cmd = open(f'/proc/{pid}/cmdline', 'rb').read().replace(b'\0', b' ').decode()
        except Exception:
            continue
        if not cmd.rstrip().endswith('gui.py'):
            continue
        try:
            cwd = os.readlink(f'/proc/{pid}/cwd')
        except Exception:
            cwd = ''
        if cwd not in (HERE, os.path.expanduser('~/.local/lib/gpu-audio')):
            continue
        try:
            os.kill(pid, signal.SIGTERM)
        except Exception:
            pass


def kill_stale_audio():
    """Kill audio processes left by a crashed/closed GUI (only pids we saved)."""
    try:
        pids = [int(x) for x in open(PID_FILE).read().split()]
    except Exception:
        return
    for pid in pids:
        if pid == os.getpid():
            continue
        try:
            cmd = open(f'/proc/{pid}/cmdline', 'rb').read().replace(b'\0', b' ').decode()
        except Exception:
            continue
        if 'gpu-audio' not in cmd and 'fft_stream' not in cmd and 'pw-record' not in cmd and 'pw-play' not in cmd:
            continue
        try:
            os.killpg(os.getpgid(pid), signal.SIGTERM)
        except Exception:
            try: os.kill(pid, signal.SIGTERM)
            except Exception: pass
    try:
        os.unlink(PID_FILE)
    except Exception:
        pass

STR = {
    'ru': dict(
        title='GPU Reverb', mode='Режим:', mode_pw='PipeWire (виртуальный sink)',
        mode_alsa='ALSA (микрофон → колонки)', lang='Язык:', ir='Импульс (IR):',
        ir_preset='Примеры IR:', ir_folder='Папка IR', custom='— свой файл —',
        alsa_hint='ALSA-режим: виртуальный sink не используется (микрофон → колонки). Для sink выбери PipeWire.',
        pw_hint='PipeWire: приложения должны играть в выход «GPU Reverb», либо включи «Микрофон → GPU Reverb». Без входа эффекты и прогноз пустые.',
        mic_sink='Микрофон → GPU Reverb', mic_hint='Захватить микрофон и подать его в виртуальный sink: эффекты и прогноз будут работать и без фонового звука.',
        devices='ALSA-устройства', capture='Захват:', output='Вывод:',
        reverb='Реверб', effects='Эффекты', scene='Сцена', scene_play='▶ Фон',
        voice_preset='Пресет голоса:',
        scene_stop='■ Фон',        scene_hint='Фон играет в GPU Reverb вместе с голосом.',
        scene_live='∞ Живой фон', scene_live_tip='Генерировать фон бесконечно, а не зацикливать WAV-файл (чуть больше CPU).',
        live3d='Live 3D (UDP)', pos='Позиция источника',
        outputs='Выходы', outputs_hint='Несколько устройств одновременно: JSON — имя, target, IR, mix, gain, эффекты. Пример в docs/multi-output.md.',
        outputs_apply='Применить', outputs_start='▶ Все выходы', outputs_stop='■ Выходы',
        outputs_status='статус: —',
        scene_playing='Фон: {}', scene_stopped='Фон остановлен',
        err_amb='Нет файла фона — запустите gen_ambience.py',
        err_sink='Не удалось создать виртуальный sink «GPU Reverb»',
        err_sink_lost='Sink «GPU Reverb» пропал — обработка остановлена, чтобы не было петли.',
        err_capture='Захват идёт не с «GPU Reverb», а с системного выхода — остановила, чтобы не было свиста/петли.',
        alsa_warn='ALSA-режим: микрофон → колонки. Если это колонки, а не наушники, '
                  'возникнет акустическая петля (нарастающий гул). Продолжить?',
        dont_show='Больше не показывать это предупреждение',
        drywet='Сухой/влажный:', gain='Усиление:',
        lowcut='Срез низов, Гц', highcut='Срез верхов, Гц', width='Ширина',
        delay='Эхо, мс', feedback='Повторы', limiter='Лимитер', pingpong='Пинг-понг',
        drive='Драйв', ring='Кольцо, Гц', tremolo='Тремоло, Гц',
        start='▶ Старт', stop='■ Стоп', log='Лог', sink_on='Виртуальный sink: вкл',
        sink_off='Виртуальный sink: выкл', help='? Справка', close='Закрыть',
        stopped='остановлено', work_pw='работает (PipeWire)', work_alsa='работает (ALSA)',
        err_ir='IR-файл не найден', err_missing='не найден: ',
        err_fb='ОШИБКА: «GPU Reverb» выбран устройством вывода по умолчанию — это '
               'создаёт петлю и нарастающий гул. Оставьте системным выходом колонки, '
               'а «GPU Reverb» выбирайте только в приложениях.',
        log_fb_fallback='Системный выход оказался «GPU Reverb»; играю в реальный выход: {}',
        err_no_sink='ОШИБКА: не удалось определить реальное устройство вывода. '
                    'Проверьте PipeWire/WirePlumber и выберите колонки по умолчанию.',
        log_pw='PipeWire: apps → GPU Reverb → fft_stream → колонки',
        log_mic='Микрофон → GPU Reverb: {}',
        err_mic='Микрофон не найден (нет default source).',
        log_alsa='ALSA: {} → {}', engine_done='движок завершился',
        help_title='Справка — GPU Reverb', restart='Язык изменён. Приложение перезапустится.',
        fx_hint='Эффекты доступны в режиме PipeWire.',
        room3d='3D комната',
        tips={
            'mode': 'PipeWire — обрабатывает звук приложений через виртуальный sink. ALSA — захватывает микрофон/линию и играет в колонки.',
            'lang': 'Язык интерфейса и справки. Сохраняется в конфиге.',
            'ir': 'Импульсный отклик — «отпечаток» помещения. Длинный IR = большое эхо, короткий = суше и разборчивее.',
            'presets': 'Готовые IR: small_room — комната, medium_room — студия, large_hall — зал, cathedral — собор, plate — яркая пластина, slapback — короткое эхо.',
            'folder': 'Открыть папку с IR. Можно положить свои WAV 48 кГц.',
            'room3d': '3D-редактор комнаты: слушатели, источники, траектории, профили эффектов, среда (газ/вода).',
            'capture': 'ALSA-устройство записи (микрофон/линия). Только для ALSA-режима.',
            'output': 'ALSA-устройство вывода. Только для ALSA-режима; лучше наушники.',
            'mix': 'Баланс сухого и реверба: 0 — только голос, 1 — только реверб. Начни с 0.25–0.35, иначе голос «утонет».',
            'gain': 'Уровень после обработки. Выше 1.0 возможен клиппинг; смотри на метр out.',
            'lowcut': 'Срезает низкий гул/рокот/микрофонный фон. Для голоса 80–120 Гц; 0 — выключено.',
            'highcut': 'Срезает шипение и песок. 10–14 кГц делает звук мягче; 0 — выключено.',
            'width': 'Ширина стерео: 1 — как есть, больше 1 — шире, меньше 1 — уже/моно.',
            'delay': 'Эхо: задержка повтора в миллисекундах. 80–150 — слэпбэк, 300+ — дальний повтор.',
            'feedback': 'Сколько эха возвращается в линию. 0.2–0.4 — деликатно; выше 0.6 может гудеть.',
            'drive': 'Насыщение/драйв: делает голос плотнее и агрессивнее, добавляет гармоники. 0 — чисто, 1 — жёстко.',
            'ring': 'Кольцевая модуляция: металлический/робот-голос. 20–60 Гц — «рыцарь смерти», выше — sci-fi.',
            'tremolo': 'Тремоло: пульсация громкости. 2–6 Гц — нервно, 8–12 — быстро.',
            'limiter': 'Мягко ограничивает пики, чтобы не было перегруза и щелчков.',
            'pingpong': 'Эхо попеременно уходит в левый и правый канал.',
            'scene': 'Атмосферный фон (шоссе, лес, болото, вода, дождь). Играет в тот же sink, что и голос.',
            'scene_live': 'Живая генерация: фон создаётся заново кусками, не повторяет один и тот же WAV.',
            'outputs': 'Один общий вход, несколько независимых выходов: у каждого свой sink, IR и эффекты. Можно слушать в колонках и наушниках одновременно.',
            'outputs_apply': 'Сохранить JSON и перезапустить мульти-выходы, если они запущены.',
            'outputs_start': 'Запустить все включённые выходы. Основная обработка Start при этом не нужна.',
            'outputs_stop': 'Остановить все мульти-выходы; общий sink остаётся.',
            'voice_preset': 'Быстрые пресеты: Safe — без гула (mix .35, lowcut 80), Death Knight — металлический голос, Robot — робот, Cave — зал.',
            'sink': 'Виртуальный выход «GPU Reverb» для приложений. Не делай его системным выходом — будет петля.',
            'start': 'Запустить обработку. Если sink ещё нет — создастся автоматически.',
            'stop': 'Остановить обработку и фон. Sink остаётся, если не выключить его вручную.',
        },
    ),
    'en': dict(
        title='GPU Reverb', mode='Mode:', mode_pw='PipeWire (virtual sink)',
        mode_alsa='ALSA (mic → speakers)', lang='Language:', ir='Impulse (IR):',
        ir_preset='IR examples:', ir_folder='IR folder', custom='— custom file —',
        alsa_hint='ALSA mode: no virtual sink (microphone → speakers). Choose PipeWire to use the sink.',
        pw_hint='PipeWire: apps must play into the “GPU Reverb” output, or enable “Microphone → GPU Reverb”. Without input effects and prediction are empty.',
        mic_sink='Microphone → GPU Reverb', mic_hint='Capture the microphone into the virtual sink so effects and prediction work without background audio.',
        devices='ALSA devices', capture='Capture:', output='Output:',
        reverb='Reverb', effects='Effects', scene='Scene', scene_play='▶ Bed',
        voice_preset='Voice preset:',
        scene_stop='■ Bed',        scene_hint='The bed plays into GPU Reverb with your voice.',
        scene_live='∞ Live bed', scene_live_tip='Synthesize the bed endlessly instead of looping a WAV (a bit more CPU).',
        live3d='Live 3D (UDP)', pos='Source position',
        outputs='Outputs', outputs_hint='Several devices at once: JSON with name, target, IR, mix, gain, effects. See docs/multi-output.md.',
        outputs_apply='Apply', outputs_start='▶ All outputs', outputs_stop='■ Outputs',
        outputs_status='status: —',
        scene_playing='Bed: {}', scene_stopped='Bed stopped',
        err_amb='No ambience file — run gen_ambience.py',
        err_sink='Could not create the “GPU Reverb” virtual sink',
        err_sink_lost='The “GPU Reverb” sink disappeared — stopped processing to avoid a feedback loop.',
        err_capture='Capture fell back to the system output instead of “GPU Reverb” — stopped to avoid a whistle/loop.',
        alsa_warn='ALSA mode: microphone → speakers. With speakers (not headphones) '
                  'this creates acoustic feedback (growing hum). Continue?',
        dont_show='Do not show this warning again',
        drywet='Dry/wet:', gain='Gain:',
        lowcut='Low cut, Hz', highcut='High cut, Hz', width='Width',
        delay='Echo, ms', feedback='Feedback', limiter='Limiter', pingpong='Ping-pong',
        drive='Drive', ring='Ring mod, Hz', tremolo='Tremolo, Hz',
        start='▶ Start', stop='■ Stop', log='Log', sink_on='Virtual sink: on',
        sink_off='Virtual sink: off', help='? Help', close='Close',
        stopped='stopped', work_pw='running (PipeWire)', work_alsa='running (ALSA)',
        err_ir='IR file not found', err_missing='not found: ',
        err_fb='ERROR: “GPU Reverb” is the default output device — this creates a '
               'feedback loop and a growing hum. Keep the real speakers as the system '
               'output and select “GPU Reverb” only inside applications.',
        log_fb_fallback='The default output was “GPU Reverb”; using the real output: {}',
        err_no_sink='ERROR: cannot determine the real output device. Check '
                    'PipeWire/WirePlumber and set the speakers as default.',
        log_pw='PipeWire: apps → GPU Reverb → fft_stream → speakers',
        log_mic='Microphone → GPU Reverb: {}',
        err_mic='No microphone found (no default source).',
        log_alsa='ALSA: {} → {}', engine_done='engine exited',
        help_title='Help — GPU Reverb', restart='Language changed. Restarting.',
        fx_hint='Effects are available in PipeWire mode.',
        room3d='3D room',
        tips={
            'mode': 'PipeWire processes app audio through a virtual sink. ALSA captures a microphone/line and plays to speakers.',
            'lang': 'UI and help language; saved in the config.',
            'ir': 'Impulse response — a room fingerprint. Long IR = big reverb; short = drier and clearer.',
            'presets': 'Ready IRs: small_room, medium_room, large_hall, cathedral, plate, slapback.',
            'folder': 'Open the IR folder. You can put your own 48 kHz WAVs there.',
            'room3d': '3D room editor: listeners, sources, trajectories, effect profiles, media (gas/water).',
            'capture': 'ALSA capture device (mic/line). ALSA mode only.',
            'output': 'ALSA playback device. ALSA mode only; headphones recommended.',
            'mix': 'Dry/wet: 0 = voice only, 1 = reverb only. Start at 0.25–0.35 or the voice drowns.',
            'gain': 'Output level after processing. Above 1.0 can clip; watch the out meter.',
            'lowcut': 'Cuts low hum/rumble/mic noise. 80–120 Hz for voice; 0 = off.',
            'highcut': 'Cuts hiss. 10–14 kHz is softer; 0 = off.',
            'width': 'Stereo width: 1 normal, >1 wider, <1 narrower/mono.',
            'delay': 'Echo delay in ms. 80–150 slapback, 300+ distant repeat.',
            'feedback': 'How much echo returns. 0.2–0.4 subtle; above 0.6 can hum.',
            'drive': 'Saturation/drive: denser, more aggressive voice with harmonics. 0 clean, 1 hard.',
            'ring': 'Ring modulation: metallic/robot voice. 20–60 Hz gives a death-knight character.',
            'tremolo': 'Tremolo: volume pulsing. 2–6 Hz nervous, 8–12 Hz fast.',
            'limiter': 'Softly limits peaks to avoid clipping and clicks.',
            'pingpong': 'Echo alternates between left and right.',
            'scene': 'Ambience bed (highway/forest/bog/underwater/rain) playing into the same sink as the voice.',
            'scene_live': 'Live generation: the bed is synthesized in fresh chunks instead of looping one WAV.',
            'outputs': 'One shared input, several independent outputs: each with its own sink, IR and effects. Listen on speakers and headphones at once.',
            'outputs_apply': 'Save the JSON and restart multi-outputs if they are running.',
            'outputs_start': 'Start all enabled outputs. The main Start pipeline is not required.',
            'outputs_stop': 'Stop all multi-outputs; the shared sink stays.',
            'voice_preset': 'Quick presets: Safe — no hum (mix .35, lowcut 80), Death Knight — metallic voice, Robot — ring-mod robot, Cave — big hall.',
            'sink': 'Virtual “GPU Reverb” output for apps. Never make it the system default — feedback loop.',
            'start': 'Start processing; the sink is created automatically if missing.',
            'stop': 'Stop processing and the ambience bed. The sink stays unless you switch it off.',
        },
    ),
}

HELP_RU = """GPU Reverb — справка

ЧТО ТАКОЕ IR
IR (импульсный отклик) — «отпечаток» помещения: короткая запись хлопка/свипа
или синтетическое затухание. Свёртка аудио с IR добавляет те же отражения.
Длина ≈ размер помещения: 0.3–0.5 с — комната, 1–1.5 с — студия/пластина,
2–4 с — зал/собор.

ПРЕСЕТЫ
small_room 0.45 с, medium_room 1.0 с, large_hall 2.5 с, cathedral 4 с,
plate 1.2 с, slapback 0.35 с. «Папка IR» открывает каталог, можно класть свои WAV.
Подробный гайд — docs/irs.md.

РЕЖИМЫ
PipeWire — системный звук: создаётся выход «GPU Reverb». Выбирайте его
в приложениях (НЕ делайте устройством по умолчанию — иначе петля и гул).
ALSA — микрофон/линия → колонки.

РУЧКИ
Сухой/влажный: 0 — только оригинал, 1 — только реверб (начните с 0.25–0.4).
Усиление: общий уровень; следите за метром out (не должен стоять на 1.0).
Срез низов/верхов: убирает бубнёж/шипение (0 = выключено).
Ширина: 1 — как есть, >1 — шире, <1 — уже.
Эхо/Повторы: задержка в мс и feedback (0.2–0.4 — деликатно).
Лимитер: мягко ограничивает пики, защищает от клиппинга.
Пинг-понг: эхо перекидывается между каналами.
Сцена: шоссе/лес/болото/вода/дождь — фон играет в GPU Reverb вместе с голосом.
Защита от петли: не делайте GPU Reverb устройством по умолчанию; движок
сам режет громкость (GUARD), если пик долго выше нормы.

КАК СДЕЛАТЬ IR
1) Запись: свип/хлопок + деконволюция (Reaper/Ardour, sox, scipy).
2) Синтетика: python3 gen_irs.py my_irs (чистый Python).
3) Библиотеки: OpenAIR, EchoThief, IRCAM, Voxengo.
4) HRTF: CIPIC / MIT KEMAR (ir_l/ir_r) для scene3d.py.

РЕЦЕПТЫ
Речь: medium_room/plate, mix 0.2–0.3, lowcut 80, highcut 12000.
Вокал: plate, mix 0.3–0.4. Зал: large_hall, mix 0.4–0.6.
Гитара: slapback, mix 0.25–0.35, delay 90–140 мс.

ОГРАНИЧЕНИЯ
ALSA-режим моно; позиционный звук — офлайн (scene3d.py).
"""

HELP_EN = """GPU Reverb — help

WHAT IS AN IR
An impulse response is the acoustic fingerprint of a space: a recorded clap or
sweep, or a synthetic decay. Convolving audio with an IR adds those reflections.
Length ≈ room size: 0.3–0.5 s room, 1–1.5 s studio/plate, 2–4 s hall/cathedral.

PRESETS
small_room 0.45 s, medium_room 1.0 s, large_hall 2.5 s, cathedral 4 s,
plate 1.2 s, slapback 0.35 s. “IR folder” opens the directory; drop your own WAVs.
Full guide: docs/irs.md.

MODES
PipeWire — system audio: creates the “GPU Reverb” output. Select it in apps
(do NOT make it the default device — that creates a feedback loop and hum).
ALSA — microphone/line → speakers.

CONTROLS
Dry/wet: 0 = dry only, 1 = wet only (start at 0.25–0.4).
Gain: output level; keep the out meter below 1.0.
Low/high cut: removes rumble/hiss (0 = off).
Width: 1 = normal, >1 wider, <1 narrower.
Echo/Feedback: delay in ms and feedback (0.2–0.4 is subtle).
Limiter: soft-clips peaks, protects against clipping.
Ping-pong: echo alternates between channels.
Scene: highway/forest/bog/underwater/rain — the bed plays into GPU Reverb with your voice.
Loop guard: never make GPU Reverb the default output; the engine cuts gain (GUARD)
if peaks stay too high.

MAKING IRs
1) Record a sweep/clap and deconvolve (Reaper/Ardour, sox, scipy).
2) Synthetic: python3 gen_irs.py my_irs (pure Python).
3) Libraries: OpenAIR, EchoThief, IRCAM, Voxengo.
4) HRTF: CIPIC / MIT KEMAR (ir_l/ir_r) for scene3d.py.

RECIPES
Speech: medium_room/plate, mix 0.2–0.3, lowcut 80, highcut 12000.
Vocals: plate, mix 0.3–0.4. Hall: large_hall, mix 0.4–0.6.
Guitar: slapback, mix 0.25–0.35, delay 90–140 ms.

LIMITATIONS
ALSA mode is mono; positional audio is offline (scene3d.py).
"""

HELP_TEXT = {'ru': HELP_RU, 'en': HELP_EN}


def read_lang():
    try:
        for line in open(CONF, encoding='utf-8'):
            if line.startswith('LANG='):
                v = line.split('=', 1)[1].strip()
                if v in ('ru', 'en'):
                    return v
    except Exception:
        pass
    return 'ru' if 'ru' in os.environ.get('LANG', '').lower() else 'en'


def save_lang(lang):
    try:
        lines = open(CONF, encoding='utf-8').read().splitlines()
    except Exception:
        lines = []
    out, done = [], False
    for line in lines:
        if line.startswith('LANG='):
            out.append('LANG=' + lang); done = True
        else:
            out.append(line)
    if not done:
        out.append('LANG=' + lang)
    try:
        os.makedirs(os.path.dirname(CONF), exist_ok=True)
        open(CONF, 'w', encoding='utf-8').write('\n'.join(out) + '\n')
    except Exception:
        pass


def read_config_ir():
    try:
        for line in open(CONF, encoding='utf-8'):
            if line.startswith('IR='):
                p = line.split('=', 1)[1].strip()
                if p and os.path.exists(p):
                    return p
    except Exception:
        pass
    return None


def read_config_all():
    d = {}
    try:
        for line in open(CONF, encoding='utf-8'):
            if '=' in line and not line.lstrip().startswith('#'):
                k, v = line.split('=', 1)
                d[k.strip()] = v.strip()
    except Exception:
        pass
    return d


def save_config(updates):
    try:
        lines = open(CONF, encoding='utf-8').read().splitlines()
    except Exception:
        lines = []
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
    try:
        os.makedirs(os.path.dirname(CONF), exist_ok=True)
        tmp = CONF + '.tmp'
        open(tmp, 'w', encoding='utf-8').write('\n'.join(out) + '\n')
        os.replace(tmp, CONF)
    except Exception:
        pass


LANG = read_lang()
T = STR[LANG]


def load_css():
    try:
        Gtk.Settings.get_default().set_property('gtk-application-prefer-dark-theme', True)
    except Exception:
        pass
    provider = Gtk.CssProvider()
    path = os.path.join(HERE, 'style.css')
    try:
        if os.path.exists(path):
            provider.load_from_path(path)
        else:
            provider.load_from_data(b'window{background:#0b0d17;color:#e8e9f3}')
        screen = Gdk.Screen.get_default()
        if screen:
            Gtk.StyleContext.add_provider_for_screen(
                screen, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    except Exception:
        pass


class App(Gtk.Window):
    def __init__(self):
        super().__init__(title=T['title'])
        load_css()
        self.set_default_size(880, 640)
        self.set_border_width(4)
        self.procs = []
        self.amb = None
        self.mic_proc = None
        self.ir_peaks = []
        self.viz_hist = []
        self.viz_has_peaks = False
        self._restart_id = None
        self._restarting = False
        self._sink_ticks = 0
        self._sink_manual_off = False
        self.running = False
        self.q = queue.Queue()
        kill_old_guis()
        kill_stale_audio()
        trace('App init')

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.add(outer)
        self.add(scroll)

        hero = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        hero.get_style_context().add_class('hero')
        ht = Gtk.Label(label='GPU REVERB', xalign=0)
        ht.get_style_context().add_class('hero-title')
        hs = Gtk.Label(label='Vulkan convolution • IR / HRTF', xalign=0)
        hs.get_style_context().add_class('hero-sub')
        hs.set_valign(Gtk.Align.CENTER)
        hero.pack_start(ht, False, False, 0)
        hero.pack_start(hs, False, False, 0)
        outer.pack_start(hero, False, False, 0)

        # mode + language
        row = Gtk.Box(spacing=8)
        outer.pack_start(row, False, False, 0)
        row.pack_start(Gtk.Label(label=T['mode']), False, False, 0)
        self.mode = Gtk.ComboBoxText()
        self.mode.append('pipewire', T['mode_pw'])
        self.mode.append('alsa', T['mode_alsa'])
        self.mode.set_active_id('pipewire')
        self.mode.connect('changed', self.on_mode_changed)
        row.pack_start(self.mode, False, False, 0)
        row.pack_start(Gtk.Label(label='   ' + T['lang']), False, False, 0)
        self.langbox = Gtk.ComboBoxText()
        self.langbox.append('ru', 'Русский')
        self.langbox.append('en', 'English')
        self.langbox.set_active_id(LANG)
        self.langbox.connect('changed', self.on_lang_changed)
        row.pack_start(self.langbox, False, False, 0)

        self.mode_hint = Gtk.Label(label=T['alsa_hint'], xalign=0)
        self.mode_hint.set_line_wrap(True)
        self.mode_hint.set_visible(False)
        outer.pack_start(self.mode_hint, False, False, 0)

        # IR
        row = Gtk.Box(spacing=8)
        outer.pack_start(row, False, False, 0)
        row.pack_start(Gtk.Label(label=T['ir']), False, False, 0)
        self.ir = Gtk.FileChooserButton(title=T['ir'], action=Gtk.FileChooserAction.OPEN)
        f = Gtk.FileFilter(); f.set_name('WAV'); f.add_pattern('*.wav')
        self.ir.add_filter(f)
        default_ir = read_config_ir() or os.path.join(HERE, 'test_ir.wav')
        if os.path.exists(default_ir):
            self.ir.set_filename(default_ir)
        self.ir.connect('file-set', lambda *_: self.load_ir_peaks())
        row.pack_start(self.ir, True, True, 0)

        graphs = Gtk.Box(spacing=6)
        outer.pack_start(graphs, False, False, 0)
        wave_frame = Gtk.Frame(label='IR')
        graphs.pack_start(wave_frame, True, True, 0)
        self.wave = Gtk.DrawingArea()
        self.wave.set_size_request(320, 48)
        self.wave.connect('draw', self.draw_ir)
        wave_frame.add(self.wave)

        viz_frame = Gtk.Frame(label='peaks / predict')
        graphs.pack_start(viz_frame, True, True, 0)
        self.live = Gtk.DrawingArea()
        self.live.set_size_request(400, 48)
        self.live.connect('draw', self.draw_live)
        viz_frame.add(self.live)

        row = Gtk.Box(spacing=8)
        outer.pack_start(row, False, False, 0)
        row.pack_start(Gtk.Label(label=T['ir_preset']), False, False, 0)
        self.presets = Gtk.ComboBoxText()
        self.presets.connect('changed', self.on_preset_changed)
        row.pack_start(self.presets, True, True, 0)
        b = Gtk.Button(label=T['ir_folder'])
        b.connect('clicked', lambda *_: self.open_ir_folder())
        row.pack_start(b, False, False, 0)

        # ALSA devices
        self.dev_box = Gtk.Frame(label=T['devices'])
        self.dev_box.set_no_show_all(False)
        outer.pack_start(self.dev_box, False, False, 0)
        grid = Gtk.Grid(column_spacing=8, row_spacing=4, margin=6)
        self.dev_box.add(grid)
        grid.attach(Gtk.Label(label=T['capture']), 0, 0, 1, 1)
        self.cap = Gtk.ComboBoxText(); grid.attach(self.cap, 1, 0, 1, 1)
        grid.attach(Gtk.Label(label=T['output']), 0, 1, 1, 1)
        self.play = Gtk.ComboBoxText(); grid.attach(self.play, 1, 1, 1, 1)
        btn = Gtk.Button(label='↻')
        btn.connect('clicked', lambda *_: self.refresh_devices())
        grid.attach(btn, 2, 0, 1, 2)

        # notebook: reverb / effects
        nb = Gtk.Notebook()
        outer.pack_start(nb, False, False, 0)

        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin=6)
        nb.append_page(page, Gtk.Label(label=T['reverb']))
        g = Gtk.Grid(column_spacing=8, row_spacing=4)
        page.pack_start(g, False, False, 0)
        g.attach(Gtk.Label(label=T['drywet']), 0, 0, 1, 1)
        self.mix = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0.0, 1.0, 0.01)
        self.mix.set_value(0.8); self.mix.set_size_request(240, -1); self.mix.set_draw_value(True)
        g.attach(self.mix, 1, 0, 1, 1)
        g.attach(Gtk.Label(label=T['gain']), 0, 1, 1, 1)
        self.gain = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0.0, 3.0, 0.01)
        self.gain.set_value(1.0); self.gain.set_size_request(240, -1); self.gain.set_draw_value(True)
        g.attach(self.gain, 1, 1, 1, 1)
        self.fx_hint = Gtk.Label(label=T['fx_hint'])
        self.fx_hint.set_no_show_all(True)
        page.pack_start(self.fx_hint, False, False, 0)

        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3, margin=2)
        nb.append_page(page, Gtk.Label(label=T['effects']))
        row = Gtk.Box(spacing=8)
        page.pack_start(row, False, False, 0)
        row.pack_start(Gtk.Label(label=T['voice_preset']), False, False, 0)
        self.voice_preset = Gtk.ComboBoxText()
        for pid, label in [('none', '—'), ('safe', 'Safe / Clean'),
                           ('death_knight', 'Death Knight'),
                           ('robot', 'Robot'), ('cave', 'Cave / Hall')]:
            self.voice_preset.append(pid, label)
        self.voice_preset.set_active_id('none')
        self.voice_preset.set_tooltip_text(T['tips']['voice_preset'])
        row.pack_start(self.voice_preset, True, True, 0)
        self.limiter = Gtk.CheckButton(label=T['limiter'])
        self.limiter.set_active(True)
        row.pack_start(self.limiter, False, False, 0)
        self.pingpong = Gtk.CheckButton(label=T['pingpong'])
        row.pack_start(self.pingpong, False, False, 0)
        self.fx_box = Gtk.Grid(column_spacing=6, row_spacing=2)
        self.fx_box.set_column_homogeneous(True)
        page.pack_start(self.fx_box, False, False, 0)

        def fx_scale(label, lo, hi, val, step, row, col):
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
            lab = Gtk.Label(label=label, xalign=0)
            lab.set_ellipsize(3)
            box.pack_start(lab, False, False, 0)
            s = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, lo, hi, step)
            s.set_value(val)
            s.set_size_request(150, -1)
            s.set_draw_value(True)
            box.pack_start(s, False, False, 0)
            self.fx_box.attach(box, col, row, 1, 1)
            return s

        self.lowcut = fx_scale(T['lowcut'], 0, 500, 0, 10, 0, 0)
        self.highcut = fx_scale(T['highcut'], 0, 20000, 0, 100, 0, 1)
        self.width = fx_scale(T['width'], 0.0, 2.0, 1.0, 0.01, 0, 2)
        self.delay = fx_scale(T['delay'], 0, 300, 0, 1, 0, 3)
        self.feedback = fx_scale(T['feedback'], 0.0, 0.9, 0.0, 0.01, 1, 0)
        self.drive = fx_scale(T['drive'], 0.0, 1.0, 0.0, 0.01, 1, 1)
        self.ring = fx_scale(T['ring'], 0.0, 60.0, 0.0, 1.0, 1, 2)
        self.tremolo = fx_scale(T['tremolo'], 0.0, 12.0, 0.0, 0.1, 1, 3)
        self.voice_preset.connect('changed', self.on_voice_preset)

        # scene / streamer ambience
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin=6)
        nb.append_page(page, Gtk.Label(label=T['scene']))
        self.scene_box = page
        row = Gtk.Box(spacing=8)
        page.pack_start(row, False, False, 0)
        self.scene_combo = Gtk.ComboBoxText()
        for sid, label in [('highway', 'Шоссе / Highway'), ('forest', 'Лес / Forest'),
                           ('bog', 'Болото / Bog'), ('underwater', 'Под водой / Underwater'),
                           ('rain', 'Дождь / Rain')]:
            self.scene_combo.append(sid, label)
        self.scene_combo.set_active_id('highway')
        row.pack_start(self.scene_combo, True, True, 0)
        self.scene_play_btn = Gtk.Button(label=T['scene_play'])
        self.scene_play_btn.get_style_context().add_class('suggested-action')
        self.scene_play_btn.connect('clicked', lambda *_: self.play_ambience())
        row.pack_start(self.scene_play_btn, False, False, 0)
        self.room_btn = Gtk.Button(label=T['room3d'])
        self.room_btn.set_tooltip_text(T['tips']['room3d'])
        self.room_btn.connect('clicked', lambda *_: self.open_room_editor())
        row.pack_start(self.room_btn, False, False, 0)
        self.scene_stop_btn = Gtk.Button(label=T['scene_stop'])
        self.scene_stop_btn.connect('clicked', lambda *_: self.stop_ambience())
        row.pack_start(self.scene_stop_btn, False, False, 0)
        self.generative = Gtk.CheckButton(label=T['scene_live'])
        self.generative.set_active(True)
        self.generative.set_tooltip_text(T['tips']['scene_live'])
        page.pack_start(self.generative, False, False, 0)
        self.mic_sink = Gtk.CheckButton(label=T['mic_sink'])
        self.mic_sink.set_tooltip_text(T['mic_hint'])
        self.mic_sink.connect('toggled', self.on_mic_toggle)
        page.pack_start(self.mic_sink, False, False, 0)
        row = Gtk.Box(spacing=8)
        page.pack_start(row, False, False, 0)
        self.live3d = Gtk.CheckButton(label=T['live3d'])
        self.live3d.set_tooltip_text('UDP: echo "x y z [occlusion]" | nc -u -w0 127.0.0.1 9000')
        row.pack_start(self.live3d, False, False, 0)
        self.pos_port = Gtk.SpinButton.new_with_range(1024, 65535, 1)
        self.pos_port.set_value(9000)
        self.pos_port.set_tooltip_text('UDP-порт для координат источника')
        row.pack_start(self.pos_port, False, False, 0)
        self.live3d.connect('toggled', lambda *_: self.schedule_restart())
        self.pos_port.connect('value-changed', lambda *_: self.schedule_restart())

        pos_exp = Gtk.Expander(label=T['pos'])
        pos_exp.set_expanded(False)
        page.pack_start(pos_exp, False, False, 0)
        pos_grid = Gtk.Grid(column_spacing=6, row_spacing=1, margin=2)
        pos_exp.add(pos_grid)
        self.pos_x = self._position_scale(pos_grid, 'X', -5, 5, 0, 0)
        self.pos_y = self._position_scale(pos_grid, 'Y', 0, 5, 1, 1)
        self.pos_z = self._position_scale(pos_grid, 'Z', -2, 2, 0, 2)
        self.pos_occl = self._position_scale(pos_grid, 'OCC', 0, 1, 0, 3)
        for s in (self.pos_x, self.pos_y, self.pos_z, self.pos_occl):
            s.connect('value-changed', self.send_position)
        self.scene_status = Gtk.Label(label=T['scene_hint'], xalign=0)
        page.pack_start(self.scene_status, False, False, 0)

        # multiple output buses (JSON editor)
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin=6)
        nb.append_page(page, Gtk.Label(label=T['outputs']))
        hint = Gtk.Label(label=T['outputs_hint'], xalign=0)
        hint.set_line_wrap(True)
        page.pack_start(hint, False, False, 0)
        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        sw.set_size_request(-1, 90)
        self.outputs_view = Gtk.TextView()
        self.outputs_view.set_monospace(True)
        self.outputs_view.set_editable(True)
        sw.add(self.outputs_view)
        page.pack_start(sw, True, True, 0)
        row = Gtk.Box(spacing=6)
        page.pack_start(row, False, False, 0)
        for label, cb in ((T['outputs_apply'], self.apply_outputs),
                          (T['outputs_start'], self.start_multibus),
                          (T['outputs_stop'], self.stop_multibus)):
            b = Gtk.Button(label=label)
            b.connect('clicked', lambda *_, f=cb: f())
            b.set_tooltip_text(T['tips'].get('outputs', ''))
            row.pack_start(b, False, False, 0)
        self.outputs_status = Gtk.Label(label=T['outputs_status'], xalign=0)
        page.pack_start(self.outputs_status, False, False, 0)

        # buttons
        row = Gtk.Box(spacing=6)
        outer.pack_start(row, False, False, 0)
        self.start_btn = Gtk.Button(label=T['start'])
        self.start_btn.get_style_context().add_class('suggested-action')
        self.start_btn.connect('clicked', lambda *_: self.start())
        row.pack_start(self.start_btn, False, False, 0)
        self.stop_btn = Gtk.Button(label=T['stop'])
        self.stop_btn.get_style_context().add_class('destructive-action')
        self.stop_btn.connect('clicked', lambda *_: self.stop())
        self.stop_btn.set_sensitive(False)
        row.pack_start(self.stop_btn, False, False, 0)
        self.sink_btn = Gtk.Button(label=T['sink_off'])
        self.sink_btn.connect('clicked', lambda *_: self.toggle_sink())
        # Sink is automatic; keep the widget for status/tests but hide it to
        # avoid accidentally turning the capture off next to Start.
        self.sink_btn.set_no_show_all(True)
        self.sink_btn.set_visible(False)
        self.status = Gtk.Label(label=T['stopped'])
        row.pack_start(self.status, False, False, 10)
        self.spinner = Gtk.Spinner()
        self.spinner.set_no_show_all(True)
        self.spinner.set_visible(False)
        row.pack_start(self.spinner, False, False, 0)
        help_btn = Gtk.Button(label=T['help'])
        help_btn.connect('clicked', lambda *_: self.show_help())
        row.pack_start(help_btn, False, False, 6)

        # meters
        frame = Gtk.Frame(label='in / out')
        outer.pack_start(frame, False, False, 0)
        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, margin=2)
        frame.add(vbox)
        self.meter_in = Gtk.LevelBar.new_for_interval(0.0, 1.0)
        self.meter_out = Gtk.LevelBar.new_for_interval(0.0, 1.0)
        for m in (self.meter_in, self.meter_out):
            m.set_size_request(-1, 12)
        vbox.pack_start(self.meter_in, False, False, 0)
        vbox.pack_start(self.meter_out, False, False, 0)

        # log (collapsed by default to keep the window compact)
        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        sw.set_size_request(-1, 80)
        self.logbuf = Gtk.TextBuffer()
        tv = Gtk.TextView(buffer=self.logbuf)
        tv.set_editable(False); tv.set_monospace(True)
        sw.add(tv)
        log_expander = Gtk.Expander(label=T['log'])
        log_expander.set_expanded(False)
        log_expander.add(sw)
        outer.pack_start(log_expander, False, False, 0)
        self.log_expander = log_expander

        self.refresh_devices()
        self.populate_presets()
        self.apply_config_to_ui()
        self.apply_tooltips()
        self.load_ir_peaks()
        self.load_outputs()
        self.say('GPU Reverb • Vulkan DSP ready')
        self.on_mode_changed(self.mode)
        self.refresh_sink_label()
        self.connect('destroy', self.on_close)
        GLib.timeout_add(100, self.poll_queue)
        GLib.idle_add(self.ensure_sink)
        GLib.timeout_add(2500, self.auto_sink_tick)

    def apply_tooltips(self):
        t = T['tips']
        pairs = [
            (self.mode, 'mode'), (self.langbox, 'lang'), (self.ir, 'ir'),
            (self.presets, 'presets'), (self.cap, 'capture'), (self.play, 'output'),
            (self.mix, 'mix'), (self.gain, 'gain'), (self.lowcut, 'lowcut'),
            (self.highcut, 'highcut'), (self.width, 'width'), (self.delay, 'delay'),
            (self.feedback, 'feedback'), (self.drive, 'drive'), (self.ring, 'ring'),
            (self.tremolo, 'tremolo'), (self.limiter, 'limiter'),
            (self.pingpong, 'pingpong'), (self.scene_combo, 'scene'),
            (self.scene_play_btn, 'scene'), (self.scene_stop_btn, 'scene'),
            (self.sink_btn, 'sink'), (self.start_btn, 'start'), (self.stop_btn, 'stop'),
        ]
        for widget, key in pairs:
            widget.set_tooltip_text(t.get(key, ''))

    def on_voice_preset(self, combo):
        pid = combo.get_active_id()
        presets = {
            'safe': {'mix': 0.35, 'gain': 0.8, 'lowcut': 80, 'highcut': 0,
                     'width': 1.0, 'delay': 0, 'feedback': 0,
                     'drive': 0, 'ring': 0, 'tremolo': 0},
            'death_knight': {'mix': 0.45, 'lowcut': 120, 'highcut': 6000,
                             'drive': 0.65, 'ring': 28, 'tremolo': 0,
                             'delay': 120, 'feedback': 0.20},
            'robot': {'mix': 0.35, 'lowcut': 80, 'highcut': 9000,
                      'drive': 0.35, 'ring': 55, 'tremolo': 0,
                      'delay': 0, 'feedback': 0},
            'cave': {'mix': 0.55, 'lowcut': 60, 'highcut': 0,
                     'drive': 0, 'ring': 0, 'tremolo': 0,
                     'delay': 80, 'feedback': 0.25},
        }
        p = presets.get(pid)
        if not p:
            return
        for name, value in p.items():
            getattr(self, name).set_value(value)
        if pid == 'safe':
            self.limiter.set_active(True)
            self.pingpong.set_active(False)
        if not self.running:
            self.save_ui_config()
        self.schedule_restart()

    def apply_config_to_ui(self):
        cfg = read_config_all()
        def num(key, default, lo=None, hi=None):
            try:
                v = float(cfg.get(key, default))
            except Exception:
                v = default
            if lo is not None: v = max(lo, v)
            if hi is not None: v = min(hi, v)
            return v
        self.mix.set_value(num('MIX', 0.35, 0, 1))
        self.gain.set_value(num('GAIN', 0.8, 0, 3))
        self.lowcut.set_value(num('LOWCUT', 80, 0, 500))
        self.highcut.set_value(num('HIGHCUT', 0, 0, 20000))
        self.width.set_value(num('WIDTH', 1.0, 0, 2))
        self.delay.set_value(num('DELAY', 0, 0, 300))
        self.feedback.set_value(num('FEEDBACK', 0, 0, 0.9))
        self.drive.set_value(num('DRIVE', 0, 0, 1))
        self.ring.set_value(num('RING', 0, 0, 60))
        self.tremolo.set_value(num('TREMOLO', 0, 0, 12))
        pos = int(num('POS_PORT', 0, 0, 65535))
        self.live3d.set_active(pos > 0)
        if pos > 0:
            self.pos_port.set_value(pos)
        self.limiter.set_active(cfg.get('LIMITER', '1') != '0')
        self.pingpong.set_active(cfg.get('PINGPONG', '0') == '1')
        if hasattr(self, 'mic_sink'):
            self.mic_sink.set_active(cfg.get('MIC_SINK', '0') == '1')
        mode = cfg.get('MODE', 'pipewire')
        if mode in ('pipewire', 'alsa'):
            self.mode.set_active_id(mode)
        # live parameter changes restart only the processing stage
        for s in (self.mix, self.gain, self.lowcut, self.highcut,
                  self.width, self.delay, self.feedback, self.drive, self.ring, self.tremolo):
            s.connect('value-changed', self.schedule_restart)
        for cb in (self.limiter, self.pingpong):
            cb.connect('toggled', self.schedule_restart)
        self.ir.connect('file-set', lambda *_: self.schedule_restart())

    def _scale(self, grid, label, lo, hi, val, step):
        row = grid.get_property('n-rows') if False else None
        n = len(grid.get_children()) // 2
        grid.attach(Gtk.Label(label=label), 0, n, 1, 1)
        s = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, lo, hi, step)
        s.set_value(val); s.set_size_request(240, -1); s.set_draw_value(True)
        grid.attach(s, 1, n, 1, 1)
        return s

    def _position_scale(self, grid, label, lo, hi, val, row):
        grid.attach(Gtk.Label(label=label), 0, row, 1, 1)
        s = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, lo, hi, 0.05)
        s.set_value(val); s.set_size_request(260, -1); s.set_draw_value(True)
        grid.attach(s, 1, row, 1, 1)
        return s

    def send_position(self, *_):
        if not getattr(self, 'live3d', None) or not self.live3d.get_active():
            return
        try:
            port = int(self.pos_port.get_value())
            msg = (f'{self.pos_x.get_value():.2f} {self.pos_y.get_value():.2f} '
                   f'{self.pos_z.get_value():.2f} {self.pos_occl.get_value():.2f}')
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.sendto(msg.encode(), ('127.0.0.1', port))
            s.close()
        except Exception:
            pass

    # ---------- helpers ----------
    def say(self, text):
        end = self.logbuf.get_end_iter()
        self.logbuf.insert(end, text.rstrip() + '\n')
        if any(x in text for x in ('ОШИБКА', 'ERROR', 'остановлена', 'stopped to avoid')):
            try:
                self.log_expander.set_expanded(True)
            except Exception:
                pass

    def on_mode_changed(self, combo):
        alsa = combo.get_active_id() == 'alsa'
        self.mode_hint.set_text(T['alsa_hint'] if alsa else T['pw_hint'])
        self.mode_hint.set_visible(True)
        if alsa:
            self.stop_mic_sink()
        self.dev_box.set_visible(True)
        self.dev_box.set_sensitive(alsa)
        self.dev_box.set_opacity(1.0 if alsa else 0.42)
        self.sink_btn.set_sensitive(not alsa)
        self.fx_box.set_sensitive(not alsa)
        self.fx_box.set_opacity(1.0 if not alsa else 0.42)
        self.fx_hint.set_visible(alsa)
        if hasattr(self, 'scene_box'):
            self.scene_box.set_sensitive(not alsa)
            self.scene_box.set_opacity(1.0 if not alsa else 0.42)
        self.schedule_restart()

    def ensure_sink(self, attempt=0):
        if self.mode.get_active_id() != 'pipewire':
            return False
        sink = self.default_sink_name()
        if not sink:
            # PipeWire/WirePlumber may still be starting at login
            if attempt < 10:
                GLib.timeout_add(300, lambda: self.ensure_sink(attempt + 1))
            return False
        if sink == 'gpu_reverb':
            return False
        if not self.sink_running():
            self.start_sink()
        return False

    def schedule_restart(self, *_):
        if hasattr(self, 'live'):
            self.live.queue_draw()
        if not self.running or self._restarting:
            return
        if self._restart_id is not None:
            try:
                GLib.source_remove(self._restart_id)
            except Exception:
                pass
        self._restart_id = GLib.timeout_add(450, self.apply_restart)

    def save_ui_config(self):
        ir = self.ir_path()
        updates = {
            'MODE': self.mode.get_active_id() or 'pipewire',
            'MIX': f'{self.mix.get_value():.3f}',
            'GAIN': f'{self.gain.get_value():.3f}',
            'LOWCUT': f'{self.lowcut.get_value():.1f}',
            'HIGHCUT': f'{self.highcut.get_value():.1f}',
            'WIDTH': f'{self.width.get_value():.2f}',
            'DELAY': f'{self.delay.get_value():.1f}',
            'FEEDBACK': f'{self.feedback.get_value():.3f}',
            'DRIVE': f'{self.drive.get_value():.2f}',
            'RING': f'{self.ring.get_value():.1f}',
            'TREMOLO': f'{self.tremolo.get_value():.2f}',
            'POS_PORT': str(int(self.pos_port.get_value()) if self.live3d.get_active() else 0),
            'MIC_SINK': '1' if self.mic_sink.get_active() else '0',
            'LIMITER': '1' if self.limiter.get_active() else '0',
            'PINGPONG': '1' if self.pingpong.get_active() else '0',
        }
        if ir:
            updates['IR'] = ir
        save_config(updates)

    def apply_restart(self):
        self._restart_id = None
        if not self.running:
            return False
        self.save_ui_config()
        self._restarting = True
        try:
            self.cleanup(keep_ambience=True)
            self.start()
        finally:
            self._restarting = False
        return False

    def on_lang_changed(self, combo):
        lang = combo.get_active_id()
        if lang == LANG:
            return
        save_lang(lang)
        md = Gtk.MessageDialog(transient_for=self, flags=0, message_type=Gtk.MessageType.INFO,
                               buttons=Gtk.ButtonsType.OK, text=STR[lang]['restart'])
        md.run(); md.destroy()
        os.execv(sys.executable, [sys.executable, os.path.abspath(__file__)])

    def refresh_devices(self):
        def names(cmd):
            try:
                out = subprocess.run(cmd, capture_output=True, text=True, timeout=5).stdout
            except Exception:
                return ['default']
            res = []
            for line in out.splitlines():
                if line and not line.startswith(' ') and not line.startswith('\t'):
                    if '=' in line or line.startswith('***'):
                        continue
                    res.append(line.strip())
            return ['default'] + res[:40]
        self.cap.remove_all()
        for n in names(['arecord', '-L']):
            self.cap.append_text(n)
        self.cap.set_active(0)
        self.play.remove_all()
        for n in names(['aplay', '-L']):
            self.play.append_text(n)
        self.play.set_active(0)

    def ir_dirs(self):
        cands = [os.path.join(HERE, 'irs'),
                 os.path.join(HERE, '..', '..', 'share', 'gpu-audio', 'irs'),
                 os.path.expanduser('~/.local/share/gpu-audio/irs')]
        out = []
        for c in cands:
            c = os.path.abspath(c)
            if os.path.isdir(c) and c not in out:
                out.append(c)
        return out

    def populate_presets(self):
        self.presets.remove_all()
        found = []
        for d in self.ir_dirs():
            for f in sorted(os.listdir(d)):
                if f.lower().endswith('.wav'):
                    found.append((os.path.splitext(f)[0], os.path.join(d, f)))
        self.preset_paths = dict(found)
        self.presets.append_text(T['custom'])
        for name, _ in found:
            self.presets.append_text(name)
        cur = self.ir.get_filename()
        idx = 0
        if cur:
            for i, (_, path) in enumerate(found, start=1):
                if os.path.abspath(path) == os.path.abspath(cur):
                    idx = i
                    break
        elif found:
            path = self.preset_paths.get('medium_room', found[0][1])
            self.ir.set_filename(path)
            names = [n for n, _ in found]
            idx = 1 + (names.index('medium_room') if 'medium_room' in names else 0)
        self.presets.set_active(idx)

    def on_preset_changed(self, combo):
        name = combo.get_active_text()
        if name and name != T['custom'] and name in getattr(self, 'preset_paths', {}):
            self.ir.set_filename(self.preset_paths[name])
            self.schedule_restart()

    def open_ir_folder(self):
        dirs = self.ir_dirs()
        if dirs:
            subprocess.Popen(['xdg-open', dirs[0]])

    def open_room_editor(self):
        script = os.path.join(HERE, 'room_editor.py')
        if not os.path.exists(script):
            self.say('room_editor.py not found')
            return
        try:
            subprocess.Popen([sys.executable, script], cwd=HERE, start_new_session=True)
        except Exception as e:
            self.say(f'3D editor: {e}')

    def load_ir_peaks(self, buckets=420):
        self.ir_peaks = []
        path = self.ir.get_filename()
        if path and os.path.exists(path):
            try:
                b = open(path, 'rb').read()
                pos = 12; fmt = ch = bits = 0; data = None
                while pos + 8 <= len(b):
                    cid = b[pos:pos+4]; sz = struct.unpack('<I', b[pos+4:pos+8])[0]
                    if cid == b'fmt ':
                        fmt, ch, sr, br, ba, bits = struct.unpack('<HHIIHH', b[pos+8:pos+24])
                    elif cid == b'data':
                        data = b[pos+8:pos+8+sz]; break
                    pos += 8 + sz + (sz & 1)
                if data and ch:
                    if fmt == 3 and bits == 32:
                        a = array('f'); a.frombytes(data)
                    elif fmt == 1 and bits == 16:
                        a = array('h'); a.frombytes(data)
                    else:
                        a = array('h'); a.frombytes(data)
                    frames = len(a) // ch
                    if frames:
                        step = max(1, frames // buckets)
                        for i in range(0, frames, step):
                            p = 0.0
                            for c in range(ch):
                                idx = i * ch + c
                                if idx < len(a):
                                    p = max(p, abs(float(a[idx])))
                            self.ir_peaks.append(p)
                        mx = max(self.ir_peaks) or 1.0
                        self.ir_peaks = [v / mx for v in self.ir_peaks]
            except Exception:
                self.ir_peaks = []
        if hasattr(self, 'wave'):
            self.wave.queue_draw()

    def draw_ir(self, widget, cr):
        w = max(1, widget.get_allocated_width())
        h = max(1, widget.get_allocated_height())
        cr.set_source_rgb(0.055, 0.065, 0.11)
        cr.paint()
        cr.set_source_rgba(0.12, 0.14, 0.22, 0.9)
        cr.set_line_width(1)
        cr.move_to(0, h / 2); cr.line_to(w, h / 2); cr.stroke()
        if not self.ir_peaks:
            return
        n = len(self.ir_peaks)
        cr.set_source_rgba(0.49, 0.36, 1.0, 0.95)
        cr.set_line_width(1.6)
        for i, p in enumerate(self.ir_peaks):
            x = i * w / max(1, n - 1)
            y = h / 2 - p * (h / 2 - 3)
            cr.move_to(x, h / 2)
            cr.line_to(x, y)
        cr.stroke()

    def draw_live(self, widget, cr):
        w = max(1, widget.get_allocated_width())
        h = max(1, widget.get_allocated_height())
        cr.set_source_rgb(0.055, 0.065, 0.11)
        cr.paint()
        cr.set_source_rgba(0.12, 0.14, 0.22, 0.9)
        cr.set_line_width(1)
        cr.move_to(0, h / 2); cr.line_to(w, h / 2); cr.stroke()
        split = int(w * 0.68)
        cr.set_source_rgba(0.35, 0.38, 0.52, 0.6)
        cr.move_to(split, 0); cr.line_to(split, h); cr.stroke()
        hist = self.viz_hist
        if not hist:
            return
        n = len(hist)
        step = split / max(1, n)
        # current input/output peak history (mirrored, like an audio editor)
        cr.set_line_width(1.2)
        for i, (vin, vout) in enumerate(hist):
            x = i * step
            a = min(1.0, vout) * (h / 2 - 3)
            b = min(1.0, vin) * (h / 2 - 3)
            cr.set_source_rgba(0.49, 0.36, 1.0, 0.75)
            cr.move_to(x, h / 2 - a); cr.line_to(x, h / 2 + a)
            cr.set_source_rgba(0.12, 0.78, 0.85, 0.55)
            cr.move_to(x, h / 2 - b); cr.line_to(x, h / 2 + b)
        cr.stroke()
        # Prediction: current recent peak + selected IR tail, scaled by the
        # current mix/gain settings.  This makes the faint curve react to the
        # controls instead of following only the last processed sample.
        recent = hist[-256:]
        base = max((max(v[0], v[1]) for v in recent), default=0.0)
        try:
            mix = self.mix.get_value()
            gain = self.gain.get_value()
        except Exception:
            mix, gain = 0.35, 0.8
        pred_peak = min(1.2, base * (1.0 + 1.4 * mix) * max(0.35, gain))
        peaks = self.ir_peaks or [1.0]
        cr.set_source_rgba(0.78, 0.62, 1.0, 0.30)
        cr.set_line_width(1.4)
        for i in range(96):
            x = split + (w - split - 1) * i / 95.0
            k = int(i / 95.0 * (len(peaks) - 1))
            tail = peaks[k]
            a = pred_peak * (0.15 + 0.85 * tail) * (h / 2 - 3)
            cr.move_to(x, h / 2 - a); cr.line_to(x, h / 2 + a)
        cr.stroke()
        # predicted peak guide
        cr.set_source_rgba(0.9, 0.75, 1.0, 0.55)
        cr.set_line_width(1)
        cr.move_to(split, h / 2 - pred_peak * (h / 2 - 3))
        cr.line_to(w, h / 2 - pred_peak * (h / 2 - 3))
        cr.stroke()
        cr.set_font_size(9)
        cr.set_source_rgba(0.12, 0.78, 0.85, 0.8)
        cr.move_to(4, 11); cr.show_text('вход/выход' if LANG == 'ru' else 'in/out')
        cr.set_source_rgba(0.78, 0.62, 1.0, 0.8)
        cr.move_to(split + 4, 11)
        cr.show_text((f'прогноз {pred_peak:.2f}' if LANG == 'ru' else f'predict {pred_peak:.2f}'))

    # ---------- multi-output ----------
    def load_outputs(self):
        if not os.path.exists(OUTPUTS_CONF):
            try:
                subprocess.run([sys.executable, MULTI, 'init'], capture_output=True, timeout=10)
            except Exception:
                pass
        try:
            text = open(OUTPUTS_CONF, encoding='utf-8').read()
        except Exception:
            text = '{\n  "outputs": []\n}'
        self.outputs_view.get_buffer().set_text(text)

    def apply_outputs(self):
        text = self.outputs_view.get_buffer().get_text(
            self.outputs_view.get_buffer().get_start_iter(),
            self.outputs_view.get_buffer().get_end_iter(), True)
        try:
            data = json.loads(text)
            if not isinstance(data.get('outputs'), list):
                raise ValueError('outputs[] missing')
            os.makedirs(os.path.dirname(OUTPUTS_CONF), exist_ok=True)
            open(OUTPUTS_CONF, 'w', encoding='utf-8').write(json.dumps(data, ensure_ascii=False, indent=2))
            self.outputs_status.set_label(T['outputs_apply'])
        except Exception as e:
            self.outputs_status.set_label(f'JSON error: {e}')
            return False
        return True

    def start_multibus(self):
        if not self.apply_outputs():
            return
        try:
            r = subprocess.run([sys.executable, MULTI, 'start'],
                               capture_output=True, text=True, timeout=20)
            self.outputs_status.set_label((r.stdout or r.stderr).strip()[-220:] or T['outputs_start'])
        except Exception as e:
            self.outputs_status.set_label(f'{type(e).__name__}: {e}')

    def stop_multibus(self):
        try:
            r = subprocess.run([sys.executable, MULTI, 'stop'],
                               capture_output=True, text=True, timeout=10)
            self.outputs_status.set_label((r.stdout or r.stderr).strip()[-220:] or T['outputs_stop'])
        except Exception as e:
            self.outputs_status.set_label(f'{type(e).__name__}: {e}')

    # ---------- streamer ambience ----------
    def ambience_dirs(self):
        cands = [os.path.join(HERE, 'ambience'),
                 os.path.join(HERE, '..', '..', 'share', 'gpu-audio', 'ambience'),
                 os.path.expanduser('~/.local/share/gpu-audio/ambience')]
        out = []
        for c in cands:
            c = os.path.abspath(c)
            if os.path.isdir(c) and c not in out:
                out.append(c)
        return out

    def ambience_path(self, name):
        for d in self.ambience_dirs():
            p = os.path.join(d, f'ambience_{name}.wav')
            if os.path.exists(p):
                return p
        return None

    def play_ambience(self):
        if self.mode.get_active_id() == 'alsa':
            self.scene_status.set_label(T['fx_hint'])
            return
        name = self.scene_combo.get_active_id() or 'highway'
        path = self.ambience_path(name)
        stream = os.path.join(HERE, 'ambience_stream.py')
        gen = self.generative.get_active() and os.path.exists(stream)
        if not gen and not path:
            self.scene_status.set_label(T['err_amb'])
            return
        if self.default_sink_name() == 'gpu_reverb':
            self.scene_status.set_label(T['err_fb'])
            return
        if not self.sink_running():
            self.start_sink()
            if not self.sink_running():
                self.scene_status.set_label(T['err_sink'])
                return
        if not self.running:
            self.start()
            if not self.running:
                return
        self.stop_ambience()
        if gen:
            cmd = (f'{shlex.quote(sys.executable)} {shlex.quote(stream)} '
                   f'--scene {shlex.quote(name)} | '
                   f'pw-play --target gpu_reverb --rate {RATE} --channels 2 --format f32 -')
            label = T['scene_playing'].format(name + ' ∞')
        else:
            cmd = ('while :; do pw-play --target gpu_reverb -- "$1" '
                   '>/dev/null 2>&1 || sleep 0.3; done')
            label = T['scene_playing'].format(name)
        if gen:
            args = ['bash', '-c', cmd]
        else:
            args = ['bash', '-c', cmd, 'bash', path]
        self.amb = subprocess.Popen(args,
                                    start_new_session=True,
                                    preexec_fn=_child_setup,
                                    stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL)
        self.scene_status.set_label(label)
        self.save_pids()

    def stop_ambience(self):
        amb = getattr(self, 'amb', None)
        if amb is not None:
            try:
                os.killpg(os.getpgid(amb.pid), signal.SIGTERM)
            except Exception:
                pass
            try:
                amb.wait(timeout=1)
            except Exception:
                pass
            self.amb = None
        if hasattr(self, 'scene_status'):
            self.scene_status.set_label(T['scene_stopped'])
        self.save_pids()

    def find_input_source(self):
        """Find a real capture device (never the sink monitor)."""
        try:
            out = subprocess.run(['wpctl', 'status'], capture_output=True, text=True,
                                 timeout=3).stdout
        except Exception:
            return ''
        in_sources = False
        for line in out.splitlines():
            if 'Sources:' in line:
                in_sources = True
                continue
            if in_sources and 'Source endpoints' in line:
                break
            if not in_sources:
                continue
            import re
            m = re.search(r'(\d+)\.', line)
            if not m:
                continue
            try:
                info = subprocess.run(['wpctl', 'inspect', m.group(1)],
                                      capture_output=True, text=True, timeout=2).stdout
            except Exception:
                continue
            for l in info.splitlines():
                if 'node.name' in l:
                    name = l.split('=', 1)[1].strip().strip('"')
                    if name and 'monitor' not in name and (
                            name.startswith('alsa_input') or name.startswith('bluez') or
                            name.startswith('usbstream')):
                        return name
        return ''

    def default_source_name(self):
        name = self.find_input_source()
        if name:
            return name
        try:
            out = subprocess.run(['wpctl', 'inspect', '@DEFAULT_AUDIO_SOURCE@'],
                                 capture_output=True, text=True, timeout=3).stdout
            for line in out.splitlines():
                if 'node.name' in line:
                    n = line.split('=', 1)[1].strip().strip('"')
                    if 'monitor' not in n and n != self.default_sink_name():
                        return n
        except Exception:
            pass
        return ''

    def start_mic_sink(self):
        if self.mode.get_active_id() != 'pipewire':
            return
        if self.mic_proc is not None and self.mic_proc.poll() is None:
            return
        if not self.sink_running():
            self.start_sink()
        src = self.default_source_name()
        if not src:
            self.say(T['err_mic'])
            return
        cmd = (f'pw-record --target {shlex.quote(src)} --channels 1 --rate 48000 --format f32 - '
               f'| pw-play --target gpu_reverb --channels 1 --rate 48000 --format f32 -')
        try:
            self.mic_proc = subprocess.Popen(['bash', '-c', cmd],
                                             start_new_session=True,
                                             preexec_fn=_child_setup,
                                             stdout=subprocess.DEVNULL,
                                             stderr=subprocess.DEVNULL)
            trace(f'mic->sink started src={src} pid={self.mic_proc.pid}')
            self.say(T['log_mic'].format(src))
            self.save_pids()
        except Exception as e:
            self.say(f'mic: {e}')

    def stop_mic_sink(self):
        mic = getattr(self, 'mic_proc', None)
        if mic is not None:
            try:
                os.killpg(os.getpgid(mic.pid), signal.SIGTERM)
            except Exception:
                pass
            try:
                mic.wait(timeout=1)
            except Exception:
                pass
            self.mic_proc = None
            self.save_pids()

    def on_mic_toggle(self, btn):
        if btn.get_active():
            if self.mode.get_active_id() == 'pipewire':
                if self.running:
                    self.start_mic_sink()
        else:
            self.stop_mic_sink()
        if hasattr(self, 'mix'):
            self.save_ui_config()

    def show_help(self):
        dlg = Gtk.Dialog(title=T['help_title'], transient_for=self)
        dlg.add_button(T['close'], Gtk.ResponseType.CLOSE)
        dlg.set_default_size(780, 660)
        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        sw.set_size_request(740, 560)
        tv = Gtk.TextView()
        tv.set_editable(False)
        tv.set_wrap_mode(Gtk.WrapMode.WORD)
        tv.set_left_margin(12); tv.set_right_margin(12)
        tv.set_top_margin(12); tv.set_bottom_margin(12)
        tv.get_buffer().set_text(HELP_TEXT[LANG])
        sw.add(tv)
        dlg.get_content_area().pack_start(sw, True, True, 0)
        dlg.show_all()
        dlg.run()
        dlg.destroy()

    def default_sink_name(self):
        try:
            out = subprocess.run(['wpctl', 'inspect', '@DEFAULT_AUDIO_SINK@'],
                                 capture_output=True, text=True, timeout=3).stdout
            for line in out.splitlines():
                if 'node.name' in line:
                    return line.split('=', 1)[1].strip().strip('"')
        except Exception:
            pass
        return ''

    def find_speaker_sink(self):
        """Find a real output if the default sink is our own loopback."""
        try:
            out = subprocess.run(['wpctl', 'status'], capture_output=True, text=True,
                                 timeout=3).stdout
        except Exception:
            return ''
        in_sinks = False
        import re
        for line in out.splitlines():
            if 'Sinks:' in line:
                in_sinks = True
                continue
            if in_sinks and 'Sources:' in line:
                break
            if not in_sinks:
                continue
            m = re.search(r'(\d+)\.', line)
            if not m:
                continue
            try:
                info = subprocess.run(['wpctl', 'inspect', m.group(1)],
                                      capture_output=True, text=True, timeout=2).stdout
            except Exception:
                continue
            for l in info.splitlines():
                if 'node.name' in l:
                    name = l.split('=', 1)[1].strip().strip('"')
                    if name and name != 'gpu_reverb' and (
                            name.startswith('alsa_output') or name.startswith('bluez')):
                        return name
        return ''

    def sink_running(self):
        try:
            return subprocess.run(['bash', SINK_SH, 'status'], capture_output=True).returncode == 0
        except Exception:
            return False

    def refresh_sink_label(self):
        self.sink_btn.set_label(T['sink_on'] if self.sink_running() else T['sink_off'])

    def start_sink(self):
        trace('start_sink')
        r = subprocess.run(['bash', SINK_SH, 'start'], capture_output=True, text=True)
        self.say(r.stdout.strip() or r.stderr.strip())
        trace(f'start_sink rc={r.returncode} out={r.stdout.strip()} err={r.stderr.strip()}')
        self.refresh_sink_label()
        return self.sink_running()

    def stop_sink(self):
        trace('stop_sink')
        r = subprocess.run(['bash', SINK_SH, 'stop'], capture_output=True, text=True)
        self.say(r.stdout.strip() or r.stderr.strip())
        trace(f'stop_sink rc={r.returncode} out={r.stdout.strip()}')
        self.refresh_sink_label()

    def toggle_sink(self):
        if self.sink_running():
            self._sink_manual_off = True
            self.stop_ambience()
            self.stop_sink()
        else:
            self._sink_manual_off = False
            self.start_sink()

    def auto_sink_tick(self):
        if self.mode.get_active_id() == 'pipewire' and not self._sink_manual_off:
            if not self.sink_running():
                trace('auto_sink_tick: sink missing -> start')
                self.start_sink()
        return True

    def ir_path(self):
        return self.ir.get_filename()

    def fx_args(self):
        a = ['--lowcut', f'{self.lowcut.get_value():.0f}',
             '--highcut', f'{self.highcut.get_value():.0f}',
             '--width', f'{self.width.get_value():.2f}',
             '--delay', f'{self.delay.get_value():.0f}',
             '--feedback', f'{self.feedback.get_value():.3f}',
             '--drive', f'{self.drive.get_value():.2f}',
             '--ring', f'{self.ring.get_value():.1f}',
             '--tremolo', f'{self.tremolo.get_value():.2f}']
        if self.live3d.get_active():
            a += ['--pos-udp', str(int(self.pos_port.get_value()))]
        if self.limiter.get_active():
            a.append('--limit')
        if self.pingpong.get_active():
            a.append('--pingpong')
        return a

    # ---------- run ----------
    def start(self):
        trace(f'start called running={self.running} mode={self.mode.get_active_id()}')
        if self.running:
            return
        mode = self.mode.get_active_id()
        if getattr(self, '_viz_mode', None) != mode:
            self.viz_hist = []
            self.viz_has_peaks = False
            self._viz_mode = mode
        self.save_ui_config()
        ir = self.ir_path()
        if not ir or not os.path.exists(ir):
            self.say(T['err_ir'])
            return
        if self.mode.get_active_id() == 'pipewire':
            self._sink_manual_off = False
            sink = self.default_sink_name()
            if not sink:
                self.say(T['err_no_sink'])
                return
            if sink == 'gpu_reverb':
                alt = self.find_speaker_sink()
                if not alt:
                    self.say(T['err_fb'])
                    return
                self.say(T['log_fb_fallback'].format(alt))
                sink = alt
            if not self.sink_running():
                self.start_sink()
                if not self.sink_running():
                    self.say(T['err_sink'])
                    return
            self.run_pipewire(ir, sink)
            if self.mic_sink.get_active():
                self.start_mic_sink()
        else:
            self.stop_mic_sink()
            if read_config_all().get('ALSA_WARNED') == '1':
                self.run_alsa(ir)
                return
            md = Gtk.MessageDialog(transient_for=self, flags=0,
                                   message_type=Gtk.MessageType.WARNING,
                                   buttons=Gtk.ButtonsType.OK_CANCEL,
                                   text=T['alsa_warn'])
            cb = Gtk.CheckButton(label=T['dont_show'])
            md.get_content_area().pack_start(cb, False, False, 6)
            md.show_all()
            resp = md.run()
            checked = cb.get_active()
            md.destroy()
            if resp != Gtk.ResponseType.OK:
                return
            if checked:
                save_config({'ALSA_WARNED': '1'})
            self.run_alsa(ir)

    def run_pipewire(self, ir, sink):
        try:
            trace('pipewire fx ' + ' '.join(self.fx_args()))
            rec = subprocess.Popen(
                ['pw-record', '--target', 'gpu_reverb',
                 '--properties', 'stream.capture.sink=true',
                 '--rate', str(RATE), '--channels', '2', '--format', 'f32', '-'],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True,
                preexec_fn=_child_setup)
            eng = subprocess.Popen(
                [ENGINE, ir, '--channels', '2', '--status', '--viz',
                 '--mix', f'{self.mix.get_value():.3f}', '--gain', f'{self.gain.get_value():.3f}'] + self.fx_args() + ['--guard', '--warmup', '2'],
                stdin=rec.stdout, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
                preexec_fn=_child_setup)
            rec.stdout.close()
            play_cmd = ['pw-play', '--rate', str(RATE), '--channels', '2', '--format', 'f32']
            if sink:
                play_cmd += ['--target', sink]
            play_cmd.append('-')
            play = subprocess.Popen(play_cmd, stdin=eng.stdout, stderr=subprocess.DEVNULL, start_new_session=True,
                                    preexec_fn=_child_setup)
            eng.stdout.close()
        except FileNotFoundError as e:
            self.say(T['err_missing'] + str(e.filename))
            return
        self.procs = [rec, eng, play]
        self.save_pids()
        self.running = True
        trace(f'pipewire started pids={[p.pid for p in self.procs]}')
        self.start_btn.set_sensitive(False)
        self.stop_btn.set_sensitive(True)
        self.spinner.set_visible(True)
        self.spinner.start()
        self.status.set_label(T['work_pw'])
        self.say(T['log_pw'])
        self.start_reader(eng)
        self._sink_ticks = 0
        GLib.timeout_add(700, self.verify_capture)
        if self.live3d.get_active():
            GLib.timeout_add(500, self.send_position)

    def run_alsa(self, ir):
        args = [LIVE, '--ir', ir,
                '--capture', self.cap.get_active_text() or 'default',
                '--playback', self.play.get_active_text() or 'default',
                '--mix', f'{self.mix.get_value():.3f}', '--gain', f'{self.gain.get_value():.3f}',
                '--viz'] + self.fx_args() + ['--guard']
        trace('alsa fx ' + ' '.join(self.fx_args()))
        try:
            p = subprocess.Popen(args, stderr=subprocess.PIPE, start_new_session=True,
                                 preexec_fn=_child_setup)
        except FileNotFoundError:
            self.say(T['err_missing'] + 'fft_live')
            return
        self.procs = [p]
        self.save_pids()
        self.running = True
        self.start_btn.set_sensitive(False)
        self.stop_btn.set_sensitive(True)
        self.spinner.set_visible(True)
        self.spinner.start()
        self.status.set_label(T['work_alsa'])
        self.say(T['log_alsa'].format(self.cap.get_active_text(), self.play.get_active_text()))
        self.start_reader(p)

    def start_reader(self, proc):
        def loop():
            for raw in iter(proc.stderr.readline, b''):
                line = raw.decode('utf-8', 'replace').strip()
                if line.startswith('STATUS '):
                    try:
                        _, a, b = line.split()
                        self.q.put(('status', float(a), float(b)))
                    except Exception:
                        pass
                elif line.startswith('VIZ '):
                    try:
                        vals = [float(x) for x in line.split()[1:]]
                        if len(vals) >= 4:
                            self.q.put(('peaks', list(zip(vals[0::2], vals[1::2]))))
                    except Exception:
                        pass
                elif line:
                    self.q.put(('log', line))
            self.q.put(('done', proc))
        threading.Thread(target=loop, daemon=True).start()

    def poll_queue(self):
        try:
            while True:
                item = self.q.get_nowait()
                if item[0] == 'status':
                    self.meter_in.set_value(min(1.0, item[1]))
                    self.meter_out.set_value(min(1.0, item[2]))
                    if not self.viz_has_peaks:
                        self.viz_hist.append((min(1.0, item[1]), min(1.0, item[2])))
                        if len(self.viz_hist) > 180:
                            self.viz_hist.pop(0)
                        self.live.queue_draw()
                elif item[0] == 'peaks':
                    self.viz_has_peaks = True
                    self.viz_hist.extend(item[1])
                    if len(self.viz_hist) > 1024:
                        self.viz_hist = self.viz_hist[-1024:]
                    self.live.queue_draw()
                elif item[0] == 'log':
                    self.say(item[1])
                elif item[0] == 'done':
                    self.finished(item[1])
        except queue.Empty:
            pass
        # The sink/capture watchdog is meaningful only in PipeWire mode.
        # ALSA mode uses microphone/line capture (fft_live) and has no sink.
        if self.running and not self._restarting and self.mode.get_active_id() == 'pipewire':
            self._sink_ticks += 1
            if self._sink_ticks % 10 == 0:
                if not self.sink_running():
                    trace('watchdog: sink missing -> cleanup')
                    self.say(T['err_sink_lost'])
                    self.cleanup()
                    self.status.set_label(T['err_sink_lost'])
                elif not self.capture_ok():
                    trace('watchdog: capture wrong -> cleanup')
                    self.say(T['err_capture'])
                    self.cleanup()
                    self.status.set_label(T['err_capture'])
        return True

    def capture_ok(self):
        try:
            out = subprocess.run(['pw-link', '-l'], capture_output=True, text=True,
                                 timeout=1.5).stdout
            return 'gpu_reverb:monitor' in out and 'pw-record:input' in out
        except Exception:
            return False

    def verify_capture(self, tries=0):
        if not self.running or self._restarting:
            return False
        if self.capture_ok():
            return False
        if tries < 6:
            GLib.timeout_add(200, lambda: self.verify_capture(tries + 1))
            return False
        self.say(T['err_capture'])
        self.cleanup()
        self.status.set_label(T['err_capture'])
        return False

    def finished(self, proc=None):
        if proc is not None and proc not in self.procs:
            return
        trace(f'finished proc={getattr(proc, "pid", None)} running={self.running}')
        if self.running:
            self.say(T['engine_done'])
        self.cleanup()

    def save_pids(self):
        try:
            os.makedirs(CACHE, exist_ok=True)
            pids = [p.pid for p in self.procs]
            amb = getattr(self, 'amb', None)
            if amb is not None and amb.poll() is None:
                pids.append(amb.pid)
            mic = getattr(self, 'mic_proc', None)
            if mic is not None and mic.poll() is None:
                pids.append(mic.pid)
            open(PID_FILE, 'w').write(' '.join(str(p) for p in pids) + '\n')
        except Exception:
            pass

    def cleanup(self, keep_ambience=False):
        trace(f'cleanup keep_ambience={keep_ambience} running={self.running} procs={len(self.procs)}')
        if not keep_ambience:
            self.stop_mic_sink()
            self.stop_ambience()
        for p in self.procs:
            try:
                os.killpg(os.getpgid(p.pid), signal.SIGTERM)
            except Exception:
                try:
                    if p.poll() is None:
                        p.terminate()
                except Exception:
                    pass
        for p in self.procs:
            try:
                p.wait(timeout=1)
            except Exception:
                try:
                    os.killpg(os.getpgid(p.pid), signal.SIGKILL)
                except Exception:
                    try: p.kill()
                    except Exception: pass
        self.procs = []
        try:
            os.unlink(PID_FILE)
        except Exception:
            pass
        self.running = False
        self.spinner.stop()
        self.spinner.set_visible(False)
        self.start_btn.set_sensitive(True)
        self.stop_btn.set_sensitive(False)
        self.status.set_label(T['stopped'])

    def on_close(self, *_):
        trace('on_close')
        # Closing the window must not leave a silent/whistling process behind.
        self.cleanup()
        self.stop_ambience()
        self.stop_sink()
        try:
            if Gtk.main_level() > 0:
                Gtk.main_quit()
        except Exception:
            pass

    def stop(self):
        self.cleanup()
        self.refresh_sink_label()


def main():
    lock = None
    try:
        os.makedirs(CACHE, exist_ok=True)
        lock = open(LOCK_FILE, 'a+')
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        # A previous process can be alive without a visible window (old builds
        # did not quit on destroy).  Replace it instead of silently exiting.
        trace('lock busy: replacing old GUI')
        kill_old_guis()
        time.sleep(0.5)
        try:
            if lock is not None:
                lock.close()
            lock = open(LOCK_FILE, 'a+')
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except Exception:
            print('GPU Reverb GUI уже запущен', file=sys.stderr)
            return
    except Exception:
        lock = None
    if lock is not None:
        try:
            lock.seek(0); lock.truncate(); lock.write(str(os.getpid())); lock.flush()
        except Exception:
            pass
    app = App()
    app.show_all()
    atexit.register(app.on_close)

    def on_signal(_sig, _frame):
        try:
            app.on_close()
        except Exception:
            pass
        Gtk.main_quit()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    try:
        Gtk.main()
    finally:
        try:
            app.on_close()
        except Exception:
            pass
        if lock is not None:
            try:
                fcntl.flock(lock, fcntl.LOCK_UN)
                lock.close()
            except Exception:
                pass


if __name__ == '__main__':
    main()
