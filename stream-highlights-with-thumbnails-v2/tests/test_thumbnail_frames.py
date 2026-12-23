import contextlib
import io
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import thumbnails as covers


class ThumbnailFrames(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.source = self.root / "missing.mp4"
        ffmpeg = covers.media_tools().ffmpeg
        # Frames 30 and 31 do not exist. Frame 29 is nearer, but outside a cut starting at 1 s.
        subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=160x90:r=30:d=3",
                        "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo:d=3",
                        "-vf", "select='not(between(n,30,31))'", "-fps_mode", "passthrough",
                        "-c:v", "libx264", "-c:a", "aac", self.source], check=True)
        self.enterContext(patch.dict(sys.modules, {"premiere_project": None}))
        self.output = self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.spec = self.root / "spec.json"
        self.settings = {
            "source": self.source.name, "plan": "plan.json", "episode": "one",
            "face": {"time": .5, "box": [835, 75, 345, 345],
                     "mask": {"contour": "M40 5 L120 5 L120 85 L40 85 Z"}},
            "scene": {"time": 1.5}, "detail": {"time": 1, "box": [60, 410, 350, 220]},
            "caption": {"text": "TEST", "box": [80, 110, 510, 225], "size": 115},
            "evidence": [1, 31 / 30],
        }
        covers.write_json(self.spec, self.settings)
        self.args = SimpleNamespace(run=self.root, spec=self.spec, audio_track=0)
        self.draft = self.root / "scratch" / "previews" / "one"

    def plan(self, end):
        keep = [{"in": 1, "out": end, "kind": "talk"}, {"in": end, "out": 3, "kind": "talk"}]
        covers.write_json(self.root / "plan.json", {"episodes": [{"id": "one", "keep": keep}]})

    def test_scout_reports_decoded_time_without_premiere(self):
        png = self.root / "crop.png"
        covers.grab(SimpleNamespace(source=self.source, time=1, output=png, audio_track=0,
                                    crop=[1, 2, 67, 45], grid=False))
        with Image.open(png) as image:
            self.assertEqual(image.size, (67, 45))
        self.assertIn("0.966667", self.output.getvalue())
        self.assertIn("1.000000", self.output.getvalue())

    def test_scene_bounds_applied_to_cache_and_final_check(self):
        self.plan(2)
        covers.build(self.args)
        proof = covers.load_json(self.draft / "proof.json")
        self.assertEqual(proof["frames"]["detail"], 30)
        self.assertAlmostEqual(proof["actual"]["detail"], 32 / 30)
        self.assertEqual(proof["actual"]["evidence"], [32 / 30, 32 / 30])
        with patch("stream_core.frames.read_many", side_effect=AssertionError("cache miss")):
            covers.build(self.args)
        self.assertEqual(covers.load_json(self.draft / "proof.json")["actual"], proof["actual"])

        # Both requested and actual times are retained, but now in different scenes.
        episode = {"id": "one", "frames": 60, "clips": [{"in": 30, "out": 32}, {"in": 32, "out": 90}]}
        timeline = {"episodes": [episode], "fps": "30", "source": {"signature": covers.signature(self.source)}}
        covers.write_json(self.root / "timeline.json", timeline)
        with self.assertRaisesRegex(ValueError, "detail"):
            covers.checked_covers(self.root, [self.root])
        self.plan(32 / 30)
        with self.assertRaisesRegex(ValueError, "No .*frame"):
            covers.build(self.args)
        self.assertEqual(covers.load_json(self.draft / "proof.json"), proof)


if __name__ == "__main__":
    unittest.main()
