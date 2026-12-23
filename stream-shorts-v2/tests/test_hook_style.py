from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from dialogue import hook_cues
from rendering import hook_image


class HookStyleTests(unittest.TestCase):
    def test_badge_is_centered_in_the_frame(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "hook.png"
            hook_image({"text": "Самолёт полетел сам", "top": 420, "position": "top"}, path)
            with Image.open(path) as result:
                left, _, right, _ = result.getchannel("A").getbbox()
            self.assertLessEqual(abs((left + right) / 2 - 540), 1)

    def test_outline_with_accent_is_centered_below_the_top_interface(self):
        recipe = {
            "text": "Самолёт полетел сам", "duration": 2, "position": "top",
            "style": "outline", "accent_last_word": True,
        }
        cuts = [{"at": 0, "in": 100, "out": 250, "game": [None, [0, 420]]}]
        cue, = hook_cues(recipe, cuts, 150, lambda time: round(time * 60))
        self.assertEqual((cue["style"], cue["accent_last_word"], cue["out"]), ("outline", True, 120))
        with TemporaryDirectory() as directory:
            path = Path(directory) / "hook.png"
            hook_image(cue, path)
            with Image.open(path) as result:
                left, top, right, _ = result.getchannel("A").getbbox()
                colors = result.getcolors(result.width * result.height)
            self.assertLessEqual(abs((left + right) / 2 - 540), 1)
            self.assertGreaterEqual(top, 420 + 100)
            self.assertTrue(any(r == 255 and g == 216 and b == 77 and a == 255 for _, (r, g, b, a) in colors))


if __name__ == "__main__":
    unittest.main()
