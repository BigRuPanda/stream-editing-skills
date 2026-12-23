# Локальная настройка

Установи пять каталогов рядом в стандартный каталог скиллов Codex. Сохрани структуру файлов внутри каталогов. Рабочие `scripts/asr-local.json` относятся к компьютеру пользователя.

Перед первым монтажом найди Python 3.10 или новее, FFmpeg и FFprobe. Если конфигурация уже работает, используй её. При отсутствии пакетов создай виртуальную среду и установи в её Python:

```powershell
& $python -m pip install Pillow numpy "onnx-asr[cpu,hub]"
```

Используй совместимый CUDA Runtime только при его наличии. В одной среде достаточно одного пакета ONNX Runtime. Для обложек проверь Node.js и `@napi-rs/canvas` по [инструкции обложек](../../stream-highlights-with-thumbnails-v2/references/thumbnails.md#сборка-и-проверка).

Загрузи веса GigaAM V4 RNN-T в локальный кэш через [Hugging Face](https://huggingface.co/istupakov/gigaam-v4-onnx/tree/main). Запроси `config.json` и `v4_rnnt_*` без вариантов квантования. Для загрузки подставь новый локальный каталог модели вместо `$model`.

```powershell
& $python -c "from huggingface_hub import snapshot_download; import sys; snapshot_download('istupakov/gigaam-v4-onnx', local_dir=sys.argv[1], allow_patterns=['config.json','v4_rnnt_encoder.onnx','v4_rnnt_decoder.onnx','v4_rnnt_joint.onnx','v4_rnnt_vocab.txt'])" $model
& $python -B "$core/setup_runtime.py" --model-dir $model
```

Здесь `$core` — каталог установленного `stream-core`. Если FFmpeg или FFprobe лежат вне PATH, передай `--ffmpeg` и `--ffprobe` с полными путями. Скрипт создаёт только недостающие конфиги. Для разных сред укажи пути в отдельных конфигах на основе соседних `asr-local.example.json`.

Проверь, что обе команды распознавания запускаются с выбранным Python. Для первого прогона без готовой CUDA используй CPU и [штатный порядок выбора устройства](../../stream-highlights-v2/references/asr.md#переход-на-cpu). Опциональную диаризацию настрой по [инструкции](diarization.md#запуск). Если она недоступна, используй штатный маршрут с неизвестными ролями. При отсутствии конкретной зависимости или разрешения сообщи, что требуется для продолжения.
