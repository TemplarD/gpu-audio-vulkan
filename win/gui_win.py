#!/usr/bin/env python3
"""GPU Reverb — Windows control panel (Tkinter).

Starts fft_wasapi.exe (WASAPI loopback/cable -> fft_stream.exe -> render).
"""
import os, queue, subprocess, threading, tkinter as tk
from tkinter import ttk, filedialog, messagebox

HERE = os.path.dirname(os.path.abspath(__file__))
EXE = os.path.join(HERE, 'fft_wasapi.exe')


class App:
    def __init__(self, root):
        self.root = root
        self.proc = None
        self.q = queue.Queue()
        root.title('GPU Reverb (Windows)')
        root.geometry('720x480')

        frm = ttk.Frame(root, padding=10)
        frm.pack(fill='both', expand=True)

        row = ttk.Frame(frm); row.pack(fill='x', pady=4)
        ttk.Label(row, text='Импульс (IR):').pack(side='left')
        self.ir = tk.StringVar(value=os.path.join(HERE, 'default_ir.wav'))
        ttk.Entry(row, textvariable=self.ir).pack(side='left', fill='x', expand=True, padx=6)
        ttk.Button(row, text='Выбрать…', command=self.pick_ir).pack(side='left')

        row = ttk.Frame(frm); row.pack(fill='x', pady=4)
        self.endpoint = tk.BooleanVar(value=False)
        ttk.Checkbutton(row, text='Захват с записывающего устройства (виртуальный кабель)',
                        variable=self.endpoint).pack(side='left')

        row = ttk.Frame(frm); row.pack(fill='x', pady=4)
        ttk.Label(row, text='Захват:').pack(side='left')
        self.cap = tk.StringVar()
        ttk.Entry(row, textvariable=self.cap, width=28).pack(side='left', padx=6)
        ttk.Label(row, text='Вывод:').pack(side='left')
        self.play = tk.StringVar()
        ttk.Entry(row, textvariable=self.play, width=28).pack(side='left', padx=6)

        row = ttk.Frame(frm); row.pack(fill='x', pady=4)
        ttk.Label(row, text='Сухой/влажный:').pack(side='left')
        self.mix = tk.DoubleVar(value=0.8)
        ttk.Scale(row, from_=0.0, to=1.0, variable=self.mix, length=180).pack(side='left', padx=6)
        ttk.Label(row, text='Усиление:').pack(side='left')
        self.gain = tk.DoubleVar(value=1.0)
        ttk.Scale(row, from_=0.0, to=3.0, variable=self.gain, length=180).pack(side='left', padx=6)

        row = ttk.Frame(frm); row.pack(fill='x', pady=8)
        self.start_btn = ttk.Button(row, text='▶ Старт', command=self.start)
        self.start_btn.pack(side='left')
        self.stop_btn = ttk.Button(row, text='■ Стоп', command=self.stop, state='disabled')
        self.stop_btn.pack(side='left', padx=6)
        self.status = ttk.Label(row, text='остановлено')
        self.status.pack(side='left', padx=10)

        self.log = tk.Text(frm, height=12, bg='#111', fg='#ccc')
        self.log.pack(fill='both', expand=True, pady=4)

        root.protocol('WM_DELETE_WINDOW', self.on_close)
        root.after(100, self.poll)

    def say(self, s):
        self.log.insert('end', s.rstrip() + '\n'); self.log.see('end')

    def pick_ir(self):
        p = filedialog.askopenfilename(filetypes=[('WAV', '*.wav'), ('Все', '*')])
        if p:
            self.ir.set(p)

    def start(self):
        if self.proc:
            return
        ir = self.ir.get()
        if not os.path.exists(ir):
            messagebox.showerror('GPU Reverb', 'IR-файл не найден')
            return
        args = [EXE, '--ir', ir, '--mix', f'{self.mix.get():.3f}', '--gain', f'{self.gain.get():.3f}']
        if self.cap.get().strip():
            args += ['--capture-device', self.cap.get().strip()]
        if self.play.get().strip():
            args += ['--render-device', self.play.get().strip()]
        if self.endpoint.get():
            args.append('--capture-endpoint')
        try:
            self.proc = subprocess.Popen(args, stderr=subprocess.PIPE)
        except FileNotFoundError:
            messagebox.showerror('GPU Reverb', 'fft_wasapi.exe не найден')
            return
        self.start_btn.configure(state='disabled')
        self.stop_btn.configure(state='normal')
        self.status.configure(text='работает')
        self.say(' '.join(args))
        p = self.proc
        threading.Thread(target=lambda: self.reader(p), daemon=True).start()

    def reader(self, proc):
        for raw in iter(proc.stderr.readline, b''):
            line = raw.decode('utf-8', 'replace').strip()
            if line:
                self.q.put(line)
        self.q.put(None)

    def poll(self):
        try:
            while True:
                line = self.q.get_nowait()
                if line is None:
                    self.finished()
                else:
                    self.say(line)
        except queue.Empty:
            pass
        self.root.after(100, self.poll)

    def finished(self):
        if self.proc:
            self.say('движок завершился')
        self.cleanup()

    def cleanup(self):
        if self.proc:
            try:
                if self.proc.poll() is None:
                    self.proc.terminate()
            except Exception:
                pass
            self.proc = None
        self.start_btn.configure(state='normal')
        self.stop_btn.configure(state='disabled')
        self.status.configure(text='остановлено')

    def stop(self):
        self.cleanup()

    def on_close(self):
        self.cleanup()
        self.root.destroy()


def main():
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == '__main__':
    main()
