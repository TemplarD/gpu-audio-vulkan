#!/usr/bin/python3
"""room_editor.py — GTK3 3D room editor / visualizer for GPU Reverb.

Run: gpu-reverb-room [room.json]
Controls: LMB select/drag, RMB/Shift+LMB orbit, wheel zoom.
Unavailable controls are disabled and dimmed.
"""
import glob
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import threading
import time

import gi
gi.require_version('Gtk', '3.0')
from gi.repository import Gtk, Gdk, GLib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import room3d as R

ROOMS_DIR = os.path.join(HERE, 'rooms')
ROOM3D = os.path.join(HERE, 'room3d.py')
RENDER_DIR = os.path.expanduser('~/.cache/gpu-reverb/renders')
PALETTE = ['#ffb347', '#6ee7b7', '#f472b6', '#93c5fd', '#fde68a', '#c4b5fd', '#fb7185']
DEFAULT_ROOM = {
    'version': 1, 'name': 'New Room',
    'room': {'size': [8.0, 6.0, 3.0], 'ir': '', 'walls': []},
    'medium': {'preset': 'air'},
    'listeners': [{'id': 'L1', 'name': 'Main', 'pos': [4.0, 2.0, 1.6], 'yaw': 0, 'gain': 1.0, 'output': ''}],
    'profiles': {'dry': {'mix': 0.25, 'lowcut': 80, 'highcut': 18000, 'width': 1.0,
                         'delay': 0, 'feedback': 0, 'drive': 0, 'ring': 0, 'tremolo': 0,
                         'gain': 1.0, 'limiter': 1}},
    'sources': [], 'duration': 4.0,
}


def _hex(c):
    c = (c or '#6ea8ff').lstrip('#')
    if len(c) != 6:
        return (0.4, 0.6, 1.0)
    return tuple(int(c[i:i + 2], 16) / 255.0 for i in (0, 2, 4))


def _norm(v):
    l = math.sqrt(sum(x * x for x in v)) or 1.0
    return tuple(x / l for x in v)


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


class RoomEditor(Gtk.Window):
    def __init__(self, room_path=None):
        super().__init__(title='GPU Reverb — 3D комната')
        self.set_default_size(1280, 820)
        self.set_size_request(980, 620)
        self.room_path = room_path or os.path.join(ROOMS_DIR, 'studio.json')
        self.base_dir = os.path.dirname(os.path.abspath(self.room_path))
        self.room = None
        self.sel = {'type': None, 'idx': -1}
        self.updating = True
        self.cam_yaw = -35.0
        self.cam_pitch = 28.0
        self.cam_zoom = 1.0
        self.preview_t = 0.0
        self.playing = False
        self._cam = None
        self._hits = []
        self._drag = None
        self._orbit = None
        self._render_busy = False
        self._build_ui()
        self.load_path(self.room_path)
        GLib.timeout_add(90, self._tick)

    # ------------------------------------------------------------ utils
    def spin(self, lo, hi, step=1.0, digits=2, val=0.0):
        s = Gtk.SpinButton.new_with_range(lo, hi, step)
        s.set_digits(digits)
        s.set_value(val)
        s.set_width_chars(7)
        return s

    def entry(self, text=''):
        e = Gtk.Entry()
        e.set_text(str(text or ''))
        return e

    def avail(self, w, on):
        w.set_sensitive(bool(on))
        w.set_opacity(1.0 if on else 0.42)

    def label(self, text):
        l = Gtk.Label(label=text, xalign=0)
        return l

    def mark(self, *args):
        self.dirty = True
        self.canvas.queue_draw()

    def status(self, text):
        self.status_label.set_text(text)

    # ------------------------------------------------------------ UI
    def _build_ui(self):
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.add(outer)
        bar = Gtk.Box(spacing=5, margin=5)
        outer.pack_start(bar, False, False, 0)

        def btn(text, cb, tip=None):
            b = Gtk.Button(label=text)
            b.connect('clicked', lambda *_: cb())
            if tip: b.set_tooltip_text(tip)
            bar.pack_start(b, False, False, 0)
            return b

        btn('Открыть', self.open_room, 'Открыть JSON комнаты')
        btn('Сохранить', self.save_room, 'Сохранить комнату')
        btn('Сохранить как', self.save_room_as, 'Сохранить в новый JSON')
        self.render_btn = btn('▶ Рендер WAV', self.render_async, 'Отрендерить сцену в WAV')
        bar.pack_start(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL), False, False, 4)
        bar.pack_start(self.label('Сценарий:'), False, False, 0)
        self.scenario_combo = Gtk.ComboBoxText()
        self.scenario_combo.connect('changed', self.on_scenario)
        bar.pack_start(self.scenario_combo, False, False, 0)
        bar.pack_start(self.label('  t:'), False, False, 0)
        self.preview_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 1, 0.01)
        self.preview_scale.set_size_request(150, -1)
        self.preview_scale.set_draw_value(False)
        self.preview_scale.connect('value-changed', self.on_preview_scale)
        bar.pack_start(self.preview_scale, False, False, 0)
        self.play_btn = btn('▶', self.toggle_play, 'Проиграть траектории')
        self.time_label = self.label('0.00s')
        bar.pack_start(self.time_label, False, False, 0)
        btn('?', self.show_help, 'Подсказки')

        self.canvas = Gtk.DrawingArea()
        self.canvas.set_size_request(560, 520)
        self.canvas.set_can_focus(True)
        self.canvas.add_events(Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.BUTTON_RELEASE_MASK |
                               Gdk.EventMask.POINTER_MOTION_MASK | Gdk.EventMask.SCROLL_MASK |
                               Gdk.EventMask.KEY_PRESS_MASK)
        self.canvas.connect('draw', self.on_draw)
        self.canvas.connect('button-press-event', self.on_press)
        self.canvas.connect('button-release-event', self.on_release)
        self.canvas.connect('motion-notify-event', self.on_motion)
        self.canvas.connect('scroll-event', self.on_scroll)

        body = Gtk.Box(spacing=6, margin=5)
        outer.pack_start(body, True, True, 0)
        left = Gtk.Frame(label='3D комната — ЛКМ тащить · ПКМ/Shift вращать · колесо масштаб')
        left.set_shadow_type(Gtk.ShadowType.IN)
        sc = Gtk.ScrolledWindow()
        sc.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        sc.add(self.canvas)
        left.add(sc)
        body.pack_start(left, True, True, 0)

        self.nb = Gtk.Notebook()
        self.nb.set_size_request(390, -1)
        body.pack_end(self.nb, False, False, 0)
        self._build_room_tab()
        self._build_listener_tab()
        self._build_source_tab()
        self._build_profile_tab()
        self._build_scenario_tab()

        self.status_label = Gtk.Label(label='', xalign=0)
        outer.pack_start(self.status_label, False, False, 2)
        self.log_exp = Gtk.Expander(label='Лог')
        self.log_view = Gtk.TextView()
        self.log_view.set_editable(False)
        self.log_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.log_view.set_size_request(-1, 110)
        sw = Gtk.ScrolledWindow(); sw.add(self.log_view)
        self.log_exp.add(sw)
        outer.pack_start(self.log_exp, False, False, 2)

    # ------------------------------------------------------------ canvas
    def _camera(self, w, h):
        room = self.room or DEFAULT_ROOM
        size = room.get('room', {}).get('size', [8, 6, 3])
        W, D, H = float(size[0]), float(size[1]), float(size[2])
        target = (W / 2, D / 2, H / 2)
        dist = max(W, D, H) * 1.55 / max(0.25, self.cam_zoom)
        yaw = math.radians(self.cam_yaw)
        pitch = math.radians(max(-10, min(85, self.cam_pitch)))
        cam = (W / 2 + dist * math.cos(yaw) * math.cos(pitch),
               D / 2 + dist * math.sin(yaw) * math.cos(pitch),
               H / 2 + dist * math.sin(pitch) + 0.2)
        fwd = _norm(_sub(target, cam))
        right = _norm(_cross(fwd, (0, 0, 1)))
        up = _norm(_cross(right, fwd))
        f = min(w, h) * 1.05
        self._cam = (cam, right, up, fwd, f, w, h)
        return self._cam

    def project(self, p):
        if not self._cam:
            return None
        cam, right, up, fwd, f, w, h = self._cam
        v = _sub(p, cam)
        z = _dot(v, fwd)
        if z <= 0.05:
            return None
        return (w / 2 + f * _dot(v, right) / z, h / 2 - f * _dot(v, up) / z)

    def screen_to_world(self, sx, sy, zplane):
        if not self._cam:
            return None
        cam, right, up, fwd, f, w, h = self._cam
        nx, ny = (sx - w / 2) / f, -(sy - h / 2) / f
        d = _norm((fwd[0] + right[0] * nx + up[0] * ny,
                   fwd[1] + right[1] * nx + up[1] * ny,
                   fwd[2] + right[2] * nx + up[2] * ny))
        if abs(d[2]) < 1e-6:
            return None
        t = (zplane - cam[2]) / d[2]
        if t <= 0.05:
            return None
        return (cam[0] + d[0] * t, cam[1] + d[1] * t, zplane)

    def _set_col(self, cr, c, a=1.0):
        r, g, b = _hex(c)
        cr.set_source_rgba(r, g, b, a)

    def _line3(self, cr, a, b, color='#7aa2c8', width=1.0, alpha=0.7):
        pa, pb = self.project(a), self.project(b)
        if not pa or not pb:
            return
        self._set_col(cr, color, alpha)
        cr.set_line_width(width)
        cr.move_to(*pa); cr.line_to(*pb); cr.stroke()

    def _text(self, cr, txt, x, y, color='#e6edf7', size=11, alpha=1.0):
        self._set_col(cr, color, alpha)
        cr.select_font_face('Sans', 0, 0)
        cr.set_font_size(size)
        cr.move_to(x, y)
        cr.show_text(txt)

    def _source_pos(self, src, t):
        if src.get('trajectory'):
            p, g = R.sample_trajectory(src, t)
            return p, g
        return list(src.get('pos', [0, 0, 0])), float(src.get('gain', 1.0))

    def on_draw(self, widget, cr):
        w, h = widget.get_allocated_width(), widget.get_allocated_height()
        self._camera(w, h)
        cr.set_source_rgb(0.055, 0.072, 0.10)
        cr.paint()
        self._hits = []
        room = self.room or DEFAULT_ROOM
        Rm = room.get('room', {})
        size = Rm.get('size', [8, 6, 3])
        W, D, H = float(size[0]), float(size[1]), float(size[2])
        med = R.normalize_medium(room.get('medium', {}))
        color = med.get('color', '#6ea8ff')
        # subtle medium tint
        r, g, b = _hex(color)
        cr.set_source_rgba(r, g, b, 0.06)
        cr.paint()
        # floor grid
        for x in range(0, int(W) + 1):
            self._line3(cr, (x, 0, 0), (x, D, 0), '#4b6b8a', 0.8, 0.25)
        for y in range(0, int(D) + 1):
            self._line3(cr, (0, y, 0), (W, y, 0), '#4b6b8a', 0.8, 0.25)
        # room box
        corners = [(0, 0, 0), (W, 0, 0), (W, D, 0), (0, D, 0),
                   (0, 0, H), (W, 0, H), (W, D, H), (0, D, H)]
        for a, b in ((0, 1), (1, 2), (2, 3), (3, 0), (4, 5), (5, 6), (6, 7), (7, 4),
                     (0, 4), (1, 5), (2, 6), (3, 7)):
            self._line3(cr, corners[a], corners[b], '#7396bd', 1.3, 0.65)
        # walls
        for i, wl in enumerate(Rm.get('walls', [])):
            x1, y1, x2, y2 = [float(v) for v in wl[:4]]
            z0, z1 = (float(wl[4]), float(wl[5])) if len(wl) >= 6 else (0.0, H)
            poly = [self.project(p) for p in ((x1, y1, z0), (x2, y2, z0), (x2, y2, z1), (x1, y1, z1))]
            if all(poly):
                cr.move_to(*poly[0])
                for p in poly[1:]: cr.line_to(*p)
                cr.close_path()
                self._set_col(cr, '#c9a36a', 0.22 if i != (self.sel['idx'] if self.sel['type'] == 'wall' else -1) else 0.42)
                cr.fill_preserve()
                self._set_col(cr, '#e0b36a', 0.7)
                cr.set_line_width(1.0); cr.stroke()
        # trajectories
        for si, src in enumerate(room.get('sources', [])):
            traj = src.get('trajectory') or []
            if traj:
                self._set_col(cr, PALETTE[si % len(PALETTE)], 0.55)
                cr.set_line_width(1.4)
                pts = []
                dur = max(0.1, float(room.get('duration', 4)))
                for k in range(81):
                    p, _ = self._source_pos(src, dur * k / 80)
                    pr = self.project(p)
                    if pr: pts.append(pr)
                if len(pts) > 1:
                    cr.move_to(*pts[0])
                    for p in pts[1:]: cr.line_to(*p)
                    cr.stroke()
                for kf in traj:
                    p = kf.get('pos', [0, 0, 0])
                    pr = self.project(p)
                    if pr:
                        cr.arc(pr[0], pr[1], 2.5, 0, 2 * math.pi)
                        self._set_col(cr, PALETTE[si % len(PALETTE)], 0.8); cr.fill()
        # listeners
        for li, lis in enumerate(room.get('listeners', [])):
            p = tuple(lis.get('pos', [0, 0, 1.6]))
            pr = self.project(p)
            if not pr: continue
            sel = self.sel['type'] == 'listener' and self.sel['idx'] == li
            self._set_col(cr, '#e6edf7' if not sel else '#ffe066')
            cr.set_line_width(2.5 if sel else 1.5)
            yaw = math.radians(float(lis.get('yaw', 0)))
            fwd = (math.sin(yaw), math.cos(yaw), 0)
            tip = self.project((p[0] + fwd[0] * 0.8, p[1] + fwd[1] * 0.8, p[2]))
            if tip:
                cr.move_to(*pr); cr.line_to(*tip); cr.stroke()
            cr.arc(pr[0], pr[1], 7 if sel else 5.5, 0, 2 * math.pi)
            cr.stroke()
            cr.arc(pr[0], pr[1], 2.2, 0, 2 * math.pi); cr.fill()
            self._text(cr, str(lis.get('id', f'L{li+1}')), pr[0] + 8, pr[1] - 6,
                       '#ffe066' if sel else '#dbe7f5', 11)
            self._hits.append(('listener', li, pr[0], pr[1]))
        # sources
        for si, src in enumerate(room.get('sources', [])):
            p, sg = self._source_pos(src, self.preview_t)
            p = tuple(p)
            pr = self.project(p)
            if not pr: continue
            sel = self.sel['type'] == 'source' and self.sel['idx'] == si
            col = PALETTE[si % len(PALETTE)]
            self._set_col(cr, col, 0.95)
            cr.arc(pr[0], pr[1], 7.5 if sel else 5.5, 0, 2 * math.pi)
            cr.fill_preserve()
            cr.set_line_width(2.0); cr.stroke()
            self._text(cr, str(src.get('id', f'S{si+1}')), pr[0] + 9, pr[1] - 6,
                       '#ffe066' if sel else '#e6edf7', 11)
            self._hits.append(('source', si, pr[0], pr[1]))
            # ray to selected listener
            if self.sel['type'] == 'listener' and self.sel['idx'] < len(room.get('listeners', [])):
                lp = tuple(room['listeners'][self.sel['idx']].get('pos', [0, 0, 1.6]))
                occl = R.blocked_3d(lp, p, Rm.get('walls', []), H)
                pl = self.project(lp)
                if pl:
                    self._set_col(cr, '#ff6b6b' if occl else '#6ee7b7', 0.55)
                    cr.set_line_width(1.1); cr.set_dash([5, 4])
                    cr.move_to(*pl); cr.line_to(*pr); cr.stroke()
                    cr.set_dash([])
        # HUD
        self._text(cr, f"{room.get('name', 'room')} · {med['preset']} · c={med['speed']:.0f} m/s · "
                       f"L={len(room.get('listeners', []))} S={len(room.get('sources', []))} · t={self.preview_t:.2f}s",
                   14, 22, '#e6edf7', 12)
        self._text(cr, 'x →  y ↑  z ↥', 14, h - 14, '#8ba3bd', 10)
        # status hint
        if not room.get('sources'):
            self._text(cr, 'Добавь источник во вкладке «Источники»', 14, 44, '#ffb347', 11)

    # ------------------------------------------------------------ mouse
    def on_press(self, widget, ev):
        if ev.button in (2, 3) or (ev.button == 1 and (ev.state & Gdk.ModifierType.SHIFT_MASK)):
            self._orbit = (ev.x, ev.y)
            return True
        if ev.button == 1:
            best = None
            for kind, idx, x, y in self._hits:
                d = (x - ev.x) ** 2 + (y - ev.y) ** 2
                if d < 18 ** 2 and (best is None or d < best[0]):
                    best = (d, kind, idx)
            if best:
                self.sel = {'type': best[1], 'idx': best[2]}
                self._sync_selection()
                self.canvas.queue_draw()
                p = self._selected_pos()
                if p:
                    z = float(p[2])
                    self._drag = {'z': z}
            else:
                self.sel = {'type': None, 'idx': -1}
                self._sync_selection(); self.canvas.queue_draw()
        return True

    def on_release(self, widget, ev):
        self._drag = None
        self._orbit = None
        return True

    def on_motion(self, widget, ev):
        if self._orbit:
            dx = ev.x - self._orbit[0]; dy = ev.y - self._orbit[1]
            self.cam_yaw -= dx * 0.4
            self.cam_pitch = max(-5, min(85, self.cam_pitch + dy * 0.35))
            self._orbit = (ev.x, ev.y)
            self.canvas.queue_draw()
            return True
        if not self._drag:
            return False
        wp = self.screen_to_world(ev.x, ev.y, self._drag['z'])
        if not wp:
            return False
        room = self.room
        size = room.get('room', {}).get('size', [8, 6, 3])
        x = max(0.0, min(float(size[0]), wp[0]))
        y = max(0.0, min(float(size[1]), wp[1]))
        if self.sel['type'] == 'listener' and 0 <= self.sel['idx'] < len(room.get('listeners', [])):
            lis = room['listeners'][self.sel['idx']]
            lis['pos'] = [round(x, 2), round(y, 2), float(lis.get('pos', [0, 0, 1.6])[2])]
            self._load_listener_fields()
        elif self.sel['type'] == 'source' and 0 <= self.sel['idx'] < len(room.get('sources', [])):
            src = room['sources'][self.sel['idx']]
            src['pos'] = [round(x, 2), round(y, 2), float(src.get('pos', [0, 0, 1.4])[2])]
            if src.get('trajectory_type') == 'orbit' or src.get('orbit'):
                orb = src.setdefault('orbit', {'radius': 2.0, 'period': 4.0, 'phase': 0.0})
                orb['center'] = list(src['pos'])
            if src.get('trajectory'):
                self._set_key_at(self.preview_t, src['pos'], quiet=True)
            self._load_source_fields()
        self.canvas.queue_draw()
        return True

    def on_scroll(self, widget, ev):
        if ev.direction == Gdk.ScrollDirection.UP:
            self.cam_zoom = min(4.0, self.cam_zoom * 1.1)
        elif ev.direction == Gdk.ScrollDirection.DOWN:
            self.cam_zoom = max(0.25, self.cam_zoom / 1.1)
        elif ev.direction == Gdk.ScrollDirection.SMOOTH:
            self.cam_zoom = max(0.25, min(4.0, self.cam_zoom * (1.0 - ev.delta_y * 0.1)))
        self.canvas.queue_draw()
        return True

    def _selected_pos(self):
        if self.sel['type'] == 'listener' and 0 <= self.sel['idx'] < len(self.room.get('listeners', [])):
            return self.room['listeners'][self.sel['idx']].get('pos')
        if self.sel['type'] == 'source' and 0 <= self.sel['idx'] < len(self.room.get('sources', [])):
            src = self.room['sources'][self.sel['idx']]
            return self._source_pos(src, self.preview_t)[0]
        return None

    def on_preview_scale(self, scale):
        if self.updating: return
        self.preview_t = float(scale.get_value())
        self.time_label.set_text(f'{self.preview_t:.2f}s')
        self.canvas.queue_draw()
        self._load_traj_key_fields()

    def toggle_play(self):
        self.playing = not self.playing
        self.play_btn.set_label('■' if self.playing else '▶')

    def _tick(self):
        if self.playing and self.room:
            dur = max(0.1, float(self.room.get('duration', 4)))
            self.preview_t = (self.preview_t + 0.09) % dur
            self.updating = True
            self.preview_scale.set_value(self.preview_t)
            self.updating = False
            self.time_label.set_text(f'{self.preview_t:.2f}s')
            self.canvas.queue_draw()
        return True

    def show_help(self):
        d = Gtk.MessageDialog(transient_for=self, modal=True, message_type=Gtk.MessageType.INFO,
                              buttons=Gtk.ButtonsType.CLOSE, text='3D комната')
        d.format_secondary_text(
            '• ЛКМ — выбрать/тащить слушателя или источник в плоскости X/Y\n'
            '• ПКМ или Shift+ЛКМ — вращать камеру, колесо — масштаб\n'
            '• Источники: file / tone / noise / pipewire / player\n'
            '• Несколько слушателей складываются в общий WAV\n'
            '• Траектория: ключи t,x,y,z; при перетаскивании источника обновляется ключ в текущем t\n'
            '• Профили задают эффекты и громкость; среда — газ/жидкость/поглощение\n'
            '• Серые элементы недоступны для текущего выбора')
        d.run(); d.destroy()

    # ------------------------------------------------------------ tabs
    def _add_tab(self, page, label):
        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sw.add(page)
        self.nb.append_page(sw, Gtk.Label(label=label))

    def _build_room_tab(self):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5, margin=6)
        self._add_tab(page, 'Комната')
        self.name_entry = self.entry(); page.pack_start(self._row('Имя', self.name_entry), False, False, 0)
        size = self.room.get('room', {}).get('size', [8, 6, 3]) if self.room else [8, 6, 3]
        self.size_spins = []
        row = Gtk.Box(spacing=4)
        for i, nm in enumerate(('W', 'D', 'H')):
            s = self.spin(1, 100, 0.5, 1, size[i]); self.size_spins.append(s)
            row.pack_start(Gtk.Label(label=nm), False, False, 0); row.pack_start(s, False, False, 0)
        page.pack_start(self._row('Размер', row), False, False, 0)
        self.duration_spin = self.spin(0.2, 120, 0.5, 1, 4.0)
        page.pack_start(self._row('Длительность, с', self.duration_spin), False, False, 0)
        self.ir_entry = self.entry(); page.pack_start(self._row('IR (опц.)', self.ir_entry), False, False, 0)

        self.med_preset = Gtk.ComboBoxText()
        for k, nm in (('air', 'Воздух'), ('helium', 'Гелий'), ('co2', 'CO₂'), ('methane', 'Метан'),
                      ('water', 'Вода'), ('custom', 'Свой газ')):
            self.med_preset.append(k, nm)
        self.med_preset.connect('changed', self.on_medium_preset)
        page.pack_start(self._row('Среда', self.med_preset), False, False, 0)
        self.med_custom_box = Gtk.Box(spacing=4)
        self.molar_spin = self.spin(1, 300, 0.5, 2, 29.0)
        self.gamma_spin = self.spin(1.0, 2.0, 0.01, 2, 1.4)
        self.temp_spin = self.spin(-50, 150, 1, 1, 20.0)
        for nm, sp in (('M', self.molar_spin), ('γ', self.gamma_spin), ('T°C', self.temp_spin)):
            self.med_custom_box.pack_start(Gtk.Label(label=nm), False, False, 0)
            self.med_custom_box.pack_start(sp, False, False, 0)
        page.pack_start(self.med_custom_box, False, False, 0)
        self.speed_spin = self.spin(10, 3000, 1, 1, 343)
        self.density_spin = self.spin(0.01, 2000, 0.01, 2, 1.2)
        self.abs_spin = self.spin(0, 5, 0.005, 3, 0.02)
        self.lp_spin = self.spin(100, 24000, 100, 0, 18000)
        self.scatter_spin = self.spin(0, 1, 0.01, 2, 0.0)
        for nm, sp in (('c, м/с', self.speed_spin), ('ρ', self.density_spin),
                       ('погл. дБ/м', self.abs_spin), ('LP, Гц', self.lp_spin), ('рассев.', self.scatter_spin)):
            page.pack_start(self._row(nm, sp), False, False, 0)
        for w in (self.name_entry, self.ir_entry, self.duration_spin, *self.size_spins,
                  self.molar_spin, self.gamma_spin, self.temp_spin,
                  self.speed_spin, self.density_spin, self.abs_spin, self.lp_spin, self.scatter_spin):
            try:
                w.connect('value-changed' if isinstance(w, Gtk.SpinButton) else
                          ('changed' if isinstance(w, (Gtk.Entry, Gtk.ComboBoxText)) else 'notify'),
                          self.on_room_field)
            except Exception:
                pass

        page.pack_start(Gtk.Separator(), False, False, 2)
        self.wall_combo = Gtk.ComboBoxText()
        self.wall_combo.connect('changed', self.on_wall_combo)
        page.pack_start(self.wall_combo, False, False, 0)
        wrow = Gtk.Box(spacing=3)
        self.wall_fields = [self.spin(-100, 100, 0.1, 2) for _ in range(6)]
        for i, sp in enumerate(self.wall_fields):
            wrow.pack_start(sp, False, False, 0); sp.connect('value-changed', self.on_wall_field)
        page.pack_start(wrow, False, False, 0)
        row = Gtk.Box(spacing=4)
        for txt, cb in (('+ стена', self.add_wall), ('− стена', self.del_wall)):
            b = Gtk.Button(label=txt); b.connect('clicked', lambda *_, f=cb: f()); row.pack_start(b, False, False, 0)
            if cb == self.del_wall: self.del_wall_btn = b
        page.pack_start(row, False, False, 0)

    def _row(self, text, widget):
        row = Gtk.Box(spacing=5)
        l = Gtk.Label(label=text, xalign=0); l.set_size_request(92, -1)
        row.pack_start(l, False, False, 0)
        row.pack_start(widget, True, True, 0)
        return row

    def _build_listener_tab(self):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5, margin=6)
        self._add_tab(page, 'Слушатели')
        self.listener_combo = Gtk.ComboBoxText(); self.listener_combo.connect('changed', self.on_listener_combo)
        page.pack_start(self.listener_combo, False, False, 0)
        row = Gtk.Box(spacing=4)
        for txt, cb in (('+ слушатель', self.add_listener), ('−', self.del_listener)):
            b = Gtk.Button(label=txt); b.connect('clicked', lambda *_, f=cb: f()); row.pack_start(b, False, False, 0)
            if cb == self.del_listener: self.del_listener_btn = b
        page.pack_start(row, False, False, 0)
        self.l_pos = [self.spin(-100, 100, 0.1, 2) for _ in range(3)]
        page.pack_start(self._row('x / y / z', self._hbox(self.l_pos)), False, False, 0)
        self.l_yaw = self.spin(-360, 360, 5, 1)
        page.pack_start(self._row('yaw°', self.l_yaw), False, False, 0)
        self.l_gain = self.spin(0, 3, 0.05, 2, 1.0)
        page.pack_start(self._row('gain', self.l_gain), False, False, 0)
        self.l_output = self.entry(); page.pack_start(self._row('WAV (опц.)', self.l_output), False, False, 0)
        self.listener_note = Gtk.Label(label='Несколько слушателей: выходы складываются.', xalign=0)
        self.listener_note.set_line_wrap(True)
        page.pack_start(self.listener_note, False, False, 0)
        for w in (self.l_yaw, self.l_gain, *self.l_pos):
            w.connect('value-changed', self.on_listener_field)
        self.l_output.connect('changed', self.on_listener_field)

    def _build_source_tab(self):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5, margin=6)
        self._add_tab(page, 'Источники')
        self.source_combo = Gtk.ComboBoxText(); self.source_combo.connect('changed', self.on_source_combo)
        page.pack_start(self.source_combo, False, False, 0)
        row = Gtk.Box(spacing=4)
        for txt, cb in (('+ источник', self.add_source), ('−', self.del_source)):
            b = Gtk.Button(label=txt); b.connect('clicked', lambda *_, f=cb: f()); row.pack_start(b, False, False, 0)
            if cb == self.del_source: self.del_source_btn = b
        page.pack_start(row, False, False, 0)
        self.s_id = self.entry(); page.pack_start(self._row('id', self.s_id), False, False, 0)
        self.s_kind = Gtk.ComboBoxText()
        for k, nm in (('file', 'Файл WAV'), ('tone', 'Тон (tone:440)'), ('noise', 'Шум (noise:white)'),
                      ('pipewire', 'PipeWire source'), ('player', 'Плеер / monitor sink')):
            self.s_kind.append(k, nm)
        self.s_kind.connect('changed', self.on_kind_changed)
        page.pack_start(self._row('тип', self.s_kind), False, False, 0)
        self.s_input = self.entry(); page.pack_start(self._row('вход', self.s_input), False, False, 0)
        self.s_pw = Gtk.ComboBoxText(); self.s_pw.connect('changed', self.on_pw_node)
        page.pack_start(self._row('PipeWire', self.s_pw), False, False, 0)
        prow = Gtk.Box(spacing=4)
        self.s_browse = Gtk.Button(label='Выбрать WAV…'); self.s_browse.connect('clicked', lambda *_: self.browse_source())
        self.s_pw_refresh = Gtk.Button(label='↻ узлы'); self.s_pw_refresh.connect('clicked', lambda *_: self.refresh_pw_nodes())
        prow.pack_start(self.s_browse, False, False, 0); prow.pack_start(self.s_pw_refresh, False, False, 0)
        page.pack_start(prow, False, False, 0)
        self.s_pos = [self.spin(-100, 100, 0.1, 2) for _ in range(3)]
        page.pack_start(self._row('x / y / z', self._hbox(self.s_pos)), False, False, 0)
        self.s_traj_type = Gtk.ComboBoxText()
        for k, nm in (('linear', 'Линейная'), ('smooth', 'Плавная (Catmull-Rom)'),
                      ('step', 'Ступеньками'), ('orbit', 'Орбита (круг)')):
            self.s_traj_type.append(k, nm)
        self.s_traj_type.set_active_id('linear')
        self.s_traj_type.connect('changed', self.on_source_field)
        page.pack_start(self._row('траектория', self.s_traj_type), False, False, 0)
        self.s_orbit_radius = self.spin(0.1, 60, 0.1, 2, 2.0)
        self.s_orbit_period = self.spin(0.2, 120, 0.1, 1, 4.0)
        orrow = Gtk.Box(spacing=4)
        orrow.pack_start(Gtk.Label(label='R'), False, False, 0); orrow.pack_start(self.s_orbit_radius, False, False, 0)
        orrow.pack_start(Gtk.Label(label='T'), False, False, 0); orrow.pack_start(self.s_orbit_period, False, False, 0)
        page.pack_start(orrow, False, False, 0)
        self.s_gain = self.spin(0, 3, 0.05, 2, 1.0)
        page.pack_start(self._row('gain', self.s_gain), False, False, 0)
        self.s_profile = Gtk.ComboBoxText(); self.s_profile.connect('changed', self.on_source_profile)
        page.pack_start(self._row('профиль', self.s_profile), False, False, 0)
        self.s_loop = Gtk.CheckButton(label='Циклить вход до длительности')
        page.pack_start(self.s_loop, False, False, 0)
        page.pack_start(Gtk.Separator(), False, False, 2)
        self.traj_combo = Gtk.ComboBoxText(); self.traj_combo.connect('changed', self.on_traj_combo)
        page.pack_start(self.traj_combo, False, False, 0)
        self.key_fields = [self.spin(-1000, 1000, 0.05, 2) for _ in range(4)]
        self.key_fields[0] = self.spin(0, 1000, 0.05, 2)
        page.pack_start(self._row('ключ t/x/y/z', self._hbox(self.key_fields)), False, False, 0)
        krow = Gtk.Box(spacing=4)
        for txt, cb in (('+ ключ в t', self.add_key), ('− ключ', self.del_key)):
            b = Gtk.Button(label=txt); b.connect('clicked', lambda *_, f=cb: f()); krow.pack_start(b, False, False, 0)
            if cb == self.del_key: self.del_key_btn = b
        page.pack_start(krow, False, False, 0)
        self.traj_loop = Gtk.CheckButton(label='Цикл траектории')
        page.pack_start(self.traj_loop, False, False, 0)
        self.traj_snap = Gtk.CheckButton(label='Тащить ключ в текущем t')
        self.traj_snap.set_active(True)
        page.pack_start(self.traj_snap, False, False, 0)
        for w in (self.s_id, self.s_input):
            w.connect('changed', self.on_source_field)
        for w in (*self.s_pos, self.s_gain, self.s_orbit_radius, self.s_orbit_period):
            w.connect('value-changed', self.on_source_field)
        for w in self.key_fields:
            w.connect('value-changed', self.on_key_field)
        for w in (self.s_loop, self.traj_loop):
            w.connect('toggled', self.on_source_field)

    def _build_profile_tab(self):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5, margin=6)
        self._add_tab(page, 'Профили')
        self.prof_combo = Gtk.ComboBoxText(); self.prof_combo.connect('changed', self.on_profile_combo)
        page.pack_start(self.prof_combo, False, False, 0)
        row = Gtk.Box(spacing=4)
        for txt, cb in (('+ профиль', self.add_profile), ('−', self.del_profile)):
            b = Gtk.Button(label=txt); b.connect('clicked', lambda *_, f=cb: f()); row.pack_start(b, False, False, 0)
            if cb == self.del_profile: self.del_profile_btn = b
        page.pack_start(row, False, False, 0)
        self.prof_ir = self.entry(); page.pack_start(self._row('IR профиля', self.prof_ir), False, False, 0)
        self.prof_fields = {}
        for k, lo, hi, st, dg, val in (('mix', 0, 1, 0.01, 2, 0.25), ('lowcut', 0, 1000, 1, 0, 80),
                                       ('highcut', 0, 24000, 100, 0, 18000), ('width', 0, 2, 0.05, 2, 1.0),
                                       ('delay', 0, 500, 1, 1, 0), ('feedback', 0, 0.95, 0.01, 2, 0),
                                       ('drive', 0, 1, 0.01, 2, 0), ('ring', 0, 60, 0.5, 1, 0),
                                       ('tremolo', 0, 12, 0.1, 1, 0), ('gain', 0, 3, 0.05, 2, 1.0)):
            sp = self.spin(lo, hi, st, dg, val); self.prof_fields[k] = sp
            sp.connect('value-changed', self.on_profile_field)
            page.pack_start(self._row(k, sp), False, False, 0)
        self.prof_lim = Gtk.CheckButton(label='limiter'); self.prof_lim.set_active(True)
        self.prof_lim.connect('toggled', self.on_profile_field)
        page.pack_start(self.prof_lim, False, False, 0)
        self.prof_ir.connect('changed', self.on_profile_field)

    def _build_scenario_tab(self):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin=6)
        self._add_tab(page, 'Сценарии')
        page.pack_start(Gtk.Label(label='Готовые локации и сцены:', xalign=0), False, False, 0)
        self.scenario_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        page.pack_start(self.scenario_box, False, False, 0)
        self._scenario_buttons = {}
        for path in sorted(glob.glob(os.path.join(ROOMS_DIR, '*.json'))):
            title = os.path.splitext(os.path.basename(path))[0]
            try:
                d = json.load(open(path, encoding='utf-8')); title = d.get('name', title)
            except Exception:
                pass
            b = Gtk.Button(label=title)
            b.connect('clicked', lambda *_, p=path: self.load_path(p))
            self.scenario_box.pack_start(b, False, False, 0)
        page.pack_start(Gtk.Label(label='Сценарий также можно выбрать вверху. Рендер идёт в ~/.cache/gpu-reverb/renders.', xalign=0), False, False, 0)

    def _hbox(self, widgets):
        b = Gtk.Box(spacing=3)
        for w in widgets: b.pack_start(w, False, False, 0)
        return b

    # ------------------------------------------------------------ loading / saving
    def load_path(self, path):
        try:
            data = json.load(open(path, encoding='utf-8'))
        except Exception as e:
            self.status(f'Не удалось открыть {path}: {e}')
            return
        errs = R.validate_room(data)
        if errs:
            self.status('Ошибки комнаты: ' + '; '.join(errs))
        self.room_path = path
        self.base_dir = os.path.dirname(os.path.abspath(path))
        base = json.loads(json.dumps(DEFAULT_ROOM))
        base.update({k: v for k, v in data.items() if k not in ('room', 'medium', 'profiles')})
        base['room'] = {**DEFAULT_ROOM['room'], **(data.get('room') or {})}
        base['medium'] = {**DEFAULT_ROOM['medium'], **(data.get('medium') or {})}
        base['profiles'] = data.get('profiles') or base.get('profiles') or {}
        base['listeners'] = data.get('listeners') or base['listeners']
        base['sources'] = data.get('sources') or []
        self.room = base
        self.sel = {'type': None, 'idx': -1}
        self.cam_yaw, self.cam_pitch, self.cam_zoom = -35.0, 28.0, 1.0
        self.preview_t = 0.0
        self.updating = True
        try:
            self._load_all()
        finally:
            self.updating = False
        self._sync_selection()
        self.update_availability()
        try:
            self.refresh_pw_nodes()
        except Exception:
            pass
        self.canvas.queue_draw()
        self.status(f'Загружено: {path} · {len(self.room.get("sources", []))} источников, '
                    f'{len(self.room.get("listeners", []))} слушателей')

    def _load_all(self):
        self.name_entry.set_text(str(self.room.get('name', '')))
        size = self.room.get('room', {}).get('size', [8, 6, 3])
        for s, v in zip(self.size_spins, size): s.set_value(float(v))
        self.duration_spin.set_value(float(self.room.get('duration', 4)))
        self.ir_entry.set_text(str(self.room.get('room', {}).get('ir', '')))
        self._load_medium_fields()
        self._refresh_walls()
        self._refresh_listeners()
        self._refresh_profiles()
        self._refresh_sources()
        dur = max(0.2, float(self.room.get('duration', 4)))
        self.preview_scale.set_range(0, dur)
        self.preview_scale.set_value(0)
        self.time_label.set_text('0.00s')
        self._refresh_scenario_combo()

    def _refresh_scenario_combo(self):
        self.scenario_combo.remove_all()
        names = []
        for path in sorted(glob.glob(os.path.join(ROOMS_DIR, '*.json'))):
            nm = os.path.splitext(os.path.basename(path))[0]
            try:
                nm = json.load(open(path, encoding='utf-8')).get('name', nm)
            except Exception:
                pass
            self.scenario_combo.append(path, nm); names.append(path)
        if self.room_path in names:
            self.scenario_combo.set_active_id(self.room_path)
        else:
            self.scenario_combo.set_active(-1)

    def on_scenario(self, combo):
        if self.updating: return
        p = combo.get_active_id()
        if p and p != self.room_path:
            self.load_path(p)

    # ------------------------------------------------------------ medium
    def _load_medium_fields(self):
        raw = self.room.get('medium', {}) or {}
        preset = raw.get('preset', 'air')
        if preset not in ('air', 'helium', 'co2', 'methane', 'water', 'custom'):
            preset = 'custom'
        self.med_preset.set_active_id(preset)
        med = R.normalize_medium(raw)
        self.speed_spin.set_value(float(med['speed']))
        self.density_spin.set_value(float(med['density']))
        self.abs_spin.set_value(float(med['absorption_db_m']))
        self.lp_spin.set_value(float(med['lp_hz']))
        self.scatter_spin.set_value(float(med['scatter']))
        self.molar_spin.set_value(float(raw.get('molar_mass_g', 29.0)))
        self.gamma_spin.set_value(float(raw.get('gamma', 1.4)))
        self.temp_spin.set_value(float(raw.get('temp_c', 20.0)))
        self.update_availability()

    def on_medium_preset(self, combo):
        if self.updating: return
        preset = combo.get_active_id() or 'air'
        raw = {'preset': preset}
        if preset == 'custom':
            raw.update({'molar_mass_g': self.molar_spin.get_value(),
                        'gamma': self.gamma_spin.get_value(), 'temp_c': self.temp_spin.get_value()})
        self.room['medium'] = raw
        self.updating = True
        try:
            self._load_medium_fields()
        finally:
            self.updating = False
        self.mark()

    def on_room_field(self, *a):
        if self.updating or not self.room: return
        r = self.room
        r['name'] = self.name_entry.get_text()
        r['duration'] = max(0.2, self.duration_spin.get_value())
        r.setdefault('room', {})['size'] = [max(0.5, s.get_value()) for s in self.size_spins]
        r['room']['ir'] = self.ir_entry.get_text().strip()
        med = {'preset': self.med_preset.get_active_id() or 'air',
               'speed': self.speed_spin.get_value(), 'density': self.density_spin.get_value(),
               'absorption_db_m': self.abs_spin.get_value(), 'lp_hz': self.lp_spin.get_value(),
               'scatter': self.scatter_spin.get_value()}
        if med['preset'] == 'custom':
            med.update({'molar_mass_g': self.molar_spin.get_value(),
                        'gamma': self.gamma_spin.get_value(), 'temp_c': self.temp_spin.get_value()})
            calc = R.normalize_medium(med)
            self.updating = True
            try:
                self.speed_spin.set_value(float(calc['speed']))
                self.density_spin.set_value(float(calc['density']))
            finally:
                self.updating = False
            med['speed'] = float(calc['speed']); med['density'] = float(calc['density'])
        # keep user speed override only when present; normalize will use it
        self.room['medium'] = med
        self.preview_scale.set_range(0, max(0.2, r['duration']))
        self.update_availability()
        self.mark()

    # ------------------------------------------------------------ walls
    def _wall(self):
        return self.room.setdefault('room', {}).setdefault('walls', [])

    def _refresh_walls(self):
        self.wall_combo.remove_all()
        for i, w in enumerate(self._wall()):
            self.wall_combo.append(str(i), f'Стена {i+1}: {[round(float(x),1) for x in w]}')
        if self._wall():
            self.wall_combo.set_active(0)
        else:
            self.wall_combo.set_active(-1)
        self._load_wall_fields()

    def on_wall_combo(self, combo):
        if self.updating: return
        self._load_wall_fields(); self.update_availability(); self.canvas.queue_draw()

    def _load_wall_fields(self):
        i = self._idx_from_combo(self.wall_combo)
        self.updating = True
        try:
            if i is not None and i < len(self._wall()):
                w = self._wall()[i]
                vals = list(w) + [0, 0, 0, 0, 0, 0]
                if len(w) == 4:
                    vals = list(w) + [0, 0, float(self.room.get('room', {}).get('size', [0, 0, 3])[2])]
                for sp, v in zip(self.wall_fields, vals[:6]): sp.set_value(float(v))
        finally:
            self.updating = False

    def on_wall_field(self, *a):
        if self.updating or not self.room: return
        i = self._idx_from_combo(self.wall_combo)
        if i is None or i >= len(self._wall()): return
        self._wall()[i] = [round(sp.get_value(), 2) for sp in self.wall_fields]
        self.updating = True
        try:
            self._refresh_walls()
        finally:
            self.updating = False
        self.mark()

    def add_wall(self):
        if not self.room: return
        W, D, H = self.room.get('room', {}).get('size', [8, 6, 3])
        self._wall().append([round(W / 2, 2), 0.0, round(W / 2, 2), round(D, 2), 0.0, round(H, 2)])
        self.updating = True
        try: self._refresh_walls(); self.wall_combo.set_active(len(self._wall()) - 1)
        finally: self.updating = False
        self._load_wall_fields(); self.update_availability(); self.mark()

    def del_wall(self):
        i = self._idx_from_combo(self.wall_combo)
        if i is not None and i < len(self._wall()):
            self._wall().pop(i)
            self.updating = True
            try: self._refresh_walls()
            finally: self.updating = False
            self.update_availability(); self.mark()

    # ------------------------------------------------------------ listeners
    def _listeners(self):
        return self.room.setdefault('listeners', [])

    def _idx_from_combo(self, combo):
        s = combo.get_active_id()
        try: return int(s) if s is not None else None
        except Exception: return None

    def _refresh_listeners(self):
        self.listener_combo.remove_all()
        for i, l in enumerate(self._listeners()):
            self.listener_combo.append(str(i), f"{l.get('id', 'L'+str(i+1))} — {l.get('name','')}")
        if self._listeners():
            self.listener_combo.set_active(0)
        self._load_listener_fields()

    def on_listener_combo(self, combo):
        if self.updating: return
        self._load_listener_fields(); self.update_availability(); self.canvas.queue_draw()

    def _load_listener_fields(self):
        i = self._idx_from_combo(self.listener_combo)
        self.updating = True
        try:
            if i is not None and i < len(self._listeners()):
                l = self._listeners()[i]
                pos = l.get('pos', [0, 0, 1.6])
                for sp, v in zip(self.l_pos, pos): sp.set_value(float(v))
                self.l_yaw.set_value(float(l.get('yaw', 0)))
                self.l_gain.set_value(float(l.get('gain', 1.0)))
                self.l_output.set_text(str(l.get('output', '')))
        finally:
            self.updating = False

    def on_listener_field(self, *a):
        if self.updating or not self.room: return
        i = self._idx_from_combo(self.listener_combo)
        if i is None or i >= len(self._listeners()): return
        l = self._listeners()[i]
        l['pos'] = [round(sp.get_value(), 2) for sp in self.l_pos]
        l['yaw'] = round(self.l_yaw.get_value(), 1)
        l['gain'] = round(self.l_gain.get_value(), 2)
        l['output'] = self.l_output.get_text().strip()
        self.mark()

    def add_listener(self):
        if not self.room: return
        W, D, H = self.room.get('room', {}).get('size', [8, 6, 3])
        ids = {l.get('id') for l in self._listeners()}
        n = 1
        while f'L{n}' in ids: n += 1
        self._listeners().append({'id': f'L{n}', 'name': f'Listener {n}',
                                  'pos': [round(W / 2, 2), round(D / 2, 2), round(H * 0.55, 2)],
                                  'yaw': 0, 'gain': 1.0, 'output': ''})
        self.updating = True
        try:
            self._refresh_listeners(); self.listener_combo.set_active(len(self._listeners()) - 1)
            self._load_listener_fields()
        finally:
            self.updating = False
        self.update_availability(); self.mark()

    def del_listener(self):
        if len(self._listeners()) <= 1: return
        i = self._idx_from_combo(self.listener_combo)
        if i is not None:
            self._listeners().pop(i)
            self.updating = True
            try: self._refresh_listeners()
            finally: self.updating = False
            self.update_availability(); self.mark()

    # ------------------------------------------------------------ sources
    def _sources(self):
        return self.room.setdefault('sources', [])

    def _refresh_sources(self):
        self.source_combo.remove_all()
        for i, s in enumerate(self._sources()):
            self.source_combo.append(str(i), f"{s.get('id', 'S'+str(i+1))} — {s.get('kind','file')} · {s.get('input','')}")
        self.source_combo.set_active(0 if self._sources() else -1)
        self._load_source_fields()

    def on_source_combo(self, combo):
        if self.updating: return
        self._load_source_fields(); self.update_availability(); self.canvas.queue_draw()

    def _load_source_fields(self):
        i = self._idx_from_combo(self.source_combo)
        self.updating = True
        try:
            if i is not None and i < len(self._sources()):
                s = self._sources()[i]
                self.s_id.set_text(str(s.get('id', f'S{i+1}')))
                kind = s.get('kind', 'file')
                self.s_kind.set_active_id(kind if kind in ('file', 'tone', 'noise', 'pipewire', 'player') else 'file')
                self.s_input.set_text(str(s.get('input', '')))
                pos = s.get('pos', [0, 0, 0])
                for sp, v in zip(self.s_pos, pos): sp.set_value(float(v))
                self.s_gain.set_value(float(s.get('gain', 1.0)))
                self.s_loop.set_active(bool(s.get('loop', True)))
                self.traj_loop.set_active(bool(s.get('trajectory_loop', False)))
                self.s_traj_type.set_active_id(s.get('trajectory_type', 'linear') or 'linear')
                orb = s.get('orbit') or {}
                self.s_orbit_radius.set_value(float(orb.get('radius', 2.0)))
                self.s_orbit_period.set_value(float(orb.get('period', 4.0)))
                prof = s.get('profile', '')
                if self.s_profile.get_active_id() != prof:
                    self.s_profile.set_active_id(prof)
                self._refresh_traj(select=0)
            else:
                self.traj_combo.remove_all()
        finally:
            self.updating = False

    def add_source(self):
        if not self.room: return
        W, D, H = self.room.get('room', {}).get('size', [8, 6, 3])
        ids = {s.get('id') for s in self._sources()}
        n = 1
        while f'S{n}' in ids: n += 1
        prof = next(iter(self._profiles()), '')
        self._sources().append({'id': f'S{n}', 'name': f'Source {n}', 'kind': 'tone',
                                'input': 'tone:440', 'pos': [round(W * 0.25, 2), round(D * 0.5, 2),
                                                              round(H * 0.45, 2)],
                                'gain': 0.35, 'profile': prof, 'loop': True, 'trajectory': []})
        self.updating = True
        try:
            self._refresh_sources(); self.source_combo.set_active(len(self._sources()) - 1)
            self._load_source_fields()
        finally:
            self.updating = False
        self.update_availability(); self.mark()

    def del_source(self):
        i = self._idx_from_combo(self.source_combo)
        if i is None or i >= len(self._sources()): return
        self._sources().pop(i)
        self.updating = True
        try:
            self._refresh_sources()
        finally:
            self.updating = False
        self.update_availability(); self.mark()

    def on_kind_changed(self, combo):
        if self.updating or not self.room: return
        i = self._idx_from_combo(self.source_combo)
        if i is None or i >= len(self._sources()): return
        s = self._sources()[i]
        kind = combo.get_active_id() or 'file'
        s['kind'] = kind
        if kind == 'tone' and not str(s.get('input', '')).startswith('tone:'):
            s['input'] = 'tone:440'; self.s_input.set_text('tone:440')
        elif kind == 'noise' and not str(s.get('input', '')).startswith('noise:'):
            s['input'] = 'noise:white'; self.s_input.set_text('noise:white')
        elif kind == 'player':
            if not str(s.get('input', '')).startswith('@'):
                s['input'] = '@DEFAULT_AUDIO_SINK@'; self.s_input.set_text('@DEFAULT_AUDIO_SINK@')
        elif kind == 'pipewire':
            cur = str(s.get('input', ''))
            if not cur or cur.startswith(('tone:', 'noise:')) or cur.endswith('.wav'):
                s['input'] = '@DEFAULT_AUDIO_SOURCE@'; self.s_input.set_text('@DEFAULT_AUDIO_SOURCE@')
        elif kind == 'file':
            cur = str(s.get('input', ''))
            if cur.startswith(('tone:', 'noise:')):
                s['input'] = ''; self.s_input.set_text('')
        self.updating = True
        try:
            self._refresh_sources(); self.source_combo.set_active(i); self._load_source_fields()
        finally:
            self.updating = False
        self.update_availability(); self.mark()

    def on_source_field(self, *a):
        if self.updating or not self.room: return
        i = self._idx_from_combo(self.source_combo)
        if i is None or i >= len(self._sources()): return
        s = self._sources()[i]
        s['id'] = self.s_id.get_text().strip() or s.get('id', f'S{i+1}')
        s['kind'] = self.s_kind.get_active_id() or 'file'
        s['input'] = self.s_input.get_text().strip()
        s['pos'] = [round(sp.get_value(), 2) for sp in self.s_pos]
        s['gain'] = round(self.s_gain.get_value(), 2)
        s['loop'] = self.s_loop.get_active()
        s['trajectory_loop'] = self.traj_loop.get_active()
        tt = self.s_traj_type.get_active_id() or 'linear'
        s['trajectory_type'] = tt
        if tt == 'orbit':
            s['orbit'] = {'center': [round(x, 2) for x in s['pos']],
                          'radius': round(self.s_orbit_radius.get_value(), 2),
                          'period': round(self.s_orbit_period.get_value(), 2),
                          'phase': float((s.get('orbit') or {}).get('phase', 0.0))}
        else:
            s.pop('orbit', None)
        if self.s_profile.get_active_id():
            s['profile'] = self.s_profile.get_active_id()
        self.update_availability(); self.mark()

    def on_source_profile(self, combo):
        if self.updating or not self.room: return
        i = self._idx_from_combo(self.source_combo)
        if i is not None and i < len(self._sources()):
            self._sources()[i]['profile'] = combo.get_active_id() or ''
            self.mark()

    def browse_source(self):
        d = Gtk.FileChooserDialog('Выбрать звук', self, Gtk.FileChooserAction.OPEN,
                                  (Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
                                   Gtk.STOCK_OPEN, Gtk.ResponseType.OK))
        f = Gtk.FileFilter(); f.set_name('WAV'); f.add_pattern('*.wav'); d.add_filter(f)
        r = d.run()
        if r == Gtk.ResponseType.OK:
            path = d.get_filename()
            if path:
                self.s_input.set_text(path)
                i = self._idx_from_combo(self.source_combo)
                if i is not None and i < len(self._sources()):
                    self._sources()[i]['input'] = path; self._sources()[i]['kind'] = 'file'
        d.destroy()

    def refresh_pw_nodes(self):
        self.s_pw.remove_all()
        nodes = [('gpu_reverb', 'gpu_reverb (sink)'), ('@DEFAULT_AUDIO_SOURCE@', 'default source'),
                 ('@DEFAULT_AUDIO_SINK@', 'default sink monitor')]
        try:
            out = subprocess.run(['wpctl', 'status'], capture_output=True, text=True, timeout=2).stdout
            for m in re.finditer(r'(\d+)\.\s+(.+)', out):
                nid = m.group(1)
                try:
                    info = subprocess.run(['wpctl', 'inspect', nid], capture_output=True,
                                          text=True, timeout=1).stdout
                    nm = re.search(r'node\.name\s*=\s*"([^"]+)"', info)
                    desc = re.search(r'node\.description\s*=\s*"([^"]+)"', info)
                    if nm:
                        name = nm.group(1)
                        if not any(n[0] == name for n in nodes):
                            nodes.append((name, desc.group(1) if desc else name))
                except Exception:
                    pass
        except Exception:
            pass
        for name, label in nodes:
            self.s_pw.append(name, f'{label} — {name}' if label != name else name)
        cur = self.s_input.get_text().strip()
        if cur and self.s_pw.get_active_id() != cur and any(n[0] == cur for n in nodes):
            self.s_pw.set_active_id(cur)

    def on_pw_node(self, combo):
        if self.updating: return
        n = combo.get_active_id()
        if n:
            self.s_input.set_text(n)

    # ------------------------------------------------------------ trajectory
    def _traj(self):
        i = self._idx_from_combo(self.source_combo)
        if i is None or i >= len(self._sources()): return None
        return self._sources()[i].setdefault('trajectory', [])

    def _refresh_traj(self, select=0):
        tr = self._traj()
        self.traj_combo.remove_all()
        if tr:
            for j, k in enumerate(tr):
                self.traj_combo.append(str(j), f"{float(k.get('t',0)):.2f}s  {k.get('pos', [0,0,0])}")
            self.traj_combo.set_active(select if select is not None and select < len(tr) else 0)
        else:
            self.traj_combo.set_active(-1)
        self._load_traj_key_fields()

    def on_traj_combo(self, combo):
        if self.updating: return
        self._load_traj_key_fields(); self.update_availability(); self.canvas.queue_draw()

    def _traj_idx(self):
        return self._idx_from_combo(self.traj_combo)

    def _load_traj_key_fields(self):
        tr = self._traj()
        j = self._traj_idx()
        self.updating = True
        try:
            if tr and j is not None and j < len(tr):
                k = tr[j]
                pos = k.get('pos', [0, 0, 0])
                vals = [float(k.get('t', 0))] + [float(x) for x in pos]
                for sp, v in zip(self.key_fields, vals): sp.set_value(v)
        finally:
            self.updating = False
        self.update_availability()

    def on_key_field(self, *a):
        if self.updating or not self.room: return
        tr = self._traj(); j = self._traj_idx()
        if not tr or j is None or j >= len(tr): return
        tr[j]['t'] = max(0.0, round(self.key_fields[0].get_value(), 2))
        tr[j]['pos'] = [round(self.key_fields[k].get_value(), 2) for k in (1, 2, 3)]
        tr.sort(key=lambda x: float(x.get('t', 0)))
        self.updating = True
        try:
            self._refresh_traj(select=min(j, len(tr) - 1))
        finally:
            self.updating = False
        self.mark()

    def _set_key_at(self, t, pos, quiet=False):
        tr = self._traj()
        if tr is None: return
        for j, k in enumerate(tr):
            if abs(float(k.get('t', 0)) - t) < 0.03:
                k['pos'] = [round(float(x), 2) for x in pos]
                break
        else:
            tr.append({'t': round(float(t), 2), 'pos': [round(float(x), 2) for x in pos]})
            tr.sort(key=lambda x: float(x.get('t', 0)))
        if not quiet:
            self.updating = True
            try: self._refresh_traj()
            finally: self.updating = False
            self.mark()

    def add_key(self):
        if not self.room or not self._sources(): return
        i = self._idx_from_combo(self.source_combo)
        if i is None: return
        src = self._sources()[i]
        pos, _ = self._source_pos(src, self.preview_t)
        if not src.get('trajectory'):
            src['trajectory'] = []
        self._set_key_at(self.preview_t, pos)
        self._refresh_traj(select=len(src['trajectory']) - 1)
        self.status(f'ключ добавлен: t={self.preview_t:.2f}s')

    def del_key(self):
        tr = self._traj(); j = self._traj_idx()
        if tr is None or j is None or j >= len(tr): return
        tr.pop(j)
        self.updating = True
        try: self._refresh_traj()
        finally: self.updating = False
        self.mark()

    # ------------------------------------------------------------ profiles
    def _profiles(self):
        return self.room.setdefault('profiles', {})

    def _refresh_profiles(self):
        self.prof_combo.remove_all()
        for name in self._profiles():
            self.prof_combo.append(name, name)
        self.prof_combo.set_active(0 if self._profiles() else -1)
        self._refresh_profile_combos()
        self._load_profile_fields()

    def _refresh_profile_combos(self):
        cur = self.s_profile.get_active_id()
        self.s_profile.remove_all()
        for name in self._profiles():
            self.s_profile.append(name, name)
        if cur and cur in self._profiles():
            self.s_profile.set_active_id(cur)
        elif self._profiles():
            self.s_profile.set_active(0)

    def on_profile_combo(self, combo):
        if self.updating: return
        self._load_profile_fields(); self.update_availability(); self.canvas.queue_draw()

    def _load_profile_fields(self):
        name = self.prof_combo.get_active_id()
        self.updating = True
        try:
            p = self._profiles().get(name) if name else None
            if p is not None:
                self.prof_ir.set_text(str(p.get('ir', '')))
                for k, sp in self.prof_fields.items():
                    sp.set_value(float(p.get(k, 0.0 if k not in ('mix', 'width', 'gain') else
                                             {'mix': 0.25, 'width': 1.0, 'gain': 1.0}[k])))
                self.prof_lim.set_active(bool(p.get('limiter', 1)))
        finally:
            self.updating = False

    def on_profile_field(self, *a):
        if self.updating or not self.room: return
        name = self.prof_combo.get_active_id()
        if not name: return
        p = self._profiles().setdefault(name, {})
        p['ir'] = self.prof_ir.get_text().strip()
        for k, sp in self.prof_fields.items():
            p[k] = round(sp.get_value(), 3)
        p['limiter'] = 1 if self.prof_lim.get_active() else 0
        self.mark()

    def add_profile(self):
        if not self.room: return
        n = 1
        while f'p{n}' in self._profiles(): n += 1
        name = f'p{n}'
        self._profiles()[name] = {'mix': 0.25, 'lowcut': 80, 'highcut': 18000, 'width': 1.0,
                                  'delay': 0, 'feedback': 0, 'drive': 0, 'ring': 0, 'tremolo': 0,
                                  'gain': 1.0, 'limiter': 1}
        self.updating = True
        try:
            self._refresh_profiles(); self.prof_combo.set_active_id(name); self._refresh_profile_combos()
            self._load_profile_fields()
        finally:
            self.updating = False
        self.update_availability(); self.mark()

    def del_profile(self):
        name = self.prof_combo.get_active_id()
        if not name or len(self._profiles()) <= 1: return
        self._profiles().pop(name, None)
        self.updating = True
        try:
            self._refresh_profiles(); self._refresh_profile_combos()
        finally:
            self.updating = False
        self.update_availability(); self.mark()

    # ------------------------------------------------------------ selection + availability
    def _sync_selection(self):
        self._load_wall_fields()
        self._load_listener_fields()
        self._load_source_fields()
        self._load_profile_fields()

    def update_availability(self):
        if not hasattr(self, 'render_btn'): return
        # listeners
        li = self._idx_from_combo(self.listener_combo) if hasattr(self, 'listener_combo') else None
        has_l = li is not None and li < len(self._listeners())
        for w in (self.l_yaw, self.l_gain, self.l_output, *self.l_pos):
            self.avail(w, has_l)
        self.avail(self.listener_combo, bool(self._listeners()))
        # sources
        si = self._idx_from_combo(self.source_combo) if hasattr(self, 'source_combo') else None
        has_s = si is not None and si < len(self._sources())
        kind = self.s_kind.get_active_id() if hasattr(self, 's_kind') else 'file'
        for w in (self.s_id, self.s_kind, self.s_pos[0], self.s_pos[1], self.s_pos[2],
                  self.s_gain, self.s_profile, self.s_loop, self.source_combo, self.s_traj_type):
            self.avail(w, has_s)
        tt = self.s_traj_type.get_active_id() if hasattr(self, 's_traj_type') else 'linear'
        self.avail(self.s_orbit_radius, has_s and tt == 'orbit')
        self.avail(self.s_orbit_period, has_s and tt == 'orbit')
        self.avail(self.s_input, has_s and kind in ('file', 'tone', 'noise', 'player'))
        self.avail(self.s_pw, has_s and kind in ('pipewire', 'player'))
        self.avail(self.s_pw_refresh, has_s and kind in ('pipewire', 'player'))
        self.avail(self.s_browse, has_s and kind == 'file')
        has_traj = has_s and bool(self._sources()[si].get('trajectory'))
        j = self._traj_idx() if hasattr(self, 'traj_combo') else None
        has_key = has_traj and j is not None and j < len(self._sources()[si].get('trajectory', []))
        self.avail(self.traj_combo, has_s)
        self.avail(self.traj_loop, has_s)
        for w in self.key_fields:
            self.avail(w, has_key)
        # profiles
        pname = self.prof_combo.get_active_id() if hasattr(self, 'prof_combo') else None
        has_p = pname is not None and pname in self._profiles()
        self.avail(self.prof_combo, bool(self._profiles()))
        self.avail(self.prof_ir, has_p)
        for w in self.prof_fields.values(): self.avail(w, has_p)
        self.avail(self.prof_lim, has_p)
        # walls
        wi = self._idx_from_combo(self.wall_combo) if hasattr(self, 'wall_combo') else None
        has_w = wi is not None and wi < len(self._wall())
        self.avail(self.wall_combo, bool(self._wall()))
        for w in self.wall_fields: self.avail(w, has_w)
        # medium custom fields
        custom = (self.med_preset.get_active_id() == 'custom')
        self.avail(self.med_custom_box, custom)
        for w in (self.molar_spin, self.gamma_spin, self.temp_spin):
            self.avail(w, custom)
        # render
        has_src = bool(self._sources())
        self.avail(self.render_btn, has_src and not self._render_busy)
        if hasattr(self, 'del_listener_btn'):
            self.avail(self.del_listener_btn, len(self._listeners()) > 1)
        if hasattr(self, 'del_source_btn'):
            self.avail(self.del_source_btn, has_s)
        if hasattr(self, 'del_key_btn'):
            self.avail(self.del_key_btn, has_key)
        if hasattr(self, 'del_wall_btn'):
            self.avail(self.del_wall_btn, has_w)
        if hasattr(self, 'del_profile_btn'):
            self.avail(self.del_profile_btn, len(self._profiles()) > 1)

    # ------------------------------------------------------------ files / render
    def open_room(self):
        d = Gtk.FileChooserDialog('Открыть комнату', self, Gtk.FileChooserAction.OPEN,
                                  (Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
                                   Gtk.STOCK_OPEN, Gtk.ResponseType.OK))
        f = Gtk.FileFilter(); f.set_name('Room JSON'); f.add_pattern('*.json'); d.add_filter(f)
        d.set_current_folder(self.base_dir if os.path.isdir(self.base_dir) else ROOMS_DIR)
        r = d.run()
        if r == Gtk.ResponseType.OK and d.get_filename():
            self.load_path(d.get_filename())
        d.destroy()

    def save_room(self, silent=False):
        if not self.room: return False
        path = self.room_path
        if not path or path.endswith('.tmp.json'):
            return self.save_room_as(silent=silent)
        os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
        try:
            open(path, 'w', encoding='utf-8').write(json.dumps(self.room, ensure_ascii=False, indent=2) + '\n')
            if not silent: self.status(f'Сохранено: {path}')
            self.dirty = False
            return True
        except Exception as e:
            self.status(f'Ошибка сохранения: {e}')
            return False

    def save_room_as(self, silent=False):
        if not self.room: return False
        d = Gtk.FileChooserDialog('Сохранить комнату', self, Gtk.FileChooserAction.SAVE,
                                  (Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
                                   Gtk.STOCK_SAVE, Gtk.ResponseType.OK))
        d.set_do_overwrite_confirmation(True)
        d.set_current_folder(ROOMS_DIR)
        d.set_current_name(os.path.basename(self.room_path or 'room.json'))
        r = d.run()
        path = d.get_filename() if r == Gtk.ResponseType.OK else None
        d.destroy()
        if not path: return False
        if not path.endswith('.json'): path += '.json'
        self.room_path = path
        self.base_dir = os.path.dirname(os.path.abspath(path))
        return self.save_room(silent=silent)

    def append_log(self, text):
        b = self.log_view.get_buffer()
        b.insert(b.get_end_iter(), text if text.endswith('\n') else text + '\n')
        self.log_view.scroll_to_iter(b.get_end_iter(), 0.0, False, 0, 0)

    def render_async(self):
        if not self.room or self._render_busy or not self._sources():
            return
        self._render_busy = True
        self.update_availability()
        self.status('Рендер…')
        self.save_room(silent=True)
        os.makedirs(RENDER_DIR, exist_ok=True)
        base = os.path.splitext(os.path.basename(self.room_path or 'room'))[0]
        out = os.path.join(RENDER_DIR, f'{base}_{time.strftime("%H%M%S")}.wav')
        cmd = [sys.executable, ROOM3D, self.room_path, '--out', out]

        def worker():
            try:
                p = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
                msg = (p.stdout or '') + (p.stderr or '')
                GLib.idle_add(self.render_done, p.returncode, msg, out)
            except Exception as e:
                GLib.idle_add(self.render_done, 1, str(e), out)

        threading.Thread(target=worker, daemon=True).start()

    def render_done(self, rc, msg, out):
        self._render_busy = False
        self.update_availability()
        self.append_log(msg.strip())
        if rc == 0:
            self.status(f'Готово: {out}')
            self.log_exp.set_expanded(True)
        else:
            self.status(f'Ошибка рендера (код {rc}); см. лог')
            self.log_exp.set_expanded(True)
        return False

    def save_and_close(self):
        self.save_room(silent=True)


def main():
    path = sys.argv[1] if len(sys.argv) > 1 and os.path.exists(sys.argv[1]) else None
    app = RoomEditor(path)
    app.connect('destroy', Gtk.main_quit)
    app.show_all()
    Gtk.main()


if __name__ == '__main__':
    main()
