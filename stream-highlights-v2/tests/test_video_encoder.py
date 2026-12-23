from copy import deepcopy
from fractions import Fraction
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch


SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0, str(SCRIPTS))

import media_export


def contiguous_clips(count):
    return [{'in': 120 + i * 60, 'out': 180 + i * 60, 'at': i * 60,
             'kind': 'game' if i % 2 else 'talk'} for i in range(count)]


class RenderSectionsTest(unittest.TestCase):
    def test_twelve_contiguous(self):
        episode = {'clips': contiguous_clips(12), 'frames': 720, 'chapters': [{'at': 60}]}
        original = deepcopy(episode)

        sections = media_export.render_sections(episode)

        self.assertEqual(len(sections), 1)
        self.assertEqual(sum(map(media_export.clip_frames, sections)), 720)
        self.assertEqual((sections[0]['in'], sections[0]['out'], sections[0]['at']), (120, 840, 0))
        self.assertEqual(episode, original)

    def test_equal_static_crop_can_merge(self):
        crop = {'left': 0, 'top': 0, 'width': 960, 'height': 540}
        clips = contiguous_clips(3)
        clips[0]['crop'] = dict(crop)
        clips[1]['crop'] = dict(crop)
        clips[2]['crop'] = {**crop, 'left': 2}

        sections = media_export.render_sections({'clips': clips})

        self.assertEqual([(s['in'], s['out'], s['crop']) for s in sections],
                         [(120, 240, crop), (240, 300, clips[2]['crop'])])

    def test_preserves_discontinuous_and_clip_local_boundaries(self):
        for field in ('source gap', 'edit gap', 'replay', 'speed', 'transition', 'zoom', 'keyframes'):
            with self.subTest(field=field):
                clips = contiguous_clips(2)
                episode = {'clips': clips}
                if field == 'source gap':
                    clips[1].update({'in': 181, 'out': 241})
                elif field == 'edit gap':
                    clips[1]['at'] = 61
                elif field == 'replay':
                    clips[0]['replay'] = True
                    clips[1]['at'] = 120
                else:
                    clips[0][field] = clips[1][field] = 0.5

                self.assertEqual(media_export.render_sections(episode), clips)

    def test_preserves_applied_transition_join(self):
        clips = contiguous_clips(3)
        episode = {'clips': clips, 'audio_transition_report': [
            {'status': 'applied', 'source': 180}, {'status': 'skipped', 'source': 240},
        ]}

        sections = media_export.render_sections(episode)

        self.assertEqual([(s['in'], s['out']) for s in sections], [(120, 180), (180, 300)])

    def test_preserves_webcam_and_motion_splits(self):
        clips = contiguous_clips(3)
        crop = {'left': 0, 'top': 0, 'width': 960, 'height': 540}
        webcam = {'in': 180, 'out': 192, 'at': 60, 'crop': crop, 'box': crop}
        motion = [[210, 0], [220, 1], [229, 1], [239, 0]]
        clips[1].update({'crop': crop, 'motion': motion})

        sections = media_export.render_sections({'clips': clips})

        self.assertEqual([(s['in'], s['out'], s['at']) for s in sections],
                         [(120, 180, 0), (180, 211, 60), (211, 220, 91), (220, 230, 100),
                          (230, 239, 110), (239, 240, 119), (240, 300, 120)])
        self.assertEqual([s['motion'] for s in sections if 'motion' in s], [motion, motion])

        clips = contiguous_clips(3)
        sections = media_export.render_sections({'clips': clips, 'webcams': [webcam]})

        self.assertEqual([(s['in'], s['out'], s['at']) for s in sections],
                         [(120, 180, 0), (180, 192, 60), (192, 240, 72), (240, 300, 120)])
        self.assertEqual([s['webcam'] for s in sections if 'webcam' in s], [webcam])


class FrameGridTest(unittest.TestCase):
    def setUp(self):
        self.tools = media_export.MediaTools('ffmpeg', 'ffprobe')
        self.stream = {'index': 0, 'codec_name': 'h264', 'time_base': '1/60000',
                       'avg_frame_rate': '60/1', 'r_frame_rate': '60/1', 'start_time': '0'}
        self.enterContext(patch.object(self.tools, 'probe', return_value={
            'streams': [self.stream], 'format': {'format_name': 'mov,mp4,m4a,3gp,3g2,mj2', 'start_time': '0'},
        }))
        self.packets = self.enterContext(patch.object(media_export.subprocess, 'run'))

    def test_exact_grid_accepts_reordered_packets(self):
        self.packets.return_value.stdout = b'119000\n121000\n120000\n122000\n'
        self.assertTrue(self.tools.on_frame_grid(Path('source.mp4'), 0, 60, [(120, 122)]))
        self.assertIn('1.000000%3.033333', self.packets.call_args.args[0])

    def test_average_rate_does_not_hide_packet_jitter(self):
        self.packets.return_value.stdout = b'119000\n120000\n120999\n122000\n'
        self.assertFalse(self.tools.on_frame_grid(Path('source.mp4'), 0, 60, [(120, 122)]))

    def test_offset_video_keeps_its_original_seeks(self):
        self.stream['start_time'] = '0.016007'
        self.assertFalse(self.tools.on_frame_grid(Path('source.mp4'), 0, 60, [(120, 122)]))
        self.packets.assert_not_called()


class VideoSeekTest(unittest.TestCase):
    def test_portable_vfr_uses_original_and_holds_the_picture_across_a_gap(self):
        import stream_edit

        config = stream_edit.load_json(SCRIPTS / "asr-local.json")
        tools = media_export.MediaTools(config["ffmpeg"], config["ffprobe"])
        folder = Path(self.enterContext(TemporaryDirectory()))
        source, plan, bundle = folder / "source.mp4", folder / "plan.json", folder / "bundle"
        tools.encode("-f", "lavfi", "-i", "testsrc2=s=160x90:r=60:d=4",
                     "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo:d=4.1",
                     "-vf", "select='not(between(n,145,164))',setpts=PTS+1,setsar=5/4",
                     "-fps_mode", "passthrough", "-c:v", "libx264", "-c:a", "aac", source)
        item = dict(id="sample", title="Sample", description="Test", tags=["test"],
                    titles=["One", "Two", "Three"], chapters=[dict(source=2.5, title="Intro")],
                    keep=[{"in": 2.5, "out": 3, "kind": "talk"}])
        stream_edit.write_json(plan, dict(watch=[], episodes=[item]))
        command = ["stream_edit.py", "--ffmpeg", tools.ffmpeg, "--ffprobe", tools.ffprobe,
                   "prepare", str(source), str(plan), str(bundle), "--portable", "--fps", "60"]
        with patch.object(sys, "argv", command):
            stream_edit.main()
        timeline, original, _ = stream_edit.package_files(bundle, None)
        self.assertEqual(original, source.resolve())
        self.assertFalse(list(bundle.rglob("*.mp4")))
        self.assertEqual((timeline["width"], timeline["height"], timeline["source_frames"]), (200, 90, 241))
        clip = timeline["episodes"][0]["clips"][0]
        cut = folder / "cut.mp4"
        media_export.cut_video(tools, original, cut, clip, Fraction(60), (200, 90), 0)
        decoded = subprocess.check_output([tools.ffmpeg, "-v", "error", "-i", cut,
                                           "-pix_fmt", "gray", "-f", "rawvideo", "-"])
        frames = [decoded[i:i+18000] for i in range(0, len(decoded), 18000)]
        self.assertEqual(len(frames), 30)
        # Frames 150..165 display the preceding picture. A seek to 2.5
        # itself would pull frame 166 back across the missing interval.
        def distance(first, second):
            return sum(abs(a - b) for a, b in zip(first, second, strict=True))

        self.assertLess(distance(frames[0], frames[15]), distance(frames[0], frames[16]) / 3)

    def test_unavailable_bundle_keeps_ready_delivery_and_blocks_cleanup(self):
        import finish_run
        import stream_edit

        folder = Path(self.enterContext(TemporaryDirectory())).resolve()
        source = folder / "source.mp4"
        source.write_bytes(b"fixture")
        for suffix in (".mp4", ".prproj", ".youtube.txt"):
            (folder / ("ready" + suffix)).write_bytes(b"fixture")
        episode = dict(id="ready", title="Ready", frames=60, clips=[{"in": 0}])
        stream_edit.write_json(folder / "timeline.json", dict(
            version=3, audio={}, fps="60", episodes=[episode], assets={},
            source=dict(path=str(source), signature=stream_edit.signature(source))))
        missing = folder / "missing"
        errors = {}
        scope = dict(run=str(folder), bundles=[str(folder), str(missing)], source=None)
        with patch.object(finish_run, "check_episode"):
            rows, files = finish_run.scan(scope, errors=errors)
        self.assertEqual([row[1] for row in rows], ["ready"])
        self.assertIn(str(missing), errors)
        self.assertEqual(files, {})

    def test_transport_stream_preserves_separate_seek_results(self):
        config = json.loads((SCRIPTS / 'asr-local.json').read_text(encoding='utf-8-sig'))
        tools = media_export.MediaTools(config['ffmpeg'], config['ffprobe'])
        folder = Path(self.enterContext(TemporaryDirectory()))
        source = folder / 'source.ts'
        # Compensate AAC priming so the container and video both start at zero.
        tools.encode('-f', 'lavfi', '-i', 'testsrc2=s=160x90:r=60:d=4',
                     '-f', 'lavfi', '-i', 'anullsrc=r=48000:cl=stereo', '-shortest',
                     '-c:v', 'libx264', '-g', 60, '-sc_threshold', 0, '-bf', 0, '-c:a', 'aac',
                     '-af', 'asetpts=PTS+1024/SR/TB',
                     '-f', 'mpegts', '-muxdelay', 0, '-muxpreload', 0, '-avoid_negative_ts', 'disabled', source)
        info = tools.probe(source)
        video = next(stream for stream in info['streams'] if stream['codec_type'] == 'video')
        fps, size, index = Fraction(60), (160, 90), video['index']
        self.assertEqual(info['format']['format_name'], 'mpegts')
        self.assertEqual(Fraction(info['format']['start_time']), 0)
        self.assertEqual(Fraction(video['start_time']), 0)
        self.assertEqual(Fraction(video['avg_frame_rate']), fps)
        clips = [{'in': 10, 'out': 69, 'at': 0}, {'in': 69, 'out': 128, 'at': 59}]
        episode = {'id': 'transport', 'frames': 118, 'clips': clips}

        def hashes(*input_args):
            data = subprocess.check_output([tools.ffmpeg, '-v', 'error', '-nostdin', *map(str, input_args),
                                            '-map', '0:v:0', '-fps_mode', 'passthrough', '-f', 'framemd5', '-'])
            return [line.rsplit(b', ', 1)[-1] for line in data.splitlines() if not line.startswith(b'#')]

        expected = []
        for i, clip in enumerate(clips):
            separate = folder / f'separate-{i}.mp4'
            media_export.cut_video(tools, source, separate, clip, fps, size, index)
            expected.extend(hashes('-i', separate))
        playlist = media_export.render_video_cuts(tools, folder, source, episode, fps, size, index,
                                                  encoder='cpu', nvdec=False, preview=False)
        actual = hashes('-f', 'concat', '-i', playlist)
        self.assertEqual(len(actual), len(expected))
        self.assertEqual([i for i, (a, b) in enumerate(zip(actual, expected)) if a != b], [])


class VideoEncoderTest(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory(dir=SCRIPTS.parent.parent)))
        self.source = self.folder / 'source.mp4'
        self.timeline = {'fps': '60', 'width': 1920, 'height': 1080, 'source': {'video_index': 0}}
        self.episode = {'id': 'test', 'frames': 2, 'overlays': [],
                        'clips': [{'in': 5, 'out': 6, 'at': 0}, {'in': 9, 'out': 10, 'at': 1}]}
        self.tools = Mock()
        self.tools.probe.return_value = {'streams': [{'index': 0, 'codec_type': 'video',
                                                     'codec_name': 'h264', 'pix_fmt': 'yuv420p'}]}
        self.tools.on_frame_grid.return_value = True
        self.tools.encode.side_effect = lambda *args: Path(args[-1]).touch()
        self.cut = self.enterContext(patch.object(media_export, 'cut_video'))
        self.enterContext(patch.object(media_export, 'render_mix_inputs', return_value=[self.folder / 'audio.pcm']))
        self.enterContext(patch.object(media_export, 'verify_video'))

    def modes(self, *, encoder='auto'):
        media_export.render(self.tools, self.folder, self.timeline, self.source, self.source, self.episode,
                            encoder=encoder)
        return [(call.args[3]['in'], call.kwargs['encoder'], call.kwargs['nvdec']) for call in self.cut.call_args_list]

    def test_auto_uses_nvdec_for_compatible_effect_free_episode(self):
        self.assertEqual(self.modes(), [(5, 'nvenc', True), (9, 'nvenc', True)])

    def test_auto_uses_cpu_filters_when_a_clip_has_a_crop(self):
        self.episode['clips'][1]['crop'] = {'left': 0, 'top': 0, 'width': 960, 'height': 540}
        self.assertEqual(self.modes(), [(5, 'nvenc', False), (9, 'nvenc', False)])

    def test_retry_rebuilds_all_video_pieces_with_one_path(self):
        failure = subprocess.CalledProcessError(1, 'ffmpeg')
        self.cut.side_effect = [None, failure, None, failure, None, None]
        self.assertEqual(self.modes(), [(5, 'nvenc', True), (9, 'nvenc', True),
                                        (5, 'nvenc', False), (9, 'nvenc', False),
                                        (5, 'cpu', False), (9, 'cpu', False)])

    def test_cpu_override_skips_hardware(self):
        self.assertEqual(self.modes(encoder='cpu'), [(5, 'cpu', False), (9, 'cpu', False)])
        self.tools.probe.assert_not_called()

    def test_render_encodes_one_piece_for_contiguous_cuts(self):
        self.episode.update(clips=contiguous_clips(12), frames=720)
        self.assertEqual(self.modes(encoder='cpu'), [(120, 'cpu', False)])
        self.assertEqual(self.cut.call_args.args[3]['out'], 840)

    def test_unverified_source_grid_uses_original_seeks(self):
        self.episode.update(clips=contiguous_clips(2), frames=120)
        self.tools.on_frame_grid.return_value = False
        self.assertEqual(self.modes(encoder='cpu'), [(120, 'cpu', False), (180, 'cpu', False)])
