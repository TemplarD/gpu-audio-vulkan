#!/usr/bin/python3
"""Smoke test for validate_scene.py."""
import json, os, subprocess, tempfile

good = {'version': 2, 'sources': [
    {'input': 'voice.wav', 'ir': 'room.wav', 'pos': [1.0, 2.0, 0.0], 'gain': 0.8}]}
bad = {'version': 2, 'sources': [
    {'input': 'voice.wav', 'ir': 'room.wav', 'pos': [1.0, 'x', 0.0]}]}
for data, ok in ((good, True), (bad, False)):
    fd, path = tempfile.mkstemp(suffix='.json')
    os.close(fd)
    open(path, 'w').write(json.dumps(data))
    rc = subprocess.run(['./validate_scene.py', path], capture_output=True).returncode
    os.unlink(path)
    assert (rc == 0) == ok, (rc, ok)
print('scene schema OK')
