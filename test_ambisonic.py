#!/usr/bin/python3
"""Smoke/geometry checks for ambisonic.py."""
import numpy as np
import ambisonic

x = np.ones(4800, dtype=np.float32)
b = ambisonic.encode_foa(x, 0.0, 0.0)
assert b.shape == (4800, 4), b.shape
assert np.isfinite(b).all()
st = ambisonic.decode_stereo(b)
assert st.shape == (4800, 2)
assert abs(float(st[:, 0].mean()) - float(st[:, 1].mean())) < 1e-4
right = ambisonic.decode_stereo(ambisonic.encode_foa(x, np.pi / 2, 0.0))
assert right[:, 1].mean() > right[:, 0].mean() * 3
rot = ambisonic.rotate_foa(b, 0.7)
assert np.allclose(np.sum(b * b), np.sum(rot * rot), rtol=1e-5)
quad = ambisonic.decode_quad(b)
assert quad.shape == (4800, 4) and np.isfinite(quad).all()
print('ambisonic OK: FOA encode/decode/rotate/quad')
