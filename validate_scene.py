#!/usr/bin/python3
"""Validate a GPU Reverb scene/events JSON (format v2).

Usage: python3 validate_scene.py scene.json
Exit 0 and print OK, or print errors and exit 1.  Paths are checked as
declared strings, not existence (scenes are often rendered elsewhere).
"""
import json
import math
import sys


def finite3(v):
    return isinstance(v, (list, tuple)) and len(v) == 3 and all(
        isinstance(x, (int, float)) and math.isfinite(float(x)) for x in v)


def validate(data):
    errs = []
    if not isinstance(data, dict):
        return ['top-level value must be an object']
    sources = data.get('sources', [])
    events = data.get('events', [])
    if not isinstance(sources, list) or not isinstance(events, list):
        errs.append('sources/events must be arrays')
        return errs
    if not sources and not events:
        errs.append('scene needs at least one source or event')
    for i, s in enumerate(sources):
        if not isinstance(s, dict):
            errs.append(f'sources[{i}] must be an object')
            continue
        for key in ('input', 'ir'):
            if key in s and not isinstance(s[key], str):
                errs.append(f'sources[{i}].{key} must be a string')
        if 'pos' in s and not finite3(s['pos']):
            errs.append(f'sources[{i}].pos must be [x,y,z]')
        if 'gain' in s:
            try:
                float(s['gain'])
            except Exception:
                errs.append(f'sources[{i}].gain must be numeric')
        if 'hrtf' in s and not isinstance(s['hrtf'], list):
            errs.append(f'sources[{i}].hrtf must be an array')
    for i, e in enumerate(events):
        if not isinstance(e, dict):
            errs.append(f'events[{i}] must be an object')
            continue
        if 't' not in e:
            errs.append(f'events[{i}].t is required')
        if 'input' not in e:
            errs.append(f'events[{i}].input is required')
        if 'pos' in e and not finite3(e['pos']):
            errs.append(f'events[{i}].pos must be [x,y,z]')
    if data.get('version', 2) not in (2, '2'):
        errs.append('version must be 2')
    return errs


def main():
    if len(sys.argv) != 2:
        print('usage: validate_scene.py scene.json', file=sys.stderr)
        return 2
    try:
        data = json.load(open(sys.argv[1], encoding='utf-8'))
    except Exception as e:
        print(f'JSON error: {e}', file=sys.stderr)
        return 1
    errs = validate(data)
    if errs:
        print('\n'.join(errs), file=sys.stderr)
        return 1
    print(f'OK: {len(data.get("sources", []))} sources, '
          f'{len(data.get("events", []))} events')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
