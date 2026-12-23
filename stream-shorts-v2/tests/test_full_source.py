import gzip
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'stream-core/tests'), str(ROOT / 'stream-shorts-v2/scripts')]
from media_fixture import CONFIG, MediaFixture
from runtime import Runtime
import shorts
import rendering
import premiere_project as pp


class FullSource(MediaFixture):
    def setUp(self):
        super().setUp()
        self.runtime = Runtime(CONFIG)
        self.output = self.root / 'Готовые & тест'
        self.source = self.media(60)

    def plan(self, slug, first, track=0):
        recipe = dict(id=slug, title='Тест', description='Тест', cuts=[
            dict({'in': start, 'out': start + 1}, game=[0, 0, 80, 80], webcam=[90, 0, 60, 40])
            for start in [first, 6]],
            insets=[{'in': first + .25, 'out': first + .75, 'crop': [10, 10, 40, 20]}],
            zooms=[{'in': first + .2, 'out': first + .5, 'layer': 'game'}])
        manifest = shorts.normalize(recipe, shorts.source_details(self.runtime, self.source, track))
        spans = list(rendering.full_audio_spans(manifest))
        # A non-frame-aligned mute and editable volume fades.
        original = spans[0]
        spans[0:1] = [{**original, 'out': original['in'] + 10001, 'fade_out': 300},
                      {**original, 'in': original['in'] + 20002, 'at': 20002, 'fade_in': 300}]
        manifest.update(audio=spans, editorial={'run_id': 'series'}, mix_gain_db=-3, sfx=[])
        folder = self.output / slug / '.building-1'
        (folder / 'media').mkdir(parents=True)
        for lane in range(2):
            effect = f'media/sfx-{lane}.wav'
            rendering.write_wave(folder / effect, bytes(48000 * 4))
            manifest['sfx'].append({'path': effect, 'in': 0, 'out': 15, 'at': 9,
                                    'gain_db': -4, 'label': 'Шум', 'lane': lane})
        rendering.prepare_graphics(self.runtime, manifest, folder)
        return folder, manifest

    def assemble(self, folder, manifest):
        slug = manifest['id']
        rendering.premiere(folder, manifest)
        rendering.verify_project(folder, manifest)
        from stream_core.package import seal, require_package
        name = f'{slug}.prproj'
        seal(folder, slug, {name: folder / name})
        target = folder.with_name('v001')
        self.assertTrue(rendering.relocate(folder, target, slug))
        require_package(target, slug, {name: target / name})
        rendering.verify_project(target, manifest)
        project = pp.py_premiere.parse(target / f'{slug}.prproj', preferences_path=pp.PREFERENCES).project
        return project, project.sequences[0]

    def test_extendable_clips(self):
        projects = []
        video_paths = set()
        for slug, first in [('one', 2), ('two', 4)]:
            folder, manifest = self.plan(slug, first)
            rendering.prepare_project_source(self.runtime, self.source, manifest, self.output, self.root)
            self.assertEqual(rendering.project_source(manifest), (self.source, None))
            project, sequence = self.assemble(folder, manifest)
            projects.append(project)
            document = project._document
            ticks = pp.frame_ticks(60)
            clips = [sequence.video_tracks[lane].clips[0] for lane in (1, 2, 3)]
            self.assertEqual(len({id(c._clip_element) for c in clips}), 3)
            self.assertEqual([c.in_point.ticks for c in clips], [first*ticks*60]*2 + [(first*60+15)*ticks])
            self.assertEqual([c.out_point.ticks for c in clips], [(first+1)*60*ticks]*2 + [(first*60+45)*ticks])
            self.assertEqual([c.start.ticks for c in clips], [0, 0, 15*ticks])
            for clip in clips:
                video_paths.add(Path(pp.clip_media(document, clip).findtext('FilePath')))
                master = document.resolve(clip._clip_element.find('Clip/Source'))
                self.assertEqual(int(master.findtext('OriginalDuration')), 8*pp.TICKS_PER_SECOND)
            self.assertEqual(len(sequence.audio_tracks), 3)
            audio, fx1, fx2 = sequence.audio_tracks
            self.assertEqual([len(t.clips) for t in (audio, fx1, fx2)], [3, 1, 1])
            unit = pp.TICKS_PER_SECOND // 48000
            self.assertEqual(audio.clips[0].end.ticks, 10001*unit)
            self.assertEqual(audio.clips[1].in_point.ticks, (first*48000 + 20002)*unit)
            pp.verify_volume(document, audio.clips[0], {'in': first*48000, 'out': first*48000 + 10001,
                                                         'fade_out': 300, 'gain_db': -3}, unit)
            self.assertIs(pp.clip_media(document, audio.clips[0]), pp.clip_media(document, clips[0]))
        self.assertEqual(video_paths, {self.source})
        self.assertEqual(len(projects), 2)

    def test_delayed_audio_uses_one_full_wave(self):
        tools = self.runtime.tools
        delayed = self.root / 'Сдвиг звука.mp4'
        tools.encode('-i', self.source, '-itsoffset', '0.25', '-f', 'lavfi', '-i', 'sine=d=7:r=48000',
                     '-map', '0:v', '-map', '1:a', '-c:v', 'copy', '-c:a', 'aac', delayed)
        self.source = delayed
        waves = set()
        with patch.object(tools, 'prepare_audio', wraps=tools.prepare_audio) as extract:
            for slug in ('one', 'two'):
                folder, manifest = self.plan(slug, 3)
                rendering.prepare_project_source(self.runtime, delayed, manifest, self.output, self.root)
                video, ref = rendering.project_source(manifest)
                self.assertEqual(video, delayed)
                wave = (folder / ref).resolve(strict=True)
                waves.add(wave)
                self.assertEqual(tools.audio_samples(wave), 8*48000)
                self.assertFalse(any(tools.read_pcm(wave, 0, 8000)))
                self.assertTrue(any(tools.read_pcm(wave, 1, 8000)))
                project, sequence = self.assemble(folder, manifest)
                sound = pp.clip_media(project._document, sequence.audio_tracks[0].clips[0])
                self.assertEqual(Path(sound.findtext('FilePath')), wave)
                self.assertIsNone(pp.clip_media(project._document, sequence.video_tracks[1].clips[0]).find('AudioStream'))
            self.assertEqual(extract.call_count, 1)
        self.assertEqual(len(waves), 1)

    def test_selected_track_and_guard_against_audio_shift(self):
        source = self.root / 'two audio tracks.mp4'
        tools = self.runtime.tools
        tools.encode('-i', self.source, '-f', 'lavfi', '-i', 'sine=d=8:r=48000',
                     '-map', '0:v', '-map', '0:a', '-map', '1:a', '-c:v', 'copy', '-c:a', 'aac', source)
        self.source = source
        folder, manifest = self.plan('second', 3, 1)
        ffmpeg = Path(tools.ffmpeg)
        with patch.dict(os.environ, PATH=str(ffmpeg.parent) + os.pathsep + os.environ['PATH']), \
                patch.object(tools, 'ffmpeg', ffmpeg.stem):
            rendering.prepare_project_source(self.runtime, source, manifest, self.output, self.root)
        video, ref = rendering.project_source(manifest)
        self.assertEqual(video, source)
        self.assertTrue(any(tools.read_pcm((folder / ref).resolve(), 1, 1000)))
        self.assertFalse(any(tools.read_pcm(source, 1, 1000)))
        rendering.premiere(folder, manifest)
        rendering.verify_project(folder, manifest)
        manifest['audio'][0]['at'] += 1
        with self.assertRaisesRegex(ValueError, 'Misaligned'):
            rendering.verify_project(folder, manifest)
        manifest['audio'][0]['at'] -= 1
        manifest['project_source']['video'] = str(self.root / 'video60.mp4')
        with self.assertRaisesRegex(ValueError, 'Invalid full'):
            rendering.verify_project(folder, manifest)

    def test_swapped_mix_indexes_and_tampered_wave(self):
        source = self.root / 'three tracks.mp4'
        tools = self.runtime.tools
        tools.encode('-i', self.source, '-f', 'lavfi', '-i', 'sine=f=350:d=8:r=48000',
                     '-f', 'lavfi', '-i', 'sine=f=870:d=8:r=48000',
                     '-map', '0:v', '-map', '0:a', '-map', '1:a', '-map', '2:a',
                     '-c:v', 'copy', '-c:a', 'aac', source)
        self.source = source

        def prepare(slug, track):
            folder, manifest = self.plan(slug, 3, track)
            rendering.prepare_project_source(self.runtime, source, manifest, self.output, folder)
            return (folder / rendering.project_source(manifest)[1]).resolve(strict=True)

        first, second = prepare('first', 1), prepare('second', 2)
        self.assertNotEqual(first, second)
        self.assertEqual(first.stat().st_size, second.stat().st_size)
        a, b = first.parent.glob('*.sha256')
        left, right = a.read_bytes(), b.read_bytes()
        a.write_bytes(right)
        b.write_bytes(left)
        with self.assertRaisesRegex(ValueError, 'source mix'):
            prepare('swapped', 1)
        a.write_bytes(left)
        b.write_bytes(right)
        first.write_bytes(second.read_bytes())
        with self.assertRaisesRegex(ValueError, 'Shared media changed'):
            prepare('tampered', 1)

    @patch.dict('os.environ', STREAM_V2_PROBE_PTS='rounded')
    def test_checked_presentation_clock(self):
        from stream_core.run import initialize
        rounded = self.root / 'rounded.mp4'
        self.runtime.tools.encode('-i', self.source, '-c', 'copy', '-video_track_timescale', 1000, rounded)
        run = initialize(self.root / 'run', rounded, CONFIG, 'shorts', 'edit', 0)
        self.source = Path(run['analysis_source'])
        self.assertEqual(self.source, rounded)
        folder, manifest = self.plan('rounded', 2)
        rendering.prepare_project_source(self.runtime, rounded, manifest, self.output, self.root, run)
        rendering.premiere(folder, manifest)
        rendering.verify_project(folder, manifest)
        self.assertNotIn('clock', manifest['project_source'])
        # A saved clock from an older package is still checked in full.
        manifest['project_source']['clock'] = {k: run[k] for k in (
            'fps', 'source_frames', 'video_base', 'container_origin', 'pts_deltas', 'analysis_pts_digest')}
        rendering.verify_project(folder, manifest)
        manifest['project_source']['clock']['analysis_pts_digest'] = '0' * 64
        with self.assertRaisesRegex(ValueError, 'PTS'):
            rendering.verify_project(folder, manifest)

    def test_legacy_groups(self):
        # A single group starting at zero has identical marks in the old format.
        folder = self.output / 'old'
        (folder / 'media').mkdir(parents=True)
        source = folder / 'media/source-01.mp4'
        source.write_bytes(self.source.read_bytes())
        recipe = dict(id='old', title='Old', description='Old', cuts=[
            {'in': 0, 'out': 7, 'game': [0, 0, 80, 80], 'webcam': None}])
        manifest = shorts.normalize(recipe, shorts.source_details(self.runtime, source, 0))
        manifest['groups'][0]['audio'] = 'media/source-mix.wav'
        manifest['audio'] = list(rendering.full_audio_spans(manifest))
        rendering.prepare_graphics(self.runtime, manifest, folder)
        rendering.prepare_project_source(self.runtime, source, manifest, folder, self.root)
        manifest['project_source']['audio'] = 'media/source-mix.wav'
        rendering.write_wave(folder / 'media/source-mix.wav', bytes(8 * 48000 * 4))
        rendering.premiere(folder, manifest)
        del manifest['project_source']
        rendering.verify_project(folder, manifest)
        with self.assertRaisesRegex(ValueError, 'Invalid full'):
            rendering.premiere(folder, manifest)

    def test_reject_shortened_master(self):
        folder, manifest = self.plan('broken', 2)
        rendering.prepare_project_source(self.runtime, self.source, manifest, self.output, self.root)
        rendering.premiere(folder, manifest)
        path = folder / 'broken.prproj'
        root = ET.fromstring(gzip.decompress(path.read_bytes()))
        master = next(obj for obj in root.iter('OriginalDuration') if int(obj.text) == pp.TICKS_PER_SECOND * 8)
        master.text = str(pp.TICKS_PER_SECOND * 7)
        path.write_bytes(gzip.compress(ET.tostring(root)))
        with self.assertRaises(ValueError):
            rendering.verify_project(folder, manifest)
