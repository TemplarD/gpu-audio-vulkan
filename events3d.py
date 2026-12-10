#!/usr/bin/env python3
"""events3d.py — event-driven 3D audio renderer (offline).

Scene JSON:
{
  "output": "events.wav",
  "duration": 8.0,                  # optional, seconds
  "listener": [0, 0],
  "walls": [[x1,y1,x2,y2], ...],    # optional occlusion
  "default_ir": "room.wav",         # optional fallback
  "events": [
    {"t": 0.50, "input": "step.wav", "pos": [-2.0, 1.0], "gain": 1.0, "ir": "room.wav"},
    {"t": 1.20, "input": "door.wav", "pos": [ 3.0, 0.5], "gain": 0.8}
  ]
}

Each event is convolved on the GPU, spatialized (pan/ITD or HRTF, distance,
occlusion), placed at its time offset and summed. This is a simple "sound
event" model: one JSON event = one audible object at a position and time.
"""
import json, math, os, sys, tempfile, time
import numpy as np
import scene3d as s3


def main():
    if len(sys.argv) < 2:
        print('usage: events3d.py scene.json')
        return 1
    scene = json.load(open(sys.argv[1]))
    events = scene.get('events', [])
    listener = tuple(scene.get('listener', [0.0, 0.0]))
    walls = scene.get('walls', [])
    default_ir = scene.get('default_ir')
    out_path = scene.get('output', 'events.wav')

    if not events:
        print('no events')
        return 1

    t0 = time.time()
    sr_out = None
    mix = None
    with tempfile.TemporaryDirectory(dir=os.path.dirname(os.path.abspath(__file__))) as tmp:
        for i, ev in enumerate(events):
            src = {
                'input': ev['input'],
                'pos': ev.get('pos', [0.0, 1.0]),
                'gain': float(ev.get('gain', 1.0)),
            }
            ir = ev.get('ir') or default_ir
            if ev.get('ir_l') and ev.get('ir_r'):
                src['ir_l'] = ev['ir_l']; src['ir_r'] = ev['ir_r']
            elif ev.get('hrtf'):
                src['hrtf'] = ev['hrtf']
            elif ir:
                src['ir'] = ir
            else:
                print(f"event {i}: no IR"); return 1

            y, sr, used_hrtf = s3.process_source(src, tmp, i, listener)
            if sr is None:
                print(f"event {i}: no sample rate"); return 1
            if sr_out is None:
                sr_out = sr
            elif sr != sr_out:
                print(f"event {i}: sample rate {sr} != {sr_out}"); return 1
            sr = int(sr)
            sp = s3.spatialize(y, sr, tuple(src['pos']), listener,
                               hrtf=used_hrtf, walls=walls) * src['gain']
            start = int(round(float(ev.get('t', 0.0)) * sr))
            end = start + len(sp)
            total = int(float(scene.get('duration') or 0.0) * sr)
            if mix is None:
                mix = np.zeros((max(end, total), 2), np.float32)
            if end > len(mix):
                mix = np.pad(mix, ((0, end - len(mix)), (0, 0)))
            mix[start:end, :] += sp
            print(f"event {i}: t={ev.get('t', 0.0):.3f}s {os.path.basename(ev['input'])} "
                  f"pos={src['pos']} gain={src['gain']:.2f}")

    if mix is None or sr_out is None:
        return 1
    dur = scene.get('duration')
    if dur:
        n = int(round(float(dur) * sr_out))
        mix = mix[:n] if len(mix) > n else np.pad(mix, ((0, n - len(mix)), (0, 0)))
    peak = float(np.max(np.abs(mix))) if len(mix) else 0.0
    if peak > 0.999:
        mix *= 0.999 / peak
        print(f"normalized (peak was {peak:.3f})")
    s3.write_wav_f32(out_path, mix, sr_out)
    print(f"wrote {out_path}: {mix.shape[0]} frames, {mix.shape[1]} ch @ {sr_out} Hz, "
          f"wall {time.time()-t0:.2f} s")
    return 0


if __name__ == '__main__':
    sys.exit(main())
