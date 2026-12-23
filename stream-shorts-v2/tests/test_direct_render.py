from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
import wave

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'stream-core/tests'), str(ROOT / 'stream-shorts-v2/scripts')]
from media_fixture import CONFIG, MediaFixture
import rendering
import shorts
from runtime import Runtime, read_json
from stream_core.run import initialize


class DirectRender(MediaFixture):
    def setUp(self):
        super().setUp()
        env = patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        for key in ('STREAM_V2_PROBE_DIRECT', 'STREAM_V2_PROBE_FULL_SOURCE', 'STREAM_V2_PROBE_PTS'):
            os.environ.pop(key, None)
        self.runtime = Runtime(CONFIG)
        self.source = self.root / 'Номера кадров.mp4'
        # Constant luma encodes the frame rank, including at the last exclusive out.
        self.runtime.tools.encode('-f', 'lavfi', '-i', 'nullsrc=s=128x72:r=60:d=2,geq=lum=16+N:cb=128:cr=128',
                                  '-f', 'lavfi', '-i', 'sine=r=48000:d=2', '-c:v', 'libx264', '-qp', 0,
                                  '-c:a', 'aac', '-ac', 2, self.source)
        self.run = initialize(self.root / 'run', self.source, CONFIG, 'shorts', 'edit', 0)
        self.assertEqual(self.run['editing_route'], 'original')
        self.versions = self.root / 'out/demo'
        self.versions.mkdir(parents=True)
        self.recipe = dict(id='demo', title='Demo', description='Demo', cuts=[
            {'in': a/60, 'out': b/60, 'game': [0, 0, 72, 72], 'webcam': None}
            for a, b in [(3, 7), (7, 13), (114, 120)]])
        self.manifest = shorts.normalize(self.recipe, shorts.source_details(self.runtime, self.source, 0))
        self.manifest.update(audio=list(rendering.full_audio_spans(self.manifest)), censors=[])
        rendering.prepare_project_source(self.runtime, self.source, self.manifest,
                                         self.versions.parent, self.root, self.run)

    def build(self, previous=None, saved=None):
        return shorts.verified_package(self.runtime, self.source, self.manifest, self.recipe, 'Demo\n',
                                       self.versions, self.root, 'cpu', run=self.run,
                                       previous=previous, saved=saved or {})

    def ffmpeg(self, *args):
        return subprocess.check_output([self.runtime.tools.ffmpeg, '-v', 'error', *map(str, args), '-'])

    def test_no_intermediate(self):
        del self.manifest['project_source']
        tools = self.runtime.tools
        with patch.object(tools, 'encode', wraps=tools.encode) as encode, self.build() as (stage, inputs):
            movie = stage / 'demo.mp4'
            manifest = read_json(stage / 'timeline.json')
            self.assertTrue(rendering.direct_eligible(manifest))
            self.assertFalse(list((stage / 'media').glob('source-*')))
            calls = [c.args for c in encode.call_args_list if '-c:v' in c.args]
            self.assertEqual(sum(call[-1] != movie for call in calls), 0)
            self.assertEqual(len(calls), 1)
            args = calls[0][:calls[0].index('-map')]
            raw = self.ffmpeg(*args, '-map', '[output]', '-r', 60, '-frames:v', 16, '-f', 'framemd5')
            reference = self.ffmpeg('-i', self.source, '-i', self.root/'direct'/'transparent.png', '-an', '-filter_complex',
                "[0:v]select='between(n,3,12)+between(n,114,119)',setpts=N/60/TB,format=yuv444p,"
                "crop=72:72:0:0,scale=1080:1080:flags=lanczos,pad=1080:1920:0:0:color=#121419[base];"
                "[base][1:v]overlay=0:0:eof_action=repeat:format=yuv420",
                '-r', 60, '-f', 'framemd5')
            def hashes(data):
                return [line.split(b',')[-1] for line in data.splitlines() if not line.startswith(b'#')]
            decoded = self.ffmpeg('-i', movie, '-vf', 'crop=2:2:100:100,extractplanes=y', '-f', 'rawvideo')
            frame_ids = [value - 16 for value in decoded[::4]]
            self.assertEqual(frame_ids, [*range(3, 13), *range(114, 120)])
            self.assertEqual(hashes(raw), hashes(reference))
            source_pcm = tools.read_pcm(self.source, 0, 120*800)
            with TemporaryDirectory() as fresh:
                new_master = rendering.master_audio(self.runtime, stage, Path(fresh), manifest)
                with wave.open(str(new_master)) as handle:
                    self.assertEqual(handle.readframes(16000), source_pcm[3*3200:13*3200]+source_pcm[114*3200:])
                rendering.verify_audio_sync(self.runtime, stage, movie, manifest, Path(fresh))
            rendering.record_revision(movie, inputs)
            previous = self.versions / 'v001'
            self.assertTrue(rendering.relocate(stage, previous, 'demo'))

        self.recipe['title'] = self.manifest['title'] = 'New title'
        saved = rendering.previous_revision(previous, 'demo')
        with patch.object(tools, 'encode', wraps=tools.encode) as encode, self.build(previous, saved) as (stage, new):
            self.assertEqual(new, inputs)
            self.assertEqual((stage/'demo.mp4').read_bytes(), (previous/'demo.mp4').read_bytes())
            self.assertFalse(any('-c:v' in c.args or '-c:a' in c.args for c in encode.call_args_list))

    def test_unsupported_effect(self):
        del self.manifest['project_source']
        self.manifest['cuts'][0]['hold'] = 4
        with self.build() as (stage, _):
            manifest = read_json(stage / 'timeline.json')
            self.assertFalse(rendering.direct_eligible(manifest))
            self.assertFalse(list((stage / 'media').glob('source-*')))
            self.assertTrue((stage / manifest['cuts'][0]['hold_path']).is_file())
            self.assertEqual(rendering.project_source(manifest), (self.source, None))
            rendering.verify_project(stage, manifest)

    def test_vfr_30_original_is_one_master_without_direct_render(self):
        self.source = self.media(30, variable=True)
        self.run = initialize(self.root / 'variable', self.source, CONFIG, 'shorts', 'edit', 0)
        self.assertEqual(self.run['editing_route'], 'original')
        self.assertEqual(Path(self.run['analysis_source']), self.source)
        self.run.update(pts_digest=None, analysis_pts_digest=None)
        self.manifest = shorts.normalize(self.recipe, shorts.source_details(self.runtime, self.source, 0))
        self.manifest.update(audio=list(rendering.full_audio_spans(self.manifest)), censors=[])
        with self.build() as (stage, _):
            manifest = read_json(stage / 'timeline.json')
            self.assertFalse(rendering.direct_eligible(manifest))
            self.assertEqual(rendering.project_source(manifest), (self.source, None))
            self.assertEqual(manifest['project_source']['frames'], 480)
            self.assertNotIn('clock', manifest['project_source'])
            self.assertEqual([spec['in'] for _, _, spec, *_ in rendering.picture_edits(manifest)], [3, 7, 114])
            self.assertFalse(list((stage / 'media').glob('source-*')))
            with TemporaryDirectory() as fresh:
                rendering.verify(self.runtime, stage, decode=True, scratch=Path(fresh))

    def test_no_run_keeps_original(self):
        del self.manifest['project_source']
        self.manifest['direct_clock'] = {'pts_digest': 'stale'}
        self.run = None
        with self.build() as (stage, _):
            manifest = read_json(stage / 'timeline.json')
            self.assertEqual(rendering.project_source(manifest), (self.source, None))
            self.assertFalse(rendering.direct_eligible(manifest))
            self.assertFalse(list((stage / 'media').glob('source-*')))
            rendering.verify_project(stage, manifest)

    def test_sample_mute_and_uncensored_reference_survive_fresh_verify(self):
        first, last = self.manifest['audio']
        a, b = 2001, 5678
        start, end = first['in'] + a, first['in'] + b
        self.manifest['audio'] = [{**first, 'out': start}, {**first, 'in': end, 'at': b}, last]
        self.manifest['censors'] = [{'id': 'test', 'mode': 'mute', 'at': a, 'end': b,
                                    'in': start, 'out': end, 'word_in': start, 'word_out': end}]
        with self.build() as (stage, _), TemporaryDirectory() as fresh:
            self.assertTrue(rendering.direct_eligible(read_json(stage/'timeline.json')))
            with patch.dict(os.environ, STREAM_V2_PROBE_DIRECT='0', STREAM_V2_PROBE_FULL_SOURCE='0'):
                rendering.verify(self.runtime, stage, decode=True, scratch=Path(fresh))
            with wave.open(str(Path(fresh)/'uncensored.wav')) as handle:
                plain = handle.readframes(16000)
            self.assertTrue(any(plain[a*4:b*4]))
            with wave.open(str(Path(fresh)/'source-montage.wav')) as handle:
                self.assertEqual(handle.readframes(16000), plain[:a*4] + bytes((b-a)*4) + plain[b*4:])

    def test_rebuild_after_failed_check(self):
        verify = rendering.verify
        attempts = []
        initial = deepcopy(self.manifest)

        def check(runtime, stage, **kw):
            manifest = read_json(stage / 'timeline.json')
            attempts.append(rendering.direct_eligible(manifest))
            if len(attempts) == 1:
                (stage/'discard').touch()
                raise ValueError('rejected direct output')
            verify(runtime, stage, **kw)
        log = StringIO()
        with redirect_stdout(log), patch.object(rendering, 'verify', side_effect=check), self.build() as (stage, inputs):
            self.assertEqual(attempts, [True, False])
            self.assertIn('rejected direct output', log.getvalue())
            self.assertFalse((stage/'discard').exists())
            self.assertEqual(rendering.project_source(read_json(stage/'timeline.json')), (self.source, None))
            expected = rendering.revision_inputs(self.source, initial, self.recipe, None, 'cpu',
                                                 ffmpeg=self.runtime.tools.ffmpeg)
            self.assertEqual(inputs, expected)
            rendering.record_revision(stage/'demo.mp4', inputs)
            previous = self.versions / 'v001'
            self.assertTrue(rendering.relocate(stage, previous, 'demo'))

        self.manifest = initial
        self.recipe['title'] = self.manifest['title'] = 'Title after fallback'
        saved = rendering.previous_revision(previous, 'demo')
        tools = self.runtime.tools
        with patch.object(tools, 'encode', wraps=tools.encode) as encode, self.build(previous, saved) as (stage, new):
            self.assertFalse(any('-c:v' in c.args or '-c:a' in c.args for c in encode.call_args_list))
            self.assertEqual(new, inputs)
            self.assertEqual((stage/'demo.mp4').read_bytes(), (previous/'demo.mp4').read_bytes())
            self.assertEqual(read_json(stage/'timeline.json')['title'], self.recipe['title'])

    def test_requires_matching_run_clock(self):
        for changed in [None, dict(self.run, analysis_pts_kind='gap'), dict(self.run, analysis_video_origin='1/60'),
                        dict(self.run, analysis_track=2), dict(self.run, packet_count=119), dict(self.run, fps='30'),
                        dict(self.run, analysis_trial_import=True), dict(self.run, mode='search'),
                        dict(self.run, format='highlights'), dict(self.run, analysis_pts_kind='rounded')]:
            self.assertIsNone(rendering.direct_clock(self.manifest, changed))
        with patch.dict(os.environ, STREAM_V2_PROBE_FULL_SOURCE='0'):
            self.assertIsNone(rendering.direct_clock(self.manifest, self.run))
        with patch.dict(os.environ, STREAM_V2_PROBE_DIRECT='0'):
            self.assertIsNone(rendering.direct_clock(self.manifest, self.run))
        clock = rendering.direct_clock(self.manifest, self.run)
        candidate = dict(self.manifest, direct_clock=clock)
        self.assertTrue(rendering.direct_eligible(candidate))
        self.assertFalse(rendering.direct_eligible(dict(candidate, privacy=[{}])))
        self.assertFalse(rendering.direct_eligible(dict(candidate, direct_clock=dict(clock, analysis_audio_origin='1/2'))))
