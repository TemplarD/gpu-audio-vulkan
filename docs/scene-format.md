# Scene JSON, format v2 (черновик)

`scene3d.py`/`events3d.py` принимают JSON. `validate_scene.py` проверяет
обязательные поля и типы до рендера:

```bash
python3 validate_scene.py scene.json
```

```json
{
  "version": 2,
  "listener": {"pos": [0, 0, 0], "yaw": 0},
  "walls": [[-2, 4, 2, 4]],
  "sources": [
    {"input": "voice.wav", "ir": "medium_room.wav",
     "pos": [1.5, 2.0, 0.0], "gain": 1.0}
  ],
  "events": [
    {"t": 1.25, "input": "car.wav", "pos": [-3.0, 1.0, 0.0]}
  ]
}
```

- `sources` — постоянные объекты; `pos` в метрах, `x` вправо, `y` вперёд,
  `z` вверх; `listener` в начале координат.
- `events` — разовые события; `t` в секундах.
- `walls` — отрезки препятствий (`x1,y1,x2,y2`) для окклюзии.
- `hrtf` у источника — массив `{az, el, ir_l, ir_r}`; см.
  `scripts/cipic_to_scene.py`.

`buses` (несколько устройств) сейчас живут отдельно в
`~/.config/gpu-reverb/outputs.json` и `multibus.py`; в v2 они описаны в
`docs/multi-output.md`.
