"""Prepare a music stem with fixed loudness and mix it with the stream."""

import math
from pathlib import Path
import re
import subprocess

from runtime import RATE
from shorts import SAMPLES_PER_FRAME


MUSIC_PATH = 'media/background-music.wav'
TARGET_LUFS = -32.0
LOUDNESS_TOLERANCE = 0.2
MIX_PEAK_DB = -1.0


def music_request(spec):
    if spec is None:
        return None
    if not isinstance(spec, dict) or spec.keys() - {'file', 'in', 'out', 'loop'}:
        raise ValueError('Music expects file and optional in, out, and loop.')
    if not isinstance(spec.get('file'), str) or not Path(spec['file']).is_absolute():
        raise ValueError('Music requires an absolute path to the supplied track.')
    source = Path(spec['file']).resolve(strict=True)
    if not source.is_file():
        raise ValueError(f'Music file is not a regular file: {source}')
    start, end = spec.get('in', 0), spec.get('out')
    for time in [start] + ([end] if end is not None else []):
        if type(time) not in (int, float) or not math.isfinite(time) or time < 0:
            raise ValueError(f'Invalid music time: {time!r}')
    if end is not None and end <= start:
        raise ValueError('The music excerpt must end after it starts.')
    loop = spec.get('loop', False)
    if type(loop) is not bool:
        raise ValueError('Music loop must be true or false.')
    return source, start, end, loop


def audio_levels(tools, path, *, gain_db=0.0):
    filters = f'volume={gain_db}dB,' if gain_db else ''
    result = subprocess.run(
        [tools.ffmpeg, '-hide_banner', '-nostats', '-nostdin', '-i', str(path), '-map', '0:a:0',
         '-af', filters + 'ebur128=peak=true:framelog=verbose', '-f', 'null', '-'],
        capture_output=True, check=True,
    )
    summary = result.stderr.decode('utf-8', errors='replace').rsplit('Summary:', 1)[-1]
    loudness = re.search(r'\bI:\s+(-?\d+(?:\.\d+)?)\s+LUFS', summary)
    peak = re.search(r'\bPeak:\s+(-?\d+(?:\.\d+)?|-inf)\s+dBFS', summary)
    if not loudness or not peak:
        raise ValueError(f'Could not measure music loudness and true peak in {path.name}.')
    return float(loudness[1]), float(peak[1])


def prepare_music(tools, request, frames, folder, scratch, *, manifest=None):
    source, start, end, loop = request
    total = frames * SAMPLES_PER_FRAME
    limit = total if end is None else min(total, round((end - start) * RATE))
    excerpt = scratch / 'music-excerpt.pcm'
    tools.encode('-ss', f'{start:.9f}', '-i', source, '-map', '0:a:0',
                 '-af', f'aresample={RATE},atrim=end_sample={limit}', '-ac', 2, '-ar', RATE,
                 '-c:a', 'pcm_f32le', '-f', 'f32le', excerpt)
    available = excerpt.stat().st_size // 8
    if available < SAMPLES_PER_FRAME:
        raise ValueError(f'No playable music at the chosen time in {source.name}.')

    loops = loop and available < total
    play_frames = frames if loops else min(frames, available // SAMPLES_PER_FRAME)
    play_samples = play_frames * SAMPLES_PER_FRAME
    filters = [f'aloop=loop=-1:size={available}'] if loops else []
    filters.append(f'atrim=end_sample={play_samples}')
    if play_frames < frames:
        fade = min(round(RATE * .3), play_samples // 3)
        filters.append(f'afade=t=out:ss={play_samples - fade}:ns={fade}')
    shaped = scratch / 'music-timed.wav'
    tools.encode('-f', 'f32le', '-ar', RATE, '-ch_layout', 'stereo', '-i', excerpt,
                 '-af', ','.join(filters), '-c:a', 'pcm_f32le', shaped)
    measured, peak = audio_levels(tools, shaped)
    if not math.isfinite(peak):
        raise ValueError(f'The chosen music excerpt is silent: {source.name}.')
    if measured <= -70:
        # Lift the measurement for tracks below the absolute loudness gate.
        boost = max(0.0, -18 - peak)
        raised = audio_levels(tools, shaped, gain_db=boost)[0] if boost else measured
        if raised <= -70:
            raise ValueError(f'Choose a sustained, measurable music excerpt in {source.name}.')
        measured = raised - boost

    gain = TARGET_LUFS - measured
    output = folder / MUSIC_PATH
    for _ in range(3):
        if peak + gain > MIX_PEAK_DB - .2:
            raise ValueError(f'Choose a music excerpt with lower peaks at {TARGET_LUFS:g} LUFS: {source.name}.')
        tools.encode('-i', shaped, '-af', f'volume={gain}dB', '-c:a', 'pcm_s16le', output)
        level, true_peak = audio_levels(tools, output)
        if abs(level - TARGET_LUFS) <= LOUDNESS_TOLERANCE + 1e-6:
            from stream_core.assets import share_wave
            ref = share_wave(folder, folder, manifest, MUSIC_PATH, 'music') if manifest is not None else MUSIC_PATH
            return {'path': ref, 'label': source.stem, 'in': 0, 'out': play_frames, 'at': 0,
                    'lufs': level, 'gain_db_applied': gain, 'true_peak_db': true_peak, 'looped': loops}
        gain += TARGET_LUFS - level
    raise ValueError(f'Could not reach {TARGET_LUFS:g} LUFS for the chosen excerpt in {source.name}.')


def mix_audio(tools, dry, music, gain_db, output, *, codec='pcm_s16le'):
    tools.encode('-i', dry, '-i', music,
                 '-filter_complex', f'[1:a]volume={gain_db}dB[stem];'
                 '[0:a][stem]amix=inputs=2:duration=first:normalize=0',
                 '-c:a', codec, output)


def headroom_gain(tools, dry, music, peak_db, scratch, *, gain_db=0):
    from stream_core.gain import mix_adjustments
    provisional = scratch / 'mix-peak-check.wav'
    def measure(base,cues):
        if not cues:
            return audio_levels(tools,base)[1]
        mix_audio(tools,base,music,cues[0]['gain_db'],provisional,codec='pcm_f32le')
        return audio_levels(tools,provisional)[1]
    result=mix_adjustments(dry,[dict(gain_db=gain_db)],target_db=MIX_PEAK_DB,measure=measure)
    return result['additions'][0]['gain_db']
