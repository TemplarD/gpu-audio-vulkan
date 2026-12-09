#!/usr/bin/python3
"""GPU Reverb — GTK3 control panel.

Modes:
  * PipeWire: creates a virtual sink "GPU Reverb"; apps output to it, the audio
    is captured from its monitor, processed on the GPU and played to the default
    sink.
  * ALSA: fft_live captures from a device (mic/line) and plays to a device.

Meters show input/output RMS reported by the engine (STATUS lines on stderr).
"""
import os, subprocess, threading, queue
import gi
gi.require_version('Gtk', '3.0')
from gi.repository import Gtk, GLib

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE = os.path.join(HERE, 'fft_stream')
LIVE = os.path.join(HERE, 'fft_live')
SINK_SH = os.path.join(HERE, 'scripts', 'gpu-reverb.sh')
RATE = 48000

HELP_TEXT = """GPU Reverb — краткая справка

ЧТО ТАКОЕ IR (импульсный отклик)
IR — это «отпечаток» помещения или устройства: короткий звук, записанный в комнате
(хлопок, выстрел, свип), либо синтетический сигнал затухания. Свёртка вашего
аудио с IR добавляет те же отражения — так работает convolution reverb.
Длина IR ≈ размер/гулкость помещения: 0.3–0.5 с — маленькая комната,
1–1.5 с — студия/пластина, 2–4 с — зал/собор.

ПРЕСЕТЫ (список «Примеры IR»)
  small_room   0.45 с — маленькая комната, ясный звук
  medium_room  1.0 с  — универсальная студия
  large_hall   2.5 с  — большой зал, гулкость
  cathedral    4.0 с  — собор, очень длинный хвост
  plate        1.2 с  — плотная яркая пластина (вокал)
  slapback     0.35 с — короткое эхо (гитара/вокал)
«Папка IR» открывает каталог с файлами; можно подложить свои WAV.
Подробный гайд — docs/irs.md в репозитории.

РЕЖИМЫ
  PipeWire — системный звук: создаётся виртуальный выход «GPU Reverb».
             Выберите его в GNOME/приложении как устройство вывода — всё, что
             играет, проходит через GPU-реверб и уходит в обычные колонки.
  ALSA     — захват с микрофона/линии и вывод на выбранное устройство.
             Для системного звука используйте PipeWire-режим.

РУЧКИ
  Сухой/влажный — 0 = только исходный звук, 1 = только реверб.
                  Начните с 0.25–0.4, чтобы эффект не «съел» речь.
  Усиление       — общий уровень после смешивания; следите за метром out,
                  чтобы не было клиппинга (полная шкала = 1.0).
  Уровни in/out  — RMS входа и выхода; out не должен постоянно упираться в 1.0.
  LATENCY (в ~/.config/gpu-reverb/config) — буферизация pw-record/pw-play,
                  по умолчанию 20 мс; меньше = отзывчивее, но риск щелчков.

КАК СДЕЛАТЬ СВОЙ IR
  1) Запись в комнате: сыграйте короткий свип (или хлопок), запишите его,
     затем деконволюцией получите IR. Инструменты: Reaper/Ardour + плагин
     деконволюции, sox, python (scipy.signal).
  2) Синтетика: python3 gen_irs.py my_irs — сгенерирует набор примеров;
     меняйте длину/затухание/фильтр в PRESETS.
  3) Библиотеки: OpenAIR, EchoThief, IRCAM, Voxengo — готовые IR комнат и залов.
  4) HRTF для наушников: CIPIC / MIT KEMAR (пара ir_l/ir_r) — используйте в
     scene3d.py для позиционного звука.
Файлы — WAV, лучше 48 кГц, моно или стерео; громкость IR не должна клиппировать.

НАСТРОЙКИ ПОД ЗАДАЧИ
  Речь/подкаст: medium_room или plate, mix 0.2–0.3, gain 1.0.
  Музыка/вокал: plate 1.2 с, mix 0.3–0.4.
  Атмосфера/зал: large_hall или cathedral, mix 0.4–0.6.
  Гитара: slapback или small_room, mix 0.25–0.35.
  Кино/игра: medium_room + позиционная сцена (scene3d.py) для источников.

ОГРАНИЧЕНИЯ
  Сейчас нет эквалайзера, пред-задержки и модуляции; регуляторы — IR, mix, gain.
  ALSA-режим моно; PipeWire-тракт стерео. Позиционный звук — офлайн-сцена.
"""


class App(Gtk.Window):
    def __init__(self):
        super().__init__(title='GPU Reverb')
        self.set_default_size(760, 620)
        self.set_border_width(10)
        self.procs = []
        self.running = False
        self.q = queue.Queue()

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.add(outer)

        # mode
        row = Gtk.Box(spacing=8)
        outer.pack_start(row, False, False, 0)
        row.pack_start(Gtk.Label(label='Режим:'), False, False, 0)
        self.mode = Gtk.ComboBoxText()
        self.mode.append('pipewire', 'PipeWire (виртуальный sink)')
        self.mode.append('alsa', 'ALSA (микрофон → колонки)')
        self.mode.set_active_id('pipewire')
        self.mode.connect('changed', self.on_mode_changed)
        row.pack_start(self.mode, False, False, 0)

        # IR
        row = Gtk.Box(spacing=8)
        outer.pack_start(row, False, False, 0)
        row.pack_start(Gtk.Label(label='Импульс (IR):'), False, False, 0)
        self.ir = Gtk.FileChooserButton(title='Импульсный отклик',
                                        action=Gtk.FileChooserAction.OPEN)
        f = Gtk.FileFilter(); f.set_name('WAV'); f.add_pattern('*.wav')
        self.ir.add_filter(f)
        default_ir = os.path.join(HERE, 'test_ir.wav')
        if os.path.exists(default_ir):
            self.ir.set_filename(default_ir)
        row.pack_start(self.ir, True, True, 0)

        # IR presets
        row = Gtk.Box(spacing=8)
        outer.pack_start(row, False, False, 0)
        row.pack_start(Gtk.Label(label='Примеры IR:'), False, False, 0)
        self.presets = Gtk.ComboBoxText()
        self.presets.connect('changed', self.on_preset_changed)
        row.pack_start(self.presets, True, True, 0)
        b = Gtk.Button(label='Папка IR')
        b.connect('clicked', lambda *_: self.open_ir_folder())
        row.pack_start(b, False, False, 0)

        # devices
        self.dev_box = Gtk.Frame(label='ALSA-устройства')
        outer.pack_start(self.dev_box, False, False, 0)
        grid = Gtk.Grid(column_spacing=8, row_spacing=4, margin=6)
        self.dev_box.add(grid)
        grid.attach(Gtk.Label(label='Захват:'), 0, 0, 1, 1)
        self.cap = Gtk.ComboBoxText()
        grid.attach(self.cap, 1, 0, 1, 1)
        grid.attach(Gtk.Label(label='Вывод:'), 0, 1, 1, 1)
        self.play = Gtk.ComboBoxText()
        grid.attach(self.play, 1, 1, 1, 1)
        btn = Gtk.Button(label='↻')
        btn.connect('clicked', lambda *_: self.refresh_devices())
        grid.attach(btn, 2, 0, 1, 2)

        # mix/gain
        grid = Gtk.Grid(column_spacing=8, row_spacing=4)
        outer.pack_start(grid, False, False, 0)
        grid.attach(Gtk.Label(label='Сухой/влажный:'), 0, 0, 1, 1)
        self.mix = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0.0, 1.0, 0.01)
        self.mix.set_value(0.8); self.mix.set_size_request(200, -1)
        self.mix.set_draw_value(True)
        grid.attach(self.mix, 1, 0, 1, 1)
        grid.attach(Gtk.Label(label='Усиление:'), 0, 1, 1, 1)
        self.gain = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0.0, 3.0, 0.01)
        self.gain.set_value(1.0); self.gain.set_size_request(200, -1)
        self.gain.set_draw_value(True)
        grid.attach(self.gain, 1, 1, 1, 1)

        # buttons
        row = Gtk.Box(spacing=6)
        outer.pack_start(row, False, False, 0)
        self.start_btn = Gtk.Button(label='▶ Старт')
        self.start_btn.connect('clicked', lambda *_: self.start())
        row.pack_start(self.start_btn, False, False, 0)
        self.stop_btn = Gtk.Button(label='■ Стоп')
        self.stop_btn.connect('clicked', lambda *_: self.stop())
        self.stop_btn.set_sensitive(False)
        row.pack_start(self.stop_btn, False, False, 0)
        self.sink_btn = Gtk.Button(label='Виртуальный sink: выкл')
        self.sink_btn.connect('clicked', lambda *_: self.toggle_sink())
        row.pack_start(self.sink_btn, False, False, 0)
        self.status = Gtk.Label(label='остановлено')
        row.pack_start(self.status, False, False, 10)
        help_btn = Gtk.Button(label='? Справка')
        help_btn.connect('clicked', lambda *_: self.show_help())
        row.pack_start(help_btn, False, False, 6)

        # meters
        frame = Gtk.Frame(label='Уровни')
        outer.pack_start(frame, False, False, 0)
        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, margin=6)
        frame.add(vbox)
        self.meter_in = Gtk.LevelBar.new_for_interval(0.0, 1.0)
        self.meter_out = Gtk.LevelBar.new_for_interval(0.0, 1.0)
        for m in (self.meter_in, self.meter_out):
            m.set_size_request(-1, 18)
        r = Gtk.Box(spacing=8); vbox.pack_start(r, False, False, 0)
        r.pack_start(Gtk.Label(label='in'), False, False, 0); r.pack_start(self.meter_in, True, True, 0)
        r = Gtk.Box(spacing=8); vbox.pack_start(r, False, False, 0)
        r.pack_start(Gtk.Label(label='out'), False, False, 0); r.pack_start(self.meter_out, True, True, 0)

        # log
        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        sw.set_size_request(-1, 140)
        outer.pack_start(sw, True, True, 0)
        self.logbuf = Gtk.TextBuffer()
        tv = Gtk.TextView(buffer=self.logbuf)
        tv.set_editable(False)
        tv.set_monospace(True)
        sw.add(tv)

        self.refresh_devices()
        self.populate_presets()
        self.on_mode_changed(self.mode)
        self.refresh_sink_label()
        self.connect('destroy', lambda *_: self.cleanup())
        GLib.timeout_add(100, self.poll_queue)

    # ---------- helpers ----------
    def say(self, text):
        end = self.logbuf.get_end_iter()
        self.logbuf.insert(end, text.rstrip() + '\n')

    def on_mode_changed(self, combo):
        alsa = combo.get_active_id() == 'alsa'
        self.dev_box.set_sensitive(alsa)
        self.sink_btn.set_sensitive(not alsa)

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
        self.presets.append_text('— свой файл —')
        for name, _ in found:
            self.presets.append_text(name)
        cur = self.ir.get_filename()
        idx = 0
        if cur:
            for i, (name, path) in enumerate(found, start=1):
                if os.path.abspath(path) == os.path.abspath(cur):
                    idx = i
                    break
        elif found:
            self.ir.set_filename(self.preset_paths.get('medium_room', found[0][1]))
            idx = 1 + [n for n, _ in found].index('medium_room') if 'medium_room' in self.preset_paths else 1
        self.presets.set_active(idx)

    def on_preset_changed(self, combo):
        name = combo.get_active_text()
        if name and name != '— свой файл —' and name in getattr(self, 'preset_paths', {}):
            self.ir.set_filename(self.preset_paths[name])

    def open_ir_folder(self):
        dirs = self.ir_dirs()
        if dirs:
            subprocess.Popen(['xdg-open', dirs[0]])

    def show_help(self):
        dlg = Gtk.Dialog(title='Справка — GPU Reverb', transient_for=self)
        dlg.add_button('Закрыть', Gtk.ResponseType.CLOSE)
        dlg.set_default_size(760, 640)
        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        tv = Gtk.TextView()
        tv.set_editable(False)
        tv.set_wrap_mode(Gtk.WrapMode.WORD)
        tv.set_left_margin(12); tv.set_right_margin(12)
        tv.set_top_margin(12); tv.set_bottom_margin(12)
        tv.get_buffer().set_text(HELP_TEXT)
        sw.add(tv)
        dlg.get_content_area().add(sw)
        dlg.show_all()
        dlg.run()
        dlg.destroy()

    def sink_running(self):
        try:
            return subprocess.run(['bash', SINK_SH, 'status'], capture_output=True).returncode == 0
        except Exception:
            return False

    def refresh_sink_label(self):
        self.sink_btn.set_label('Виртуальный sink: ' + ('вкл' if self.sink_running() else 'выкл'))

    def toggle_sink(self):
        cmd = 'stop' if self.sink_running() else 'start'
        r = subprocess.run(['bash', SINK_SH, cmd], capture_output=True, text=True)
        self.say(r.stdout.strip() or r.stderr.strip())
        self.refresh_sink_label()

    def ir_path(self):
        return self.ir.get_filename()

    # ---------- run ----------
    def start(self):
        if self.running:
            return
        ir = self.ir_path()
        if not ir or not os.path.exists(ir):
            self.say('IR-файл не найден')
            return
        if self.mode.get_active_id() == 'pipewire':
            if not self.sink_running():
                self.toggle_sink()
            self.run_pipewire(ir)
        else:
            self.run_alsa(ir)

    def run_pipewire(self, ir):
        try:
            rec = subprocess.Popen(
                ['pw-record', '--target', 'gpu_reverb',
                 '--properties', 'stream.capture.sink=true',
                 '--rate', str(RATE), '--channels', '2', '--format', 'f32', '-'],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            eng = subprocess.Popen(
                [ENGINE, ir, '--channels', '2', '--status',
                 '--mix', f'{self.mix.get_value():.3f}', '--gain', f'{self.gain.get_value():.3f}'],
                stdin=rec.stdout, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            rec.stdout.close()
            play = subprocess.Popen(
                ['pw-play', '--rate', str(RATE), '--channels', '2', '--format', 'f32', '-'],
                stdin=eng.stdout, stderr=subprocess.DEVNULL)
            eng.stdout.close()
        except FileNotFoundError as e:
            self.say(f'не найден: {e.filename}')
            return
        self.procs = [rec, eng, play]
        self.running = True
        self.start_btn.set_sensitive(False)
        self.stop_btn.set_sensitive(True)
        self.status.set_label('работает (PipeWire)')
        self.say('PipeWire: apps → GPU Reverb → fft_stream → default sink')
        self.start_reader(eng)

    def run_alsa(self, ir):
        args = [LIVE, '--ir', ir,
                '--capture', self.cap.get_active_text() or 'default',
                '--playback', self.play.get_active_text() or 'default',
                '--mix', f'{self.mix.get_value():.3f}', '--gain', f'{self.gain.get_value():.3f}']
        try:
            p = subprocess.Popen(args, stderr=subprocess.PIPE)
        except FileNotFoundError:
            self.say('fft_live не собран (make)')
            return
        self.procs = [p]
        self.running = True
        self.start_btn.set_sensitive(False)
        self.stop_btn.set_sensitive(True)
        self.status.set_label('работает (ALSA)')
        self.say(f'ALSA: {self.cap.get_active_text()} → {self.play.get_active_text()}')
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
            self.say('движок завершился')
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
        self.status.set_label('остановлено')

    def stop(self):
        self.cleanup()
        self.refresh_sink_label()


def main():
    app = App()
    app.show_all()
    Gtk.main()


if __name__ == '__main__':
    main()
