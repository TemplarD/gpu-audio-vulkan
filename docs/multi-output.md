# Несколько выходов одновременно

`multibus.py` запускает **один общий вход** (`gpu_reverb`) и **N независимых
выходов**. У каждого выхода свой target-устройство, IR, mix/gain и эффекты.
Так можно одновременно слушать в колонках, наушниках и виртуальном кабеле —
с разным ревербом.

```
apps → gpu_reverb ─┬─ fft_stream (IR A, FX A) → колонки
                   ├─ fft_stream (IR B, FX B) → наушники
                   └─ fft_stream (IR C, FX C) → виртуальный кабель
```

Каждый выход — отдельный `pw-record` монитора sink + свой `fft_stream` +
`pw-play --target`. Это не summing-шина: устройства играют параллельно; если
два выхода смотрят в одно устройство, PipeWire их суммирует.

## Конфиг

`~/.config/gpu-reverb/outputs.json`:

```json
{
  "outputs": [
    {
      "name": "Speakers",
      "target": "alsa_output.pci-0000_00_1b.0.analog-stereo",
      "ir": "medium_room.wav",
      "mix": 0.35, "gain": 0.8, "lowcut": 80, "highcut": 0,
      "width": 1.0, "delay": 0, "feedback": 0,
      "drive": 0, "ring": 0, "tremolo": 0,
      "enabled": true
    },
    {
      "name": "Headphones",
      "target": "alsa_output.usb-headset.analog-stereo",
      "ir": "small_room.wav",
      "mix": 0.2, "gain": 0.7, "lowcut": 100,
      "enabled": true
    }
  ]
}
```

`target` — `node.name` устройства из `wpctl status` (не «GPU Reverb»!).
`ir` — имя пресета или абсолютный путь. `enabled` выключает шину без удаления.

## CLI

```bash
gpu-reverb-multi status
gpu-reverb-multi start
gpu-reverb-multi stop
```

Или `python3 multibus.py ...`. `init` создаёт дефолтный конфиг с текущим
системным выходом.

## GUI

Вкладка **«Выходы»**: JSON-редактор + **Применить**, **▶ Все выходы**,
**■ Выходы**. Кнопки основной панели Start/Stop управляют одиночным трактом;
мульти-выходы независимы. Не запускайте оба одновременно на одном устройстве
без необходимости — будет двойной звук.

## MCP

- `gpu_multi_status`
- `gpu_multi_start` / `gpu_multi_stop`
- `gpu_multi_config` (`action=get/set`, `json=...`)

## Важно

- «GPU Reverb» не должен быть системным выходом — иначе петля.
- Каждый выход захватывает монитор отдельно; на слабом CPU это N
  дополнительных обработок. GPU-свёртка быстрая, но `pw-record`/PipeWire
  тоже ест ресурсы.
- Задержка каждого выхода своя; устройства не синхронизируются между собой.
