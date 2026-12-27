#!/usr/bin/python3
"""Tests for room3d: schema, media, listeners, trajectories, occlusion."""
import json
import math
import os
import sys
import tempfile
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import room3d as R


def base_room(**kw):
    r = {
        'version': 1, 'name': 't', 'room': {'size': [8, 6, 3], 'walls': []},
        'medium': {'preset': 'air'}, 'profiles': {'dry': {'mix': 0, 'limiter': 0}},
        'listeners': [{'id': 'L1', 'pos': [2, 2, 1.6]}],
        'sources': [{'id': 's1', 'kind': 'tone', 'input': 'tone:440',
                     'pos': [5, 4, 1.4], 'gain': 0.4, 'profile': 'dry'}],
        'duration': 0.5,
    }
    r.update(kw)
    return r


def test_validation():
    assert R.validate_room(base_room()) == []
    bad = base_room(); bad['listeners'] = []
    assert R.validate_room(bad)
    bad = base_room(); bad['room']['size'] = [0, 6, 3]
    assert R.validate_room(bad)
    print('room validation OK')


def test_media():
    air = R.normalize_medium({'preset': 'air'})
    he = R.normalize_medium({'preset': 'helium'})
    wat = R.normalize_medium({'preset': 'water'})
    assert abs(air['speed'] - 343) < 1
    assert wat['speed'] > he['speed'] > air['speed']
    g = R.normalize_medium({'preset': 'custom', 'molar_mass_g': 4.0, 'gamma': 1.66, 'temp_c': 25})
    expected = math.sqrt(1.66 * 8.3144626 * 298.15 / 0.004)
    assert abs(g['speed'] - expected) < 2, (g['speed'], expected)
    print(f"media OK: air={air['speed']:.0f} He={he['speed']:.0f} water={wat['speed']:.0f} custom={g['speed']:.0f}")


def test_listeners_stack():
    r = base_room(listeners=[{'id': 'L1', 'pos': [2, 2, 1.6]}, {'id': 'L2', 'pos': [5, 2, 1.6]}])
    with tempfile.TemporaryDirectory() as d:
        a = R.render_room(r, output=os.path.join(d, 'a.wav'), verbose=False)
        xa, _ = R.read_wav(a['output'])
        r2 = base_room(listeners=[{'id': 'L1', 'pos': [2, 2, 1.6]}])
        b = R.render_room(r2, output=os.path.join(d, 'b.wav'), verbose=False)
        xb, _ = R.read_wav(b['output'])
        assert len(xa) == len(xb)
        assert np.sqrt((xa * xa).mean()) > np.sqrt((xb * xb).mean()) * 1.02
    print('listener stacking OK')


def test_trajectory_and_occlusion():
    src = {'pos': [0, 0, 0], 'trajectory': [{'t': 0, 'pos': [0, 0, 0]},
                                            {'t': 2, 'pos': [4, 0, 0]}]}
    p, _ = R.sample_trajectory(src, 1.0)
    assert abs(p[0] - 2.0) < 1e-6
    smooth = {**src, 'trajectory_type': 'smooth'}
    ps, _ = R.sample_trajectory(smooth, 1.0)
    assert abs(ps[0] - 2.0) < 1e-6
    step = {**src, 'trajectory_type': 'step'}
    pst, _ = R.sample_trajectory(step, 1.5)
    assert abs(pst[0] - 0.0) < 1e-6
    orb = {'pos': [0, 0, 1], 'trajectory_type': 'orbit',
           'orbit': {'center': [0, 0, 1], 'radius': 2, 'period': 4, 'phase': 0}}
    po, _ = R.sample_trajectory(orb, 1.0)
    assert abs(po[0]) < 1e-6 and abs(po[1] - 2.0) < 1e-6
    walls = [[0, -1, 0, 1, 0, 3]]
    assert R.blocked_3d([-1, 0, 1.5], [1, 0, 1.5], walls, 3)
    assert not R.blocked_3d([1, 0, 1.5], [2, 0, 1.5], walls, 3)
    print('trajectory/occlusion OK')


def test_render_effects_medium():
    with tempfile.TemporaryDirectory() as d:
        r = base_room(medium={'preset': 'co2'}, profiles={'fx': {'mix': 0, 'drive': 0.5, 'limiter': 0}},
                      sources=[{'id': 's', 'kind': 'tone', 'input': 'tone:220', 'pos': [5, 4, 1.4],
                                'gain': 0.3, 'profile': 'fx'}])
        out = os.path.join(d, 'fx.wav')
        res = R.render_room(r, output=out, verbose=False)
        x, sr = R.read_wav(out)
        assert x.shape == (int(0.5 * sr), 2)
        assert np.isfinite(x).all() and np.abs(x).max() > 0
        assert abs(res['sr'] - 48000) < 1
    print('render/effects/medium OK')


if __name__ == '__main__':
    test_validation(); test_media(); test_listeners_stack()
    test_trajectory_and_occlusion(); test_render_effects_medium()
    print('room3d tests OK')
