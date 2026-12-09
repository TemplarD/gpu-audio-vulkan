#!/usr/bin/env python3
"""GPU Reverb — control panel (Tkinter).

Modes:
  * PipeWire: creates a virtual sink "GPU Reverb"; apps output to it, the audio
    is captured from its monitor, processed on the GPU and played to the default
    sink.
  * ALSA: fft_live captures from a device (mic/line) and plays to a device.

Meters show input/output RMS reported by the engine (STATUS lines on stderr).
"""
import os, subprocess, sys, threading, queue, tkinter as tk
from tkinter import ttk, filedialog, messagebox

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE = os.path.join(HERE, 'fft_stream')
LIVE = os.path.join(HERE, 'fft_live')
SINK_SH = os.path.join(HERE, 'scripts', 'gpu-reverb.sh')
RATE = 48000

class App:
    def __init__(self, root):
        self.root = root
        self.procs = []
        self.reader = None
        self.running = False
        self.q = queue.Queue()
        root.title('GPU Reverb')
        root.geometry('720x560')

        frm = ttk.Frame(root, padding=10)
        frm.pack(fill='both', expand=True)

        # mode
        row = ttk.Frame(frm); row.pack(fill='x', pady=4)
        ttk.Label(row, text='Режим:').pack(side='left')
        self.mode = tk.StringVar(value='pipewire')
        ttk.Radiobutton(row, text='PipeWire (виртуальный sink)', variable=self.mode,
                        value='pipewire', command=self.update_mode).pack(side='left', padx=6)
        ttk.Radiobutton(row, text='ALSA (микрофон → колонки)', variable=self.mode,
                        value='alsa', command=self.update_mode).pack(side='left', padx=6)

        # IR file
        row = ttk.Frame(frm); row.pack(fill='x', pady=4)
        ttk.Label(row, text='Импульс (IR):').pack(side='left')
        self.ir = tk.StringVar(value=os.path.join(HERE, 'test_ir.wav'))
        ttk.Entry(row, textvariable=self.ir).pack(side='left', fill='x', expand=True, padx=6)
        ttk.Button(row, text='Выбрать…', command=self.pick_ir).pack(side='left')

        # devices (ALSA mode)
        self.dev_frame = ttk.LabelFrame(frm, text='ALSA-устройства')
        self.dev_frame.pack(fill='x', pady=4)
        r1 = ttk.Frame(self.dev_frame); r1.pack(fill='x', pady=2)
        ttk.Label(r1, text='Захват:').pack(side='left')
        self.cap = tk.StringVar(value='default')
        self.cap_box = ttk.Combobox(r1, textvariable=self.cap, width=30)
        self.cap_box.pack(side='left', padx=6)
        ttk.Button(r1, text='↻', width=3, command=self.refresh_devices).pack(side='left')
        r2 = ttk.Frame(self.dev_frame); r2.pack(fill='x', pady=2)
        ttk.Label(r2, text='Вывод:').pack(side='left')
        self.play = tk.StringVar(value='default')
        self.play_box = ttk.Combobox(r2, textvariable=self.play, width=30)
        self.play_box.pack(side='left', padx=6)
        self.refresh_devices()

        # mix/gain
        r = ttk.Frame(frm); r.pack(fill='x', pady=4)
        ttk.Label(r, text='Сухой/влажный:').pack(side='left')
        self.mix = tk.DoubleVar(value=1.0)
        ttk.Scale(r, from_=0.0, to=1.0, variable=self.mix, length=160).pack(side='left', padx=6)
        ttk.Label(r, text='Усиление:').pack(side='left', padx=(12, 0))
        self.gain = tk.DoubleVar(value=1.0)
        ttk.Scale(r, from_=0.0, to=3.0, variable=self.gain, length=160).pack(side='left', padx=6)

        # buttons
        r = ttk.Frame(frm); r.pack(fill='x', pady=8)
        self.start_btn = ttk.Button(r, text='▶ Старт', command=self.start)
        self.start_btn.pack(side='left')
        self.stop_btn = ttk.Button(r, text='■ Стоп', command=self.stop, state='disabled')
        self.stop_btn.pack(side='left', padx=6)
        self.sink_btn = ttk.Button(r, text='Виртуальный sink: вкл', command=self.toggle_sink)
        self.sink_btn.pack(side='left', padx=6)
        self.status = ttk.Label(r, text='остановлено')
        self.status.pack(side='left', padx=10)

        # meters
        mf = ttk.LabelFrame(frm, text='Уровни')
        mf.pack(fill='x', pady=4)
        self.canvas = tk.Canvas(mf, height=56, bg='#111', highlightthickness=0)
        self.canvas.pack(fill='x', padx=6, pady=6)
        self.bar_in = self.canvas.create_rectangle(4, 8, 4, 22, fill='#3af')
        self.bar_out = self.canvas.create_rectangle(4, 32, 4, 46, fill='#f80')
        self.canvas.create_text(6, 4, text='in', anchor='nw', fill='#9cf')
        self.canvas.create_text(6, 28, text='out', anchor='nw', fill='#fc9')
        self.meter_w = 600

        # log
        self.log = tk.Text(frm, height=8, bg='#111', fg='#ccc', insertbackground='#ccc')
        self.log.pack(fill='both', expand=True, pady=4)

        root.protocol('WM_DELETE_WINDOW', self.on_close)
        self.update_mode()
        self.refresh_sink_label()
        self.root.after(100, self.poll_queue)

    # ---------- helpers ----------
    def say(self, text):
        self.log.insert('end', text.rstrip() + '\n')
        self.log.see('end')

    def pick_ir(self):
        p = filedialog.askopenfilename(title='Импульсный отклик', filetypes=[('WAV', '*.wav'), ('Все', '*')])
        if p:
            self.ir.set(p)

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
        self.cap_box['values'] = names(['arecord', '-L'])
        self.play_box['values'] = names(['aplay', '-L'])

    def update_mode(self):
        # устройства нужны только в ALSA-режиме; в PipeWire они не используются
        state = 'normal' if self.mode.get() == 'alsa' else 'disabled'
        for w in (self.cap_box, self.play_box):
            w.configure(state=state)
        self.sink_btn.configure(state='normal' if self.mode.get() == 'pipewire' else 'disabled')

    def sink_running(self):
        try:
            return subprocess.run(['bash', SINK_SH, 'status'], capture_output=True).returncode == 0
        except Exception:
            return False

    def refresh_sink_label(self):
        self.sink_btn.configure(text='Виртуальный sink: ' + ('вкл' if self.sink_running() else 'выкл'))

    def toggle_sink(self):
        cmd = 'stop' if self.sink_running() else 'start'
        r = subprocess.run(['bash', SINK_SH, cmd], capture_output=True, text=True)
        self.say(r.stdout.strip() or r.stderr.strip())
        self.refresh_sink_label()

    # ---------- run ----------
    def start(self):
        if self.running:
            return
        ir = self.ir.get()
        if not os.path.exists(ir):
            messagebox.showerror('GPU Reverb', 'IR-файл не найден')
            return
        if self.mode.get() == 'pipewire':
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
                [ENGINE, ir, '--channels', '2', '--status', '--mix', f'{self.mix.get():.3f}',
                 '--gain', f'{self.gain.get():.3f}'],
                stdin=rec.stdout, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            rec.stdout.close()
            play = subprocess.Popen(
                ['pw-play', '--rate', str(RATE), '--channels', '2', '--format', 'f32', '-'],
                stdin=eng.stdout, stderr=subprocess.DEVNULL)
            eng.stdout.close()
        except FileNotFoundError as e:
            messagebox.showerror('GPU Reverb', f'не найден: {e.filename}')
            return
        self.procs = [rec, eng, play]
        self.running = True
        self.start_btn.configure(state='disabled')
        self.stop_btn.configure(state='normal')
        self.status.configure(text='работает (PipeWire)')
        self.say('PipeWire: apps → GPU Reverb → fft_stream → default sink')
        self.start_reader(eng)

    def run_alsa(self, ir):
        args = [LIVE, '--ir', ir, '--capture', self.cap.get() or 'default',
                '--playback', self.play.get() or 'default',
                '--mix', f'{self.mix.get():.3f}', '--gain', f'{self.gain.get():.3f}']
        try:
            p = subprocess.Popen(args, stderr=subprocess.PIPE)
        except FileNotFoundError:
            messagebox.showerror('GPU Reverb', 'fft_live не собран (make)')
            return
        self.procs = [p]
        self.running = True
        self.start_btn.configure(state='disabled')
        self.stop_btn.configure(state='normal')
        self.status.configure(text='работает (ALSA)')
        self.say(f'ALSA: {self.cap.get()} → {self.play.get()}')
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
                    self.set_meters(item[1], item[2])
                elif item[0] == 'log':
                    self.say(item[1])
                elif item[0] == 'done':
                    self.finished()
        except queue.Empty:
            pass
        self.root.after(100, self.poll_queue)

    def set_meters(self, a, b):
        for bar, val in ((self.bar_in, a), (self.bar_out, b)):
            w = max(2, min(1.0, val) * self.meter_w)
            x0, y0, x1, y1 = self.canvas.coords(bar)
            self.canvas.coords(bar, x0, y0, x0 + w, y1)

    def finished(self):
        if self.running:
            self.say('движок завершился')
        self.cleanup_procs()

    def cleanup_procs(self):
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
        self.start_btn.configure(state='normal')
        self.stop_btn.configure(state='disabled')
        self.status.configure(text='остановлено')

    def stop(self):
        self.cleanup_procs()
        self.refresh_sink_label()

    def on_close(self):
        self.cleanup_procs()
        self.root.destroy()

def main():
    root = tk.Tk()
    App(root)
    root.mainloop()

if __name__ == '__main__':
    main()
