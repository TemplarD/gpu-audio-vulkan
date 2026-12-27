# 3D-комната: формат `room.json` (v1)

`room3d.py` загружает/рендерит комнату, `room_editor.py` — редактирует и
визуализирует. Формат хранит геометрию, среду, слушателей, источники,
траектории и профили эффектов.

```json
{
  "version": 1,
  "name": "Studio A",
  "room": {
    "size": [8, 6, 3],
    "ir": "medium_room.wav",
    "walls": [[4, 0, 4, 2.2, 0, 3]]
  },
  "medium": {"preset": "air", "absorption_db_m": 0.03, "lp_hz": 18000, "scatter": 0},
  "listeners": [
    {"id": "L1", "pos": [2, 1.5, 1.6], "yaw": 20, "gain": 1.0, "output": "l1.wav"},
    {"id": "L2", "pos": [5.5, 4.5, 1.6], "yaw": -35, "gain": 0.7}
  ],
  "profiles": {
    "warm": {"ir": "", "mix": 0.42, "lowcut": 90, "highcut": 7000,
             "width": 1.0, "delay": 85, "feedback": 0.18, "drive": 0.15,
             "ring": 0, "tremolo": 0, "gain": 1.0, "limiter": 1}
  },
  "sources": [
    {"id": "beacon", "kind": "tone", "input": "tone:440",
     "pos": [6.2, 4.8, 1.4], "gain": 0.35, "profile": "warm", "loop": true,
     "trajectory": [{"t": 0, "pos": [6.2, 4.8, 1.4]},
                    {"t": 2, "pos": [5.8, 1.2, 1.4]}],
     "trajectory_loop": true}
  ],
  "duration": 4.0
}
```

## Координаты и геометрия

- `x` — вправо, `y` — вперёд, `z` — вверх; метры.
- `room.size = [W, D, H]`.
- `walls`: `[x1,y1,x2,y2]` (на всю высоту) или
  `[x1,y1,x2,y2,z0,z1]`. Стена перекрывает луч слушатель↔источник:
  gain ×0.45 и low-pass 900 Гц.
- `room.ir` — IR по умолчанию (имя из `~/.local/share/gpu-audio/irs` или путь).
  IR можно переопределить в `profile.ir` или `source.ir`.

## Среда (`medium`)

Готовые пресеты (скорость звука, плотность, поглощение):

| preset | c, м/с | плотность | поглощение, дБ/м |
|---|---:|---:|---:|
| `air` | 343 | 1.2 | 0.02 |
| `helium` | 965 | 0.18 | 0.01 |
| `co2` | 267 | 1.8 | 0.08 |
| `methane` | 430 | 0.72 | 0.05 |
| `water` | 1480 | 1000 | 0.003 |

Свой газ:

```json
"medium": {"preset": "custom", "molar_mass_g": 4.0, "gamma": 1.66, "temp_c": 25}
```

Скорость считается как `c = sqrt(gamma * R * T / M)`, плотность — по
уравнению идеального газа. Для расчёта луча используются:

- `speed` — задержка распространения (относительно воздуха);
- `absorption_db_m` — `10^(-alpha*d/20)`;
- `lp_hz` и `scatter` — дополнительное затухание/ФНЧ на расстоянии;
- `density` — информационно/для пресетов.

## Слушатели (`listeners[]`)

Несколько слушателей допустимы; их стереовыходы **складываются** в общий WAV.
Можно задать `output` — отдельный WAV для слушателя. `yaw` — поворот головы
(0 = смотрит в +y). `gain` — общий уровень.

## Источники (`sources[]`)

| kind | input | поведение |
|---|---|---|
| `file` | путь WAV | читает файл, ресемплит в 48 кГц |
| `tone` | `tone:440` | синус 440 Гц |
| `noise` | `noise:white` | детерминированный шум |
| `pipewire` | имя source | захват `pw-record --target ...` |
| `player` | sink / `@DEFAULT_AUDIO_SINK@` | monitor вывода (плеер/система) |

`loop: true` повторяет вход до `duration`, `trajectory_loop` зацикливает
траекторию. `gain` — уровень источника. `profile` — имя из `profiles`.
Траектория — ключи `{"t": сек, "pos": [x,y,z], "gain": 1.0}`; интерполяция
линейная. Если траектории нет, используется `pos`.

`trajectory_type`: `linear` (по умолчанию), `smooth` (Catmull-Rom),
`step` (ступеньками), `orbit` — круг:

```json
"trajectory_type": "orbit",
"orbit": {"center": [4, 3, 1.4], "radius": 2.0, "period": 4.0, "phase": 0.0}
```

`trajectory_loop` для орбиты означает повтор периода; при `false` после
периода позиция замирает.

## Профили эффектов (`profiles`)

`mix` (0..1), `lowcut`, `highcut`, `width`, `delay` (мс), `feedback`,
`drive`, `ring` (Гц), `tremolo` (Гц), `gain`, `limiter` (0/1), `ir`.
Профиль применяется к источнику; IR берётся из `profile.ir`, `source.ir`
или `room.ir`. В редакторе недоступные поля становятся серыми.

## Рендер

```bash
python3 validate_scene.py ...   # это для v2-сцен, не комнат
python3 room3d.py rooms/studio.json --validate
python3 room3d.py rooms/studio.json --out out.wav
```

Или в редакторе: **▶ Рендер WAV** → `~/.cache/gpu-reverb/renders/`.

## Готовые сценарии

`rooms/`: `studio.json`, `cave.json`, `underwater.json`,
`gas_chamber.json`, `moving_source.json`, `empty.json`.

## Ограничения

- Офлайн-рендер использует Python/numpy-эффекты и `fft_conv` для IR;
  живой тракт PipeWire/ALSA остаётся отдельным (`fft_stream`/`fft_live`).
- Траектория меняет панораму/уровень/окклюзию по блокам 256 сэмплов;
  точная задержка среды применяется для статичных источников.
- Прямые отражения от стен не считаются (только окклюзия + IR).
