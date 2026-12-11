# Ambisonics (FOA) — задел на scene v2

`ambisonic.py` — минимальный first-order ambisonics (B-format W/X/Y/Z) на numpy.
Он не зависит от GPU и работает с блоками любого размера.

```python
import ambisonic
b = ambisonic.encode_foa(mono, az=0.5, el=0.2)  # (N, 4)
st = ambisonic.decode_stereo(b)                  # (N, 2)
quad = ambisonic.decode_quad(b)                  # FL/FR/RL/RR
rot = ambisonic.rotate_foa(b, yaw=0.3)
```

- `encode_foa` — W = mono/√2, X/Y/Z — направление (front/right/up).
- `decode_stereo` — две виртуальные кардиоидные колонки ±30°.
- `decode_quad` — четыре колонки ±45°/±135°.
- `rotate_foa` — поворот сцены вокруг вертикали, энергия сохраняется.

Проверка: `python3 test_ambisonic.py` (входит в `make test`).

Этот модуль — основа для HOA/scene-v2. Текущий live-тракт использует
equal-power панораму в `fft_stream --pos-udp`; FOA-рендер пока офлайн/для
последующей интеграции.
