import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from PIL import Image

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0, str(SCRIPTS))

from shorts import frame_at


GEOMETRY = [[10, 20, 100, 100], [40, 100, 200, 200]]


class ZoomTests(unittest.TestCase):
    def setUp(self):
        self.cut = {'in': 120, 'out': 240, 'game': GEOMETRY, 'webcam': None}
        self.zoom = {'in': 2.5, 'out': 3.5, 'layer': 'game'}

    def test_camera_present_but_zoom_forbidden(self):
        from zoom_effect import normalize_zooms
        self.cut['webcam'] = GEOMETRY
        with self.assertRaisesRegex(ValueError, "game"):
            normalize_zooms({'zooms': [dict(self.zoom, layer="webcam")]}, [self.cut], frame_at)
        self.assertNotIn("zooms", self.cut)

    def test_no_digital_face_crop_or_camera_inset(self):
        from shorts import normalize
        source=dict(width=1280,height=720,frames=120)
        camera=[0,0,320,180]
        first={"in":0,"out":1,"game":[640,0,600,600],"webcam":camera}
        second=dict(first,**{"in":1,"out":2,"webcam":[80,45,160,90]})
        recipe=dict(id="clip",title="title",description="text",cuts=[first,second])
        with self.assertRaisesRegex(ValueError,"webcam"):
            normalize(recipe,source)
        recipe.update(cuts=[first],insets=[{"in":0,"out":1,"crop":camera}])
        with self.assertRaisesRegex(ValueError,"webcam"):
            normalize(recipe,source)

    def test_no_camera_motion_from_stored_map(self):
        from zoom_effect import zoom_filter
        effect = {"layer": "webcam", "in": 150, "out": 210, "scale": 1.2, "focus": [.5, .5]}
        legacy = dict(self.cut, webcam=GEOMETRY, zooms=[effect])
        with self.assertRaises(ValueError):
            zoom_filter(GEOMETRY, legacy, "webcam")
        self.assertEqual(zoom_filter(GEOMETRY, self.cut, "webcam"), "")

    def test_normalizes_source_frames_and_defaults(self):
        from zoom_effect import normalize_zooms

        earlier = {'in': 0, 'out': 60, 'game': GEOMETRY, 'webcam': None}
        normalize_zooms({}, [earlier, self.cut], frame_at)
        self.assertNotIn('zooms', self.cut)
        normalize_zooms({'zooms': [self.zoom, dict(self.zoom, **{'in': 2.1, 'out': 2.5})]},
                        [earlier, self.cut], frame_at)
        self.assertNotIn('zooms', earlier)
        self.assertEqual(self.cut['zooms'], [
            {'in': 126, 'out': 150, 'layer': 'game', 'scale': 1.2, 'focus': [0.5, 0.5]},
            {'in': 150, 'out': 210, 'layer': 'game', 'scale': 1.2, 'focus': [0.5, 0.5]},
        ])

    def test_rejects_unavailable_or_overlapping_intervals(self):
        from zoom_effect import normalize_zooms

        earlier = {'in': 0, 'out': 60, 'game': GEOMETRY, 'webcam': None}
        self.cut['hold'] = 219
        for zooms in (
            [dict(self.zoom, **{'in': 1.5})],
            [dict(self.zoom, **{'out': 3.8})],
            [dict(self.zoom, layer='webcam')],
            [dict(self.zoom, layer='inset')],
            [dict(self.zoom, scale=float('nan'))],
            [dict(self.zoom, scale=1)],
            [dict(self.zoom, focus=[1.1, .5])],
            [self.zoom, dict(self.zoom, **{'in': 3.4, 'out': 3.6})],
        ):
            with self.subTest(zooms=zooms), self.assertRaises(ValueError):
                normalize_zooms({'zooms': zooms}, [earlier, self.cut], frame_at)
            self.assertNotIn('zooms', self.cut)

    def test_ffmpeg_keeps_panel_dimensions_and_restores_the_original_frame(self):
        from zoom_effect import normalize_zooms, zoom_filter

        ffmpeg = shutil.which('ffmpeg')
        config = json.loads((SCRIPTS / 'asr-local.json').read_text(encoding='utf-8-sig'))
        if not ffmpeg and Path(config.get('ffmpeg', '')).is_file():
            ffmpeg = config['ffmpeg']
        if not ffmpeg:
            self.skipTest('FFmpeg unavailable')
        normalize_zooms({'zooms': [dict(self.zoom, focus=[0, 1])]}, [self.cut], frame_at)
        geometry = [[0, 0, 100, 64], [0, 0, 100, 64]]
        self.assertEqual(zoom_filter(geometry, self.cut, 'webcam'), '')
        suffix = zoom_filter(geometry, self.cut, 'game')
        process = subprocess.run([
            ffmpeg, '-v', 'error', '-f', 'lavfi', '-i',
            'color=black:size=100x64:rate=60:duration=2,format=yuv444p,drawbox=w=60:h=64:color=white:t=fill',
            '-vf', 'setsar=1' + suffix, '-f', 'rawvideo', '-pix_fmt', 'gray', 'pipe:1',
        ], check=True, capture_output=True)
        size = 100 * 64
        self.assertEqual(len(process.stdout), 120 * size)
        frames = [process.stdout[i:i + size] for i in range(0, len(process.stdout), size)]
        self.assertEqual(frames[0], frames[30])
        self.assertLess(frames[0][32 * 100 + 66], 16)
        self.assertGreater(frames[45][32 * 100 + 66], 235)
        self.assertEqual(frames[45], frames[60])
        self.assertEqual(frames[0], frames[89])
        self.assertEqual(frames[0], frames[119])

    def test_premiere_saves_editable_motion_at_media_trim_coordinates(self):
        import premiere_project as pp
        from rendering import motion
        from zoom_effect import apply_zoom_motion, normalize_zooms, verify_zoom_motion

        normalize_zooms({'zooms': [dict(self.zoom, focus=[0, 1])]}, [self.cut], frame_at)
        spec = {'in': 12, 'out': 132, 'at': 3}
        source = {'width': 200, 'height': 200}
        ticks = pp.frame_ticks(60)
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source_path = folder / 'source.png'
            Image.new('RGB', (200, 200)).save(source_path)
            project = pp.py_premiere.new(preferences_path=pp.PREFERENCES).project
            sequence = project.add_sequence('Zoom', '1080p2997', video_tracks=2)
            item = pp.import_media(project, project.root_item.add_bin('Media'), source_path)
            edited, static = (track.add_clip(item, pp.Time(spec['at'] * ticks))
                              for track in sequence.video_tracks)
            for clip in (edited, static):
                clip.in_point = pp.Time(spec['in'] * ticks)
                clip.out_point = pp.Time(spec['out'] * ticks)
            apply_zoom_motion(pp, edited, spec, GEOMETRY, self.cut, 'game', source, ticks, motion)
            apply_zoom_motion(pp, static, spec, GEOMETRY, self.cut, 'webcam', source, ticks, motion)
            path = folder / 'zoom.prproj'
            project.save(path)
            parsed = pp.py_premiere.parse(path, preferences_path=pp.PREFERENCES).project.sequences[0]
            edited, static = (track.clips[0] for track in parsed.video_tracks)
            verify_zoom_motion(pp, edited, spec, GEOMETRY, self.cut, 'game', source, ticks, motion)
            verify_zoom_motion(pp, static, spec, GEOMETRY, self.cut, 'webcam', source, ticks, motion)

        native = edited.components.get(pp.MOTION)
        position = native['Position']
        scale = native['Scale']
        crop = native['Crop Top']
        self.assertEqual([key.ticks // ticks for key in scale.keys], [42, 57, 86, 101])
        self.assertEqual([scale.get_value_at_key(key) for key in scale.keys], [200, 240, 240, 200])
        peak = pp.Time(57 * ticks)
        x, y = position.get_value_at_key(peak)
        self.assertAlmostEqual(x, 256 / 1080)
        self.assertAlmostEqual(y, 252 / 1920)
        self.assertAlmostEqual(crop.get_value_at_key(peak), 18.3333333333, places=5)
        self.assertEqual(static.components.get(pp.MOTION)['Scale'].keys, [])


if __name__ == '__main__':
    unittest.main()
