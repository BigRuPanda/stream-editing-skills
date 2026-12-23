"""Exercise both standalone verifiers without ASR, the Premiere queue or a run."""
import json
import subprocess
import sys

import numpy as np

from media_fixture import CFG, K, MediaFixture
from probes import command, S, L


RATE = 48000


def tone(samples, frequency=410, level=8000):
    t = np.arange(samples) / RATE
    return (level * np.sin(2 * np.pi * t[:, None] * np.array([frequency, frequency + 30]))).astype('<i2')


def pieces(data, size):
    for start in range(0, len(data), size):
        yield data[start:start + size]


class MixTest(MediaFixture):
    def compare(self, ref, actual):
        from stream_core.mix_check import compare_mix
        return compare_mix(pieces(ref.tobytes(), 7003), pieces(actual, 3259), len(ref))

    def test_dropout_between_cuts(self):
        ref = tone(672000)
        self.assertIsNone(self.compare(ref, ref.tobytes()))
        muted = ref.copy()
        muted[3 * RATE:4 * RATE] = 0
        with self.assertRaisesRegex(ValueError, '3[.]0'):
            self.compare(ref, muted.tobytes())

    def test_music_only(self):
        music = tone(RATE)
        voice = tone(RATE, 650, 3100)
        effect = np.zeros_like(music)
        effect[9550:11600, 1] = tone(2050, 1300, 3000)[:, 1]
        ref = music + voice + effect
        for label, bad in [('music alone', music), ('effect missing', music + voice),
                           ('wrong track', tone(RATE, 510)), ('shift', np.roll(ref, 800, axis=0)),
                           ('gain', (ref * .75).astype('<i2'))]:
            with self.subTest(label=label), self.assertRaises(ValueError):
                self.compare(ref, bad.tobytes())

    def test_sustained_level_above_speech_band(self):
        ref = tone(RATE, 6000)
        with self.assertRaisesRegex(ValueError, 'level'):
            self.compare(ref, (ref * .75).astype('<i2').tobytes())

    def test_codec_ringing_requires_exact_reproduction(self):
        from stream_core.mix_check import check_delivery
        ref = tone(2 * RATE + 24, 410, 31100)[24:]
        ref[RATE:] = 0
        master = self.root / 'master.pcm'
        master.write_bytes(ref.tobytes())
        inputs = ['-f', 's16le', '-ar', str(RATE), '-ac', '2', '-i', master]
        encoded = self.root / 'mix.m4a'
        ff = [CFG['ffmpeg'], '-v', 'error']
        subprocess.run([*ff, *inputs, '-c:a', 'aac', '-b:a', '192k', encoded], check=True)
        self.assertIsNone(check_delivery(CFG['ffmpeg'], encoded, inputs, len(ref), '192k'))
        # A genuine edit mismatch elsewhere must never be waived with the transient.
        ref[68000:71000] = tone(3000)
        master.write_bytes(ref.tobytes())
        with self.assertRaisesRegex(ValueError, 'mix differs'):
            check_delivery(CFG['ffmpeg'], encoded, inputs, len(ref), '192k')

    def test_one_channel_drop_at_each_boundary(self):
        ref = tone(2 * RATE + 713)
        for start in [0, RATE - 490, len(ref) - 960]:
            bad = ref.copy()
            bad[start:start + 960, 1] = 0
            with self.subTest(start=start), self.assertRaises(ValueError):
                self.compare(ref, bad.tobytes())

    def test_first_mismatch_stops_streaming(self):
        from stream_core.mix_check import compare_mix

        def stream():
            yield tone(RATE).tobytes()
            self.fail('The whole episode was read after the first bad block')

        with self.assertRaisesRegex(ValueError, '0[.]000000'):
            compare_mix(stream(), [bytes(RATE * 4)], 2 * RATE)

    def test_exact_coverage_including_silence(self):
        ref = np.zeros((RATE + 37, 2), dtype='<i2')
        self.assertIsNone(self.compare(ref, ref.tobytes()))
        for bad in (ref.tobytes()[:-4], ref.tobytes()[:-1], ref.tobytes() + bytes(4),
                    tone(len(ref)).tobytes()):
            with self.assertRaises(ValueError):
                self.compare(ref, bad)
        from stream_core.mix_check import compare_mix
        with self.assertRaises(ValueError):
            compare_mix([ref.tobytes()[:-4]], [ref.tobytes()], len(ref))

    def test_normal_aac_with_hard_edges_and_silence(self):
        ref = tone(672000)
        ref[155377:252000] = 0
        encoded = self.root / 'mix.m4a'
        ff = [CFG['ffmpeg'], '-v', 'error']
        subprocess.run([*ff, '-f', 's16le', '-ar', str(RATE), '-ac', '2', '-i', '-',
                        '-c:a', 'aac', '-b:a', '192k', encoded], input=ref.tobytes(), check=True)
        decoded = subprocess.check_output([*ff, '-i', encoded, '-f', 's16le', '-'])
        self.assertIsNone(self.compare(ref, decoded))


class StandaloneTest(MediaFixture):
    def setUp(self):
        super().setUp()
        self.source = self.root / 'test.mp4'
        self.bundle = self.root / 'bundle'
        self.movie = self.bundle / 'sample.mp4'
        self.ff = [CFG['ffmpeg'], '-v', 'error']
        command(*self.ff, '-f', 'lavfi', '-i', 'color=s=128x72:r=60:d=2',
                '-f', 'lavfi', '-i', 'sine=frequency=370:r=48000:d=2',
                '-c:v', 'libx264', '-c:a', 'aac', '-ac', 2, self.source)

    def verify_drop(self, cli):
        command(*cli, 'verify', self.bundle)
        muted = self.root / 'muted.mp4'
        command(*self.ff, '-i', self.movie, '-c:v', 'copy', '-af',
                "volume=0:enable='between(t,0.22,0.35)'", '-c:a', 'aac', '-b:a', '192k', muted)
        muted.replace(self.movie)
        for options in ([], ['--force-decode']):
            with self.subTest(options=options), self.assertRaisesRegex(RuntimeError, 'mix differs'):
                command(*cli, 'verify', self.bundle, *options)

    def test_long_without_wav_or_transitions(self):
        cli = [sys.executable, '-B', L / 'stream_edit.py', '--ffmpeg', CFG['ffmpeg'], '--ffprobe', CFG['ffprobe']]
        plan = self.root / 'plan.json'
        episode = dict(id='sample', title='Sample', keep=[{'in': 0, 'out': 1.15, 'kind': 'game'}],
                       chapters=[dict(source=0, title='Sample')], titles=['First', 'Second', 'Third'],
                       description='Testing the full mix.', tags=['test'])
        plan.write_text(json.dumps(dict(watch=[], episodes=[episode])), encoding='utf-8')
        command(*cli, 'prepare', self.source, plan, self.bundle)
        timeline = json.loads((self.bundle / 'timeline.json').read_text(encoding='utf-8'))
        self.assertNotIn('path', timeline['audio'])
        command(*cli, 'deliver', self.bundle, '--encoder', 'cpu')
        self.verify_drop(cli)

    def test_multiple_output_streams(self):
        cli = [sys.executable, '-B', L / 'stream_edit.py', '--ffmpeg', CFG['ffmpeg'], '--ffprobe', CFG['ffprobe']]
        episode = dict(id='sample', title='Sample', keep=[{'in': 0, 'out': 2, 'kind': 'game'}],
                       chapters=[dict(source=0, title='Sample')], titles=['First', 'Second', 'Third'],
                       description='Testing stream count.', tags=['test'])
        plan = self.root / 'plan.json'
        plan.write_text(json.dumps(dict(watch=[], episodes=[episode])), encoding='utf-8')
        command(*cli, 'prepare', self.source, plan, self.bundle)
        for kind, extra in [('audio', ['-map', '1:a', '-disposition:a:0', '0', '-disposition:a:1', 'default']),
                            ('video', ['-map', '0:v'])]:
            export = self.movie
            command(*self.ff, '-y', '-i', self.source, '-f', 'lavfi', '-i', 'anullsrc=r=48000:cl=stereo:d=2',
                    '-map', '0:v', '-map', '0:a', *extra, '-c:v', 'copy', '-c:a', 'aac', export)
            if kind == 'audio':
                # Exercise the independent PCM verifier with a matching first track.
                with self.assertRaisesRegex(RuntimeError, 'short delivered PCM'):
                    command(sys.executable, '-B', '-c', """
import sys, subprocess
sys.path.insert(0, sys.argv[1])
from stream_core.mix_check import check_delivery
ffmpeg, movie = sys.argv[2:]
inputs = ['-i', movie, '-map', '0:a:0']
pcm = subprocess.check_output([ffmpeg, '-v', 'error', *inputs, '-f', 's16le', '-'])
check_delivery(ffmpeg, movie, inputs, len(pcm)//4, '256k')
""", K, CFG['ffmpeg'], export)
            with self.subTest(kind=kind), self.assertRaisesRegex(RuntimeError, 'one video.*one audio'):
                command(*cli, 'verify', self.bundle)

    def test_short_without_mutes(self):
        # Build a real small package on the same path as the decode-receipt tests.
        command(sys.executable, '-B', '-c', """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from rendering import build_package
from shorts import Runtime, map_audio, normalize, source_details

source, folder = map(Path, sys.argv[2:])
folder.mkdir()
runtime = Runtime(None)
recipe = dict(id='sample', title='Sample', description='Sample',
              cuts=[{'in': 0, 'out': 1.15, 'game': [0, 0, 72, 72], 'webcam': None}])
manifest = normalize(recipe, source_details(runtime, source, 0))
manifest['audio'] = map_audio([{'in': 0, 'out': 55200, 'at': 0}], manifest['groups'])
manifest['censors'] = []
build_package(runtime, source, manifest, recipe, 'Sample\\n', folder, folder.parent, 'cpu')
""", S, self.source, self.bundle)
        self.verify_drop([sys.executable, '-B', S / 'shorts.py'])
