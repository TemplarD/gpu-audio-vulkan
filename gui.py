#!/usr/bin/python3
"""GPU Reverb — GTK3 control panel (RU/EN).

Modes:
  * PipeWire: virtual sink "GPU Reverb"; apps output to it, the monitor is
    captured, processed on the GPU and played to the real default sink.
  * ALSA: fft_live captures from a mic/line and plays to a device.

Post effects: low/high cut, stereo width, delay/echo, soft limiter.
"""
import os, subprocess, sys, threading, queue
import gi
gi.require_version('Gtk', '3.0')
from gi.repository import Gtk, GLib

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE = os.path.join(HERE, 'fft_stream')
LIVE = os.path.join(HERE, 'fft_live')
SINK_SH = os.path.join(HERE, 'scripts', 'gpu-reverb.sh')
CONF = os.path.expanduser('~/.config/gpu-reverb/config')
RATE = 48000

STR = {
    'ru': dict(
        title='GPU Reverb', mode='Режим:', mode_pw='PipeWire (виртуальный sink)',
        mode_alsa='ALSA (микрофон → колонки)', lang='Язык:', ir='Импульс (IR):',
        ir_preset='Примеры IR:', ir_folder='Папка IR', custom='— свой файл —',
        devices='ALSA-устройства', capture='Захват:', output='Вывод:',
        reverb='Реверб', effects='Эффекты', drywet='Сухой/влажный:', gain='Усиление:',
        lowcut='Срез низов, Гц', highcut='Срез верхов, Гц', width='Ширина',
        delay='Эхо, мс', feedback='Повторы', limiter='Лимитер', pingpong='Пинг-понг',
        start='▶ Старт', stop='■ Стоп', sink_on='Виртуальный sink: вкл',
        sink_off='Виртуальный sink: выкл', help='? Справка', close='Закрыть',
        stopped='остановлено', work_pw='работает (PipeWire)', work_alsa='работает (ALSA)',
        err_ir='IR-файл не найден', err_missing='не найден: ',
        err_fb='ОШИБКА: «GPU Reverb» выбран устройством вывода по умолчанию — это '
               'создаёт петлю и нарастающий гул. Оставьте системным выходом колонки, '
               'а «GPU Reverb» выбирайте только в приложениях.',
        log_pw='PipeWire: apps → GPU Reverb → fft_stream → колонки',
        log_alsa='ALSA: {} → {}', engine_done='движок завершился',
        help_title='Справка — GPU Reverb', restart='Язык изменён. Приложение перезапустится.',
        fx_hint='Эффекты доступны в режиме PipeWire.',
    ),
    'en': dict(
        title='GPU Reverb', mode='Mode:', mode_pw='PipeWire (virtual sink)',
        mode_alsa='ALSA (mic → speakers)', lang='Language:', ir='Impulse (IR):',
        ir_preset='IR examples:', ir_folder='IR folder', custom='— custom file —',
        devices='ALSA devices', capture='Capture:', output='Output:',
        reverb='Reverb', effects='Effects', drywet='Dry/wet:', gain='Gain:',
        lowcut='Low cut, Hz', highcut='High cut, Hz', width='Width',
        delay='Echo, ms', feedback='Feedback', limiter='Limiter', pingpong='Ping-pong',
        start='▶ Start', stop='■ Stop', sink_on='Virtual sink: on',
        sink_off='Virtual sink: off', help='? Help', close='Close',
        stopped='stopped', work_pw='running (PipeWire)', work_alsa='running (ALSA)',
        err_ir='IR file not found', err_missing='not found: ',
        err_fb='ERROR: “GPU Reverb” is the default output device — this creates a '
               'feedback loop and a growing hum. Keep the real speakers as the system '
               'output and select “GPU Reverb” only inside applications.',
        log_pw='PipeWire: apps → GPU Reverb → fft_stream → speakers',
        log_alsa='ALSA: {} → {}', engine_done='engine exited',
        help_title='Help — GPU Reverb', restart='Language changed. Restarting.',
        fx_hint='Effects are available in PipeWire mode.',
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


LANG = read_lang()
T = STR[LANG]


class App(Gtk.Window):
    def __init__(self):
        super().__init__(title=T['title'])
        self.set_default_size(820, 780)
        self.set_border_width(10)
        self.procs = []
        self.running = False
        self.q = queue.Queue()

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.add(outer)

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
        row.pack_start(self.ir, True, True, 0)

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
        page.pack_start(self.fx_hint, False, False, 0)

        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin=6)
        nb.append_page(page, Gtk.Label(label=T['effects']))
        self.fx_box = Gtk.Grid(column_spacing=8, row_spacing=4)
        page.pack_start(self.fx_box, False, False, 0)
        self.lowcut = self._scale(self.fx_box, T['lowcut'], 0, 500, 0, 10)
        self.highcut = self._scale(self.fx_box, T['highcut'], 0, 20000, 0, 100)
        self.width = self._scale(self.fx_box, T['width'], 0.0, 2.0, 1.0, 0.01)
        self.delay = self._scale(self.fx_box, T['delay'], 0, 300, 0, 1)
        self.feedback = self._scale(self.fx_box, T['feedback'], 0.0, 0.9, 0.0, 0.01)
        row = Gtk.Box(spacing=12)
        page.pack_start(row, False, False, 0)
        self.limiter = Gtk.CheckButton(label=T['limiter'])
        self.limiter.set_active(True)
        row.pack_start(self.limiter, False, False, 0)
        self.pingpong = Gtk.CheckButton(label=T['pingpong'])
        row.pack_start(self.pingpong, False, False, 0)

        # buttons
        row = Gtk.Box(spacing=6)
        outer.pack_start(row, False, False, 0)
        self.start_btn = Gtk.Button(label=T['start'])
        self.start_btn.connect('clicked', lambda *_: self.start())
        row.pack_start(self.start_btn, False, False, 0)
        self.stop_btn = Gtk.Button(label=T['stop'])
        self.stop_btn.connect('clicked', lambda *_: self.stop())
        self.stop_btn.set_sensitive(False)
        row.pack_start(self.stop_btn, False, False, 0)
        self.sink_btn = Gtk.Button(label=T['sink_off'])
        self.sink_btn.connect('clicked', lambda *_: self.toggle_sink())
        row.pack_start(self.sink_btn, False, False, 0)
        self.status = Gtk.Label(label=T['stopped'])
        row.pack_start(self.status, False, False, 10)
        help_btn = Gtk.Button(label=T['help'])
        help_btn.connect('clicked', lambda *_: self.show_help())
        row.pack_start(help_btn, False, False, 6)

        # meters
        frame = Gtk.Frame(label='in / out')
        outer.pack_start(frame, False, False, 0)
        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, margin=6)
        frame.add(vbox)
        self.meter_in = Gtk.LevelBar.new_for_interval(0.0, 1.0)
        self.meter_out = Gtk.LevelBar.new_for_interval(0.0, 1.0)
        for m in (self.meter_in, self.meter_out):
            m.set_size_request(-1, 18)
        vbox.pack_start(self.meter_in, False, False, 0)
        vbox.pack_start(self.meter_out, False, False, 0)

        # log
        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        sw.set_size_request(-1, 130)
        outer.pack_start(sw, True, True, 0)
        self.logbuf = Gtk.TextBuffer()
        tv = Gtk.TextView(buffer=self.logbuf)
        tv.set_editable(False); tv.set_monospace(True)
        sw.add(tv)

        self.refresh_devices()
        self.populate_presets()
        self.on_mode_changed(self.mode)
        self.refresh_sink_label()
        self.connect('destroy', lambda *_: self.cleanup())
        GLib.timeout_add(100, self.poll_queue)

    def _scale(self, grid, label, lo, hi, val, step):
        row = grid.get_property('n-rows') if False else None
        n = len(grid.get_children()) // 2
        grid.attach(Gtk.Label(label=label), 0, n, 1, 1)
        s = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, lo, hi, step)
        s.set_value(val); s.set_size_request(240, -1); s.set_draw_value(True)
        grid.attach(s, 1, n, 1, 1)
        return s

    # ---------- helpers ----------
    def say(self, text):
        end = self.logbuf.get_end_iter()
        self.logbuf.insert(end, text.rstrip() + '\n')

    def on_mode_changed(self, combo):
        alsa = combo.get_active_id() == 'alsa'
        self.dev_box.set_sensitive(alsa)
        self.sink_btn.set_sensitive(not alsa)
        self.fx_box.set_sensitive(not alsa)
        self.fx_hint.set_visible(alsa)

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

    def open_ir_folder(self):
        dirs = self.ir_dirs()
        if dirs:
            subprocess.Popen(['xdg-open', dirs[0]])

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

    def sink_running(self):
        try:
            return subprocess.run(['bash', SINK_SH, 'status'], capture_output=True).returncode == 0
        except Exception:
            return False

    def refresh_sink_label(self):
        self.sink_btn.set_label(T['sink_on'] if self.sink_running() else T['sink_off'])

    def toggle_sink(self):
        cmd = 'stop' if self.sink_running() else 'start'
        r = subprocess.run(['bash', SINK_SH, cmd], capture_output=True, text=True)
        self.say(r.stdout.strip() or r.stderr.strip())
        self.refresh_sink_label()

    def ir_path(self):
        return self.ir.get_filename()

    def fx_args(self):
        a = ['--lowcut', f'{self.lowcut.get_value():.0f}',
             '--highcut', f'{self.highcut.get_value():.0f}',
             '--width', f'{self.width.get_value():.2f}',
             '--delay', f'{self.delay.get_value():.0f}',
             '--feedback', f'{self.feedback.get_value():.3f}']
        if self.limiter.get_active():
            a.append('--limit')
        if self.pingpong.get_active():
            a.append('--pingpong')
        return a

    # ---------- run ----------
    def start(self):
        if self.running:
            return
        ir = self.ir_path()
        if not ir or not os.path.exists(ir):
            self.say(T['err_ir'])
            return
        if self.mode.get_active_id() == 'pipewire':
            sink = self.default_sink_name()
            if sink == 'gpu_reverb':
                self.say(T['err_fb'])
                return
            if not self.sink_running():
                self.toggle_sink()
            self.run_pipewire(ir, sink)
        else:
            self.run_alsa(ir)

    def run_pipewire(self, ir, sink):
        try:
            rec = subprocess.Popen(
                ['pw-record', '--target', 'gpu_reverb',
                 '--properties', 'stream.capture.sink=true',
                 '--rate', str(RATE), '--channels', '2', '--format', 'f32', '-'],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            eng = subprocess.Popen(
                [ENGINE, ir, '--channels', '2', '--status',
                 '--mix', f'{self.mix.get_value():.3f}', '--gain', f'{self.gain.get_value():.3f}'] + self.fx_args(),
                stdin=rec.stdout, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            rec.stdout.close()
            play_cmd = ['pw-play', '--rate', str(RATE), '--channels', '2', '--format', 'f32']
            if sink:
                play_cmd += ['--target', sink]
            play_cmd.append('-')
            play = subprocess.Popen(play_cmd, stdin=eng.stdout, stderr=subprocess.DEVNULL)
            eng.stdout.close()
        except FileNotFoundError as e:
            self.say(T['err_missing'] + str(e.filename))
            return
        self.procs = [rec, eng, play]
        self.running = True
        self.start_btn.set_sensitive(False)
        self.stop_btn.set_sensitive(True)
        self.status.set_label(T['work_pw'])
        self.say(T['log_pw'])
        self.start_reader(eng)

    def run_alsa(self, ir):
        args = [LIVE, '--ir', ir,
                '--capture', self.cap.get_active_text() or 'default',
                '--playback', self.play.get_active_text() or 'default',
                '--mix', f'{self.mix.get_value():.3f}', '--gain', f'{self.gain.get_value():.3f}']
        try:
            p = subprocess.Popen(args, stderr=subprocess.PIPE)
        except FileNotFoundError:
            self.say(T['err_missing'] + 'fft_live')
            return
        self.procs = [p]
        self.running = True
        self.start_btn.set_sensitive(False)
        self.stop_btn.set_sensitive(True)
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
                    except ValueError:
                        pass
                elif line:
                    self.q.put(('log', line))
            self.q.put(('done', None))
        threading.Thread(target=loop, daemon=True).start()

    def poll_queue(self):
        try:
            while True:
                item = self.q.get_nowait()
                if item[0] == 'status':
                    self.meter_in.set_value(min(1.0, item[1]))
                    self.meter_out.set_value(min(1.0, item[2]))
                elif item[0] == 'log':
                    self.say(item[1])
                elif item[0] == 'done':
                    self.finished()
        except queue.Empty:
            pass
        return True

    def finished(self):
        if self.running:
            self.say(T['engine_done'])
        self.cleanup()

    def cleanup(self):
        for p in self.procs:
            try:
                if p.poll() is None:
                    p.terminate()
            except Exception:
                pass
        for p in self.procs:
            try:
                p.wait(timeout=1)
            except Exception:
                try: p.kill()
                except Exception: pass
        self.procs = []
        self.running = False
        self.start_btn.set_sensitive(True)
        self.stop_btn.set_sensitive(False)
        self.status.set_label(T['stopped'])

    def stop(self):
        self.cleanup()
        self.refresh_sink_label()


def main():
    app = App()
    app.show_all()
    Gtk.main()


if __name__ == '__main__':
    main()
