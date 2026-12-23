import contextlib
import io
import json
import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image, ImageChops, ImageDraw


SKILLS = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(SKILLS / "stream-highlights-with-thumbnails-v2" / "scripts"))
import thumbnails


class CoverReuse(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.source = self.root / "source.mp4"
        self.source.write_bytes(b"fixture source")
        self.mask = self.root / "mask.png"
        self.write_mask((20, 20, 179, 179))
        self.log = self.root / "mask.log"
        hook = self.root / "count-mask.cjs"
        hook.write_text("""
const fs = require('node:fs');
const canvas = require('@napi-rs/canvas');
const loadImage = canvas.loadImage;
canvas.loadImage = (source, ...options) => {
  if (source === process.env.TEST_COVER_MASK) {
    fs.appendFileSync(process.env.TEST_COVER_LOG, 'mask\\n');
  }
  return loadImage(source, ...options);
};
""", encoding="utf-8")
        self.enterContext(patch.dict(os.environ, {
            "NODE_OPTIONS": f'--require "{hook.as_posix()}"',
            "TEST_COVER_MASK": str(self.mask),
            "TEST_COVER_LOG": str(self.log),
        }))
        self.episode = "01-test"
        self.folder = self.root / "scratch" / "previews" / self.episode
        self.plan = self.root / "plan.json"
        self.spec = self.root / "spec.json"
        self.settings = {
            "source": self.source.name, "plan": self.plan.name, "episode": self.episode,
            "scene": {"time": 20},
            "face": {"time": 30, "mask": {"file": self.mask.name}, "head": [28, 28, 130, 130],
                     "box": [835, 75, 345, 345], "lighting": {"style": "neon", "glow": .2}},
            "caption": {"text": "TEST", "box": [80, 110, 510, 225], "size": 115},
            "evidence": [20],
        }
        self.write_plan(301)
        self.tools = self.enterContext(patch.object(thumbnails, "media_tools")).return_value
        self.tools.source_info.return_value = {
            "fps": "60", "frames": 30000, "video_index": 0, "width": 200, "height": 200,
        }
        self.enterContext(patch.object(thumbnails, "normalize_clips", side_effect=lambda episode, *a, **k:
                                       (episode["clips"], episode["frames"])))
        self.extract = self.enterContext(patch.object(thumbnails, "extract_many", side_effect=self.extract_fixture))
        self.canvas = self.enterContext(patch.object(thumbnails, "canvas", wraps=thumbnails.canvas))

    @staticmethod
    def extract_fixture(source, info, items, *, spans):
        for index, path, crop in items:
            color = "#354451" if index == 1200 else "#bd8b69"
            Image.new("RGB", (200, 200), color).save(path)
        return {index: index / float(info["fps"]) for index, _, _ in items}

    def write_mask(self, box):
        image = Image.new("L", (200, 200))
        ImageDraw.Draw(image).ellipse(box, fill=255)
        image.save(self.mask)

    def write_plan(self, seconds):
        self.timeline_episode = {
            "id": self.episode, "frames": seconds * 60, "clips": [{"in": 0, "out": seconds * 60}],
        }
        thumbnails.write_json(self.plan, {"episodes": [self.timeline_episode]})

    def build(self):
        thumbnails.write_json(self.spec, self.settings)
        thumbnails.build(SimpleNamespace(run=self.root, spec=self.spec, audio_track=0))

    def mask_calls(self):
        return len(self.log.read_text().splitlines()) if self.log.exists() else 0

    def test_glow_only(self):
        self.build()
        cover = (self.folder / "cover.jpg").read_bytes()
        self.settings["face"]["lighting"]["glow"] = .9
        self.build()
        self.assertNotEqual(cover, (self.folder / "cover.jpg").read_bytes())
        duration_checks = [call for call in self.canvas.call_args_list if call.args[0] == "duration-check"]
        self.assertEqual((self.extract.call_count, self.mask_calls(), len(duration_checks)), (1, 1, 2))

    def test_mask_and_substituted_portrait(self):
        self.build()
        portrait = self.folder / "portrait.png"
        before = portrait.read_bytes()
        self.write_mask((26, 22, 170, 179))
        self.build()
        changed = portrait.read_bytes()
        self.assertNotEqual(before, changed)
        self.assertEqual(self.mask_calls(), 2)
        portrait.write_bytes(before)
        self.build()
        self.assertEqual(portrait.read_bytes(), changed)
        self.assertEqual(self.mask_calls(), 3)
        self.assertEqual(self.extract.call_count, 1)

    def test_duration_changes_badge_without_changing_cover(self):
        self.build()
        preview = self.folder / "duration-preview.jpg"
        badge = (248, 156, 328, 188)
        with Image.open(preview) as image:
            old_badge = image.crop(badge)
        cover = (self.folder / "cover.jpg").read_bytes()
        self.write_plan(367)
        self.build()
        self.assertEqual(cover, (self.folder / "cover.jpg").read_bytes())
        with Image.open(preview) as image:
            self.assertIsNotNone(ImageChops.difference(old_badge, image.crop(badge)).getbbox())
        self.assertEqual(self.extract.call_count, 1)
        self.assertEqual(self.mask_calls(), 1)

    def test_substituted_frame_is_extracted_again(self):
        self.build()
        frames = sorted((self.folder / "frames").glob("*.png"))
        first = frames[0].read_bytes()
        frames[0].write_bytes(frames[1].read_bytes())
        self.build()
        self.assertEqual(frames[0].read_bytes(), first)
        self.assertEqual(self.extract.call_count, 2)
        self.assertEqual(len(self.extract.call_args.args[-1]), 1)
        self.assertEqual(self.mask_calls(), 1)

    def test_source_revision_invalidates_frames_and_cutout(self):
        self.build()
        stat = self.source.stat()
        self.source.write_bytes(b"fixture SOURCE")
        os.utime(self.source, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        self.build()
        self.assertEqual(self.extract.call_count, 2)
        self.assertEqual(len(self.extract.call_args.args[-1]), 2)
        self.assertEqual(self.mask_calls(), 2)

    def test_source_replaced_while_probing_is_rejected(self):
        source_info = self.tools.source_info.return_value
        replacement = self.root / "replacement.mp4"
        replacement.write_bytes(b"fixture SOURCE")

        def replace_during_probe(*args):
            replacement.replace(self.source)
            return source_info

        with patch.object(self.tools, "source_info", side_effect=replace_during_probe):
            with self.assertRaisesRegex(ValueError, "source changed during inspection"):
                self.build()
        self.extract.assert_not_called()
        self.canvas.assert_not_called()
        self.assertFalse((self.folder / "proof.json").exists())

    def test_malformed_portrait_receipt_is_a_cache_miss(self):
        self.build()
        proof_path = self.folder / "proof.json"
        for malformed in (["bad recheck"], {"portrait": ["bad portrait"]}):
            with self.subTest(malformed=malformed):
                proof = thumbnails.load_json(proof_path)
                proof["recheck"] = malformed
                thumbnails.write_json(proof_path, proof)
                self.build()
        self.assertEqual(self.extract.call_count, 1)
        self.assertEqual(self.mask_calls(), 3)

    def test_finish_rechecks_final_duration_and_mobile(self):
        self.build()
        self.write_plan(367)
        bundle = self.root / "episode"
        bundle.mkdir()
        from stream_core.package import receipt_path, require_package, seal

        episode = dict(self.timeline_episode, title="Cover fixture", overlays=[])
        timeline = {
            "version": 3, "package_schema": 2, "fps": "60", "audio": {}, "assets": {},
            "source": {"path": str(self.source), "signature": thumbnails.signature(self.source)},
            "episodes": [episode],
        }
        thumbnails.write_json(bundle / "timeline.json", timeline)
        for suffix in (".mp4", ".prproj", ".youtube.txt"):
            (bundle / (self.episode + suffix)).write_bytes(b"fixture")
        base = thumbnails.episode_files(bundle, timeline, self.source, self.source, episode)
        seal(bundle, self.episode, base)
        marker = receipt_path(bundle, self.episode)
        target = bundle / (self.episode + ".thumbnail.jpg")
        durations = []
        real_canvas = thumbnails.canvas

        def capture(command, *args):
            if command == "duration-check":
                durations.append(json.loads(args[0].read_text(encoding="utf-8"))[0]["duration"])
            return real_canvas(command, *args)

        with patch.object(thumbnails, "canvas", side_effect=capture) as render:
            args = SimpleNamespace(run=self.root, bundle=[bundle], source=None)
            thumbnails.finish(args)
            self.assertEqual(durations, ["06:07"])
            self.assertIn("build", [call.args[0] for call in render.call_args_list])
            proof = thumbnails.load_json(self.folder / "proof.json")
            self.assertEqual(thumbnails.sha256(target), proof["sha256"])
            require_package(bundle, self.episode, {**base, "cover": target})
            approved = marker.read_bytes(), target.read_bytes()
            (self.folder / "mobile.jpg").write_bytes((self.folder / "cover.jpg").read_bytes())
            with self.assertRaisesRegex(ValueError, "Rebuild"):
                thumbnails.finish(args)
            self.assertEqual(approved, (marker.read_bytes(), target.read_bytes()))


if __name__ == "__main__":
    unittest.main()
