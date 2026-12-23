from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import sys
import unittest

from PIL import Image


SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0, str(SCRIPTS))

from shorts import normalize


class MarkerRenderTests(unittest.TestCase):
    def test_one_frame_inset_and_marker_share_the_same_cut_clock(self):
        from rendering import inset_visibility
        from runtime import Runtime

        expression = inset_visibility({'in': 120}, {'in': 121, 'out': 122})
        ffmpeg = Runtime(None).tools.ffmpeg
        decoded = subprocess.run([
            ffmpeg, '-v', 'error', '-f', 'lavfi', '-i', 'color=black:s=8x8:r=60',
            '-f', 'lavfi', '-i', 'color=white:s=8x8:r=60', '-filter_complex',
            f"[0:v][1:v]overlay=enable='{expression}'", '-frames:v', '3',
            '-pix_fmt', 'gray', '-f', 'rawvideo', '-'], check=True, capture_output=True).stdout
        self.assertEqual(list(decoded[::64]), [0, 255, 0])

    def test_marker_tracks_cut_clock_and_uses_same_shape_as_project(self):
        from rendering import prepare_graphics
        from marker_layers import marker_preview_cues

        recipe = {'id': 'demo', 'title': 'Demo', 'description': 'Arrow after a cut.',
                  'cuts': [{'in': 0, 'out': 1, 'game': [0, 0, 1080, 1080], 'webcam': None},
                           {'in': 2, 'out': 3, 'game': [160, 0, 1080, 1080], 'webcam': None}],
                  'markers': [{'in': 2.25, 'out': 2.5, 'layer': 'game', 'shape': 'ring',
                               'points': [[2.25, 460, 300]]}]}
        source = {'width': 1920, 'height': 1080, 'frames': 180}
        timeline = normalize(recipe, source, 'demo')
        with TemporaryDirectory() as root:
            folder = Path(root)
            (folder / 'media').mkdir()
            prepare_graphics(None, timeline, folder)
            marker, = timeline['markers']
            preview, = marker_preview_cues(timeline, folder, folder / 'scratch')
            self.assertEqual((preview['in'], preview['out']), (75, 90))
            self.assertEqual(len(marker['positions']), 15)
            with Image.open(folder / marker['path']) as icon, Image.open(preview['path']) as drawn:
                # Translate the Premiere icon by 300 - 540 on X and 404 - 960 on Y.
                x0, y0, x1, y1 = icon.getbbox()
                self.assertEqual(drawn.getbbox(), (x0 - 240, y0 - 556, x1 - 240, y1 - 556))
                self.assertEqual(drawn.crop(drawn.getbbox()).tobytes(), icon.crop(icon.getbbox()).tobytes())


if __name__ == '__main__':
    unittest.main()
