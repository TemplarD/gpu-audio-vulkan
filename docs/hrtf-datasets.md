# HRTF-датасеты: CIPIC, KEMAR, SOFA

Для 3D-звука `scene3d.py` нужны пары импульсных откликов `ir_l`/`ir_r` с
метаданными `az`/`el`. Готовых пар в комплекте нет (только синтетика), вот
публичные источники.

## CIPIC (рекомендую)

- **Официальная страница:** https://ece.ucdavis.edu/cipic/spatial-sound/hrtf-data
- **Архив (MATLAB/WAV), ~170 МБ:** http://interface.cipic.ucdavis.edu/data/CIPIC_hrtf_database.zip
- **GitHub-зеркало:** https://github.com/amini-allight/cipic-hrtf-database
  (`.mat`, ~337 МБ с git; удобно, если официальный сайт недоступен)
- **Локально скачано:** `~/.local/share/gpu-audio/hrtf` (симлинк на диск с данными)
  и `/media/<диск>/projects/gpu-audio-data/hrtf`
- 45 субъектов, включая KEMAR с маленькими/большими ушами; ~2500 измерений
  на субъекта; public domain.
- Формат: HRIR + `hrir_position` (азимут/высота). Для `scene3d.py` нужно
  сконвертировать в WAV-пары и JSON-индекс:
  ```bash
  PYTHONPATH=/path/to/scipy /usr/bin/python3 scripts/cipic_to_scene.py \
    --mat ~/.local/share/gpu-audio/hrtf/standard_hrir_database/subject_003/hrir_final.mat \
    --out ~/.local/share/gpu-audio/hrtf/wav/subject_003
  ```
  Получится `hrtf_index.json` и 1250 WAV-пар (11 МБ).

```bash
scripts/fetch_hrtf.sh ~/.local/share/gpu-audio/hrtf --yes
```

## MIT KEMAR

- Историческая страница: https://sound.media.mit.edu/resources/KEMAR.html
- Компактный набор HRIR KEMAR (используется в статьях и SOFA-конвертерах).
- Лицензия/условия — на странице; для публикации проверяйте.

## SOFA (удобно для 3D)

- Каталог SOFA-баз: https://sofacoustics.org/data/database/
- SOFA-файлы содержат `SourcePosition` (az/el) и `Data.IR`; конвертация в
  WAV-пары — через `sofa2hrtf`/`python-sofa`/`SOFAtoolbox`.
- Ищите `CIPIC`, `KEMAR`, `MIT`, `Aachen` (HRIR/BRIR).

## Как подключить

1. Положите WAV-пары в `~/.local/share/gpu-audio/hrtf/`.
2. В JSON сцены:

```json
{"input": "voice.wav", "pos": [1, 2, 1],
 "hrtf": [
   {"az": -30, "el": 0,  "ir_l": "hrtf/m30_l.wav", "ir_r": "hrtf/m30_r.wav"},
   {"az":  30, "el": 45, "ir_l": "hrtf/p30e45_l.wav", "ir_r": "hrtf/p30e45_r.wav"}
 ]}
```

3. `python3 scene3d.py scene.json`.

`scene3d.py` выбирает до четырёх ближайших пар по (az, el) и смешивает их с
весами. Для elevation нужны пары, снятые на разных высотах; одной плоскости
недостаточно.

## Ограничения

- Датасеты измерены на конкретных ушах/головах; субъективно лучше подбирать
  пару под себя.
- BRIR (с комнатой) отличаются от сухих HRIR; для реверба обычно HRIR + IR
  комнаты раздельно.
- Лицензии проверяйте перед публикацией/коммерческим использованием.
