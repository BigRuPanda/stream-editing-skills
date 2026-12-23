"""Prepare individual sound effects and place them on the edited audio clock."""

import math
from pathlib import Path
import wave

from runtime import RATE
from shorts import SAMPLES_PER_FRAME, frame_at


def prepare_sfx(tools, effects, frames, folder, *, manifest=None):
    if not isinstance(effects, list):
        raise ValueError('Sound effects must be a list.')
    requests = []
    for spec in effects:
        if not isinstance(spec, dict) or set(spec) - {'file', 'at', 'in', 'duration', 'gain_db'} or 'at' not in spec:
            raise ValueError('Use file, at, and optional in, duration and gain_db for sound effects.')
        file = spec.get('file')
        if not isinstance(file, str) or not Path(file).is_absolute():
            raise ValueError('A sound effect needs an absolute path to the supplied audio file.')
        path = Path(file).resolve(strict=True)
        if not path.is_file():
            raise ValueError(f'Sound effect is not an audio file: {path}')
        at = frame_at(spec['at'])
        first = frame_at(spec.get('in', 0))
        duration = min(frames - at, frame_at(spec['duration'])) if 'duration' in spec else frames - at
        gain = spec.get('gain_db', -12)
        if not 0 <= at < frames or duration <= 0:
            raise ValueError('A sound effect needs a positive length inside the short.')
        if type(gain) not in (int, float) or not math.isfinite(gain) or not -80 <= gain <= 0:
            raise ValueError('Sound effect gain_db must be between -80 and 0.')
        requests.append((at, first, duration, gain, path))

    cues, ends = [], []
    for index, (at, first, length, gain, path) in enumerate(sorted(requests, key=lambda row: row[0]), 1):
        media = f'media/sfx-{index:02d}.wav'
        origin = first * SAMPLES_PER_FRAME
        tools.encode('-i', path, '-map', '0:a:0', '-af',
                     f'aresample={RATE},atrim=start_sample={origin}:end_sample={origin + length * SAMPLES_PER_FRAME}',
                     '-ac', 2, '-ar', RATE, '-c:a', 'pcm_s16le', folder / media)
        with wave.open(str(folder / media), 'rb') as file:
            length = min(length, file.getnframes() // SAMPLES_PER_FRAME)
        if length == 0:
            raise ValueError(f'No playable sound at the chosen time in {path.name}.')
        lane = next((i for i, end in enumerate(ends) if end <= at), len(ends))
        if lane == len(ends):
            ends.append(at + length)
        else:
            ends[lane] = at + length
        if manifest is not None:
            from stream_core.assets import share_wave
            media = share_wave(folder, folder, manifest, media, 'effects')
        cues.append({'in': 0, 'out': length, 'at': at, 'path': media, 'gain_db': gain,
                     'lane': lane, 'label': path.stem})
    return cues


def mix_effects(tools, base, effects, folder, output, *, gain_db=0, codec='pcm_s16le'):
    inputs = ['-i', base]
    filters, labels = [], ['[0:a]']
    for index, cue in enumerate(effects, 1):
        inputs.extend(('-i', folder / cue['path']))
        label = f'[s{index}]'
        filters.append(f'[{index}:a]atrim=end_sample={cue["out"] * SAMPLES_PER_FRAME},'
                       f'volume={cue["gain_db"]}dB,adelay={cue["at"] * SAMPLES_PER_FRAME}S:all=1{label}')
        labels.append(label)
    filters.append(f'{"".join(labels)}amix=inputs={len(labels)}:duration=first:normalize=0,volume={gain_db}dB')
    tools.encode(*inputs, '-filter_complex', ';'.join(filters), '-ar', RATE, '-ac', 2, '-c:a', codec, output)
