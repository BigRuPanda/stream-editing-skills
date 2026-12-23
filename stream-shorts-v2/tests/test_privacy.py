from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

from PIL import Image


SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0, str(SCRIPTS))

from shorts import Runtime, normalize


class PrivacyTests(unittest.TestCase):
    def test_mask_intervals_use_edited_frames_and_cover_odd_edges(self):
        source = {'frames': 180, 'width': 1920, 'height': 1080}
        recipe = {'id': 'demo', 'title': 'Demo', 'description': 'Demo',
                  'cuts': [{'in': 0, 'out': 1, 'game': [0, 0, 1080, 1080], 'webcam': None},
                           {'in': 2, 'out': 3, 'game': [0, 0, 1080, 1080], 'webcam': None}],
                  'privacy': [{'in': 1.2, 'out': 1.5, 'rect': [41, 101, 100, 50]}]}
        self.assertEqual(normalize(recipe, source).get('privacy'),
                         [{'in': 72, 'out': 90, 'rect': [40, 100, 102, 52], 'mode': 'blur', 'lane': 0}])

    def test_black_takes_priority_over_blur_for_overlapping_masks(self):
        from privacy import normalize_privacy

        masks = normalize_privacy([{'in': .2, 'out': .6, 'rect': [30, 30, 80, 40], 'mode': 'black'},
                                   {'in': .1, 'out': .9, 'rect': [20, 20, 80, 40]}], 60)
        self.assertEqual([(cue['mode'], cue['lane']) for cue in masks], [('blur', 0), ('black', 1)])
        with self.assertRaisesRegex(ValueError, 'inside'):
            normalize_privacy([{'in': .2, 'out': .6, 'rect': [1070, 20, 80, 40]}], 60)

    def test_actual_blur_and_black_patch_have_the_right_frame_geometry(self):
        from privacy import make_privacy_media, normalize_privacy
        from rendering import read_frame

        runtime = Runtime(None)
        with TemporaryDirectory() as work:
            folder = Path(work)
            (folder / 'media').mkdir()
            original = folder / 'source.mp4'
            runtime.tools.encode('-f', 'lavfi', '-i', 'color=white:size=1080x1920:rate=60:duration=0.25',
                                 '-vf', 'drawbox=x=24:y=16:w=20:h=30:color=black:t=fill',
                                 '-c:v', 'libx264', '-threads:v', 2, original)
            masks = normalize_privacy([{'in': 1/60, 'out': 3/60, 'rect': [10, 10, 80, 80]},
                                       {'in': 2/60, 'out': 3/60, 'rect': [20, 20, 20, 20], 'mode': 'black'}], 15)
            make_privacy_media(runtime, folder, masks, original)
            blur, black = masks
            sample = read_frame(runtime, folder / blur['path'], 0).convert('RGB')
            self.assertEqual(sample.size, (80, 80))
            self.assertGreater(min(sample.getpixel((21, 21))), 60)
            self.assertLess(max(sample.getpixel((21, 21))), 230)
            with Image.open(folder / black['path']) as image:
                self.assertEqual(image.size, (20, 20))
                self.assertEqual(image.getextrema(), ((0, 0), (0, 0), (0, 0)))


if __name__ == '__main__':
    unittest.main()
