"""Local media, transcription and censorship for Shorts 2.0."""

from contextlib import contextmanager
import json
from pathlib import Path
import subprocess
import sys

import _stream_core
from asr_worker import AsrWorker
import media_export


RATE = 48000


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


class Runtime:
    def __init__(self, config):
        self.scripts = Path(__file__).resolve().parent
        from stream_core.config import resolve_config
        self.config_path = resolve_config(config, self.scripts)
        if not self.config_path.is_file():
            raise ValueError(f'Missing Shorts 2.0 runtime configuration: {self.config_path}')
        self.config = read_json(self.config_path)
        self.media = media_export
        self.tools = self.media.MediaTools(self.config['ffmpeg'], self.config['ffprobe'])
        self._asr_worker = None

    @contextmanager
    def asr_batch(self):
        if self._asr_worker is not None:
            yield self._asr_worker
            return
        worker = AsrWorker(self.config.get('python', sys.executable), self.config_path)
        self._asr_worker = worker
        try:
            yield worker
        finally:
            self._asr_worker = None
            worker.close()

    def transcribe(self, source, target, device='auto', *, track=0, start=None, duration=None, keep=None):
        devices = ('cuda', 'cpu') if device == 'auto' else (device,)
        with self.asr_batch() as worker:
            for selected in devices:
                try:
                    worker.call('transcribe', selected, source=source, target=target, track=track,
                                start=0 if start is None else start, duration=duration, keep=keep)
                except RuntimeError as error:
                    from stream_core.device_fallback import cuda_failure
                    if device != 'auto' or selected == 'cpu' or not cuda_failure(error):
                        raise ValueError(f'GigaAM ({selected}): {error}') from error
                    print('GigaAM: CUDA unavailable; retrying on CPU.', file=sys.stderr, flush=True)
                else:
                    return selected

    def censor(self, source, track, source_frames, cuts, fps, recipe, scratch, device):
        with self.asr_batch() as worker:
            return self._censor(worker, source, track, source_frames, cuts, fps, recipe, scratch, device)

    def _censor(self, worker, source, track, source_frames, cuts, fps, recipe, scratch, device):
        from censor_audio import compile_mutes, retained_words, sample_at, source_audio_spans
        from censor_plan import censor_word, check_retained_candidates, load_censor_candidates

        keep = scratch / 'retained.json'
        write_json(keep, {'episodes': [{'id': 'short', 'keep': [
            {'in': cut['in'] / fps, 'out': cut['out'] / fps} for cut in cuts]}]})
        transcript = scratch / 'gigaam.json'
        chosen = self.transcribe(source, transcript, device, track=track, keep=keep)
        candidates_file = scratch / 'profanity.json'
        subprocess.run([self.config.get('python', sys.executable), str(self.scripts / 'find_profanity.py'),
                        str(transcript), '--output', str(candidates_file)], check=True, capture_output=True)
        candidates = read_json(candidates_file)['candidates']
        spans = source_audio_spans(cuts, fps)
        explicit = [censor_word(item) for item in recipe.get('censors', [])]
        if len({item['id'] for item in explicit}) != len(explicit) or any(
                item['id'].startswith('candidate-') for item in explicit):
            raise ValueError('Censor IDs must be unique and cannot start with candidate-.')
        exemptions = [(round(mark['in'] * RATE), round(mark['out'] * RATE)) for mark in recipe.get('censor_exemptions', [])]
        resolved = [(word['word_in'], word['word_out']) for word in explicit] + exemptions
        automatic = []
        for index, word in enumerate(candidates, 1):
            start, end = round(word['in'] * RATE), round(word['out'] * RATE)
            if any(2 * (min(end, b) - max(start, a)) >= min(end - start, b - a) for a, b in resolved):
                continue
            event = {'id': f'candidate-{index:04d}', 'word_in': start, 'word_out': end}
            if text := word.get('text') or word.get('word'):
                event['text'] = text
            automatic.append(event)
        words = retained_words(spans, explicit + automatic)
        if candidates or recipe.get('censor_exemptions'):
            check_retained_candidates(recipe, words, spans, load_censor_candidates([candidates_file], source) if candidates else [])
        if not words:
            return spans, []
        try:
            decisions = worker.call('review', chosen, source=source, track=track, source_samples=sample_at(source_frames, fps),
                                    words=words, transcript=transcript, episode_id=recipe['id'])
        except RuntimeError as error:
            raise ValueError(str(error)) from error
        compiled = compile_mutes(spans, words, decisions)
        return compiled.get('source_audio', spans), compiled.get('censors', [])

    def verify_censors(self, folder, output, unmuted, manifest):
        from censor_audio import merge_intervals, split_source_audio
        from verify_mute_audio import verify_mute_audio

        marks = []
        for event in manifest['censors']:
            # The unmuted verification mix starts at the beginning of the short.
            marks.append({**event, 'in': event['at'], 'out': event['end'],
                          'word_in': event['at'] - (event['in'] - event['word_in']),
                          'word_out': event['end'] + (event['word_out'] - event['out'])})
        fps, frames = manifest['fps'], manifest['frames']
        clip = {'in': 0, 'out': frames, 'at': 0}
        span = {'in': 0, 'out': frames * RATE // fps, 'at': 0}
        cuts = merge_intervals((event['at'], event['end']) for event in marks)
        audio = split_source_audio([span], cuts)
        music = manifest.get('music')
        gain = manifest.get('mix_gain_db', 0)
        overlays = [{**cue, 'kind': 'sfx', 'gain_db': cue['gain_db'] + gain} for cue in manifest.get('sfx', [])]
        if music:
            overlays.append({**music, 'kind': 'music', 'gain_db': music.get('mix_db',gain)})
        verify_mute_audio(self.tools, folder, output, {'fps': fps}, unmuted,
                          {'id': manifest['id'], 'clips': [clip], 'overlays': overlays, 'source_audio': audio,
                           'censors': marks, 'frames': frames})
