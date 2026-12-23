# Локальное распознавание

## До первого распознавания

[Инициализируй отдельный каталог анализа R](../../stream-core/README.md#один-запуск) для `shorts`.

## Первый проход

Для редакторской расшифровки, склеек и подсветки слов используй GigaAM v4 RNN-T. Сделай один проход по всему исходнику или заданному отрывку. Сохраняй абсолютные таймкоды одного исходника и одной звуковой дорожки.

```powershell
$skillDir = '<каталог stream-shorts-v2>'
$config = Join-Path $skillDir 'scripts/asr-local.json'
$runtime = Get-Content -Raw -LiteralPath $config | ConvertFrom-Json
$asr = Join-Path $skillDir 'scripts/transcribe.py'
& $runtime.python -B $asr $inputVideo "$run/gigaam.json" --runtime-config $config --engine gigaam --device cuda --audio-track 0
```

Номер дорожки считается с нуля. Для заданного диапазона передай GigaAM `--start` и `--duration`. В спорном месте сделай короткий проход со сдвигом рамки через `--shift-windows` и прослушай окно. Для [штатного запуска](../../stream-core/README.md#выбор-материалов) используй `analyze`. В одном вызове `render` общий экземпляр GigaAM распознаёт оставленный звук и проверяет глушение для каждого клипа. Расшифровка даёт тайминги подсветки и кандидатов для [проверки мата и глушения](censorship.md). В новом вызове модель загружается при первой проверке речи.

Перед первым запуском подготовь [локальную среду](../../stream-core/references/setup.md). Передавай тот же `--runtime-config` в отдельные команды распознавания и в сборщик.

## Разбиение по спикерам

Передай JSON первого прохода GigaAM в [диаризацию](diarization.md).

## Паузы и сдвиг окна

Проверь паузы через [`review-audio`](../../stream-core/references/speech.md#паузы-и-сдвиг-окна) на сетке шортса.
