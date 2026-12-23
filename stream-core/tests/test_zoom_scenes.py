"""Exercise the same frame windows as the long-form renderer."""
from fractions import Fraction
import sys
import unittest

from test_agent_context import CORE, ContextCase

sys.path.insert(0, str(CORE.parent / "stream-highlights-v2" / "scripts"))
from media_export import render_sections
from stream_edit import normalized_preview
from zoom_preview import scene_window, select_zooms, times_at

FPS = Fraction(30)
INFO = dict(width=320, height=180, frames=360, fps="30", video_index=0)


def layout():
    # Reaction at source frames 45..59 resumes after a cut at 120..135.
    crop = dict(left=240, top=0, width=80, height=60)
    box = dict(left=200, top=0, width=120, height=90)
    episode = dict(id="show", keep=[
        {"in": 0, "out": 2, "kind": "talk"},
        {"in": 4, "out": 6, "kind": "talk"},
        {"in": 6, "out": 10, "kind": "game",
         "zoom": dict(start=7, end=9, enter=.5, exit=.5, scale=1.5, x=.4, y=.4)}
    ], webcams=[
        {"in": 1.2, "out": 2, "enter": .4, "exit": 0, "crop": crop, "box": box},
        {"in": 4, "out": 4.8, "enter": 0, "exit": .4, "crop": crop, "box": box},
    ])
    return episode


def timeline(episode=None):
    clips, total, cameras = normalized_preview(episode or layout(), FPS, INFO)
    rows = select_zooms(clips, cameras, FPS, all_zooms=True)
    return clips, total, rows


def sections(window):
    return render_sections(dict(clips=window["zoomed"], webcams=window["webcams"]))


class SceneWindows(unittest.TestCase):
    def test_padding_is_full_scale_across_cut(self):
        w = scene_window(*timeline(), {"source": (30, 150)}, 0, 0)
        self.assertEqual((w["first"], w["last"]), (30, 90))
        left, right = [p["webcam"] for p in sections(w)]
        self.assertEqual(left["box"], right["box"])
        self.assertIn([36, 1], left["motion"])  # fully zoomed before 45
        self.assertIn([59, 1], left["motion"])
        self.assertIn([120, 1], right["motion"])
        self.assertIn([143, 1], right["motion"])  # still full after 135
        self.assertEqual((left["in"], left["out"], right["in"], right["out"]), (30, 60, 120, 150))
        self.assertEqual(times_at(w, 29, FPS), (Fraction(59, 30), Fraction(59, 30)))
        self.assertEqual(times_at(w, 30, FPS), (4.0, 2.0))

    def test_removed_source_and_no_zoom(self):
        with self.assertRaisesRegex(ValueError, "retained"):
            scene_window(*timeline(), {"source": (60, 120)}, 10, 10)
        w = scene_window(*timeline(), {"source": (93, 134)}, 3, 5)
        self.assertEqual((w["first"], w["last"]), (57, 79))
        plain = scene_window(*timeline(), {"edit": (0, 10)}, 0, 0)
        self.assertFalse(plain["targets"])
        self.assertEqual(plain["original"], plain["zoomed"])

    def test_group_keeps_middle_effect_unless_diagnostic(self):
        args = timeline()
        w = scene_window(*args, {"numbers": [1, 3]}, 4, 6)
        self.assertEqual([x["number"] for x in w["targets"]], [1, 2, 3])
        self.assertEqual((w["first"], w["last"]), (20, 231))
        only = scene_window(*args, {"numbers": [1, 3], "only": True}, 4, 6)
        self.assertEqual(len(only["webcams"]), 1)
        self.assertTrue(only["diagnostic"])

    def test_partial_gameplay_ramps_keep_phase(self):
        for start, end in [(139, 144), (146, 216), (169, 172), (221, 225)]:
            w = scene_window(*timeline(), {"edit": (start, end)}, 0, 0)
            pieces = sections(w)
            self.assertEqual(pieces[0]["in"], start + 60)
            self.assertEqual(pieces[-1]["out"], end + 60)
            self.assertEqual(sum(p["out"] - p["in"] for p in pieces), end - start)
            if start == 139:
                self.assertEqual(pieces[0]["motion"], timeline()[0][-1]["motion"])


class SceneComparisons(ContextCase):
    def test_explicit_cell_controls_even_one_frame(self):
        from PIL import Image
        from types import SimpleNamespace
        from zoom_comparison import _page
        frame = SimpleNamespace(image=Image.new("RGB", (320,180)))
        path = _page(self.folder, [dict(frame=0, source=1., edit=1.)], [{"0":frame}],
                     "comparison", 0, ["zoom"], cell=[160,90])
        with Image.open(self.folder/path) as img:
            self.assertEqual(img.size, (160,122))

    def test_samples_cover_every_motion_and_both_sides_of_cut(self):
        from zoom_comparison import sample_frames
        w = scene_window(*timeline(), {"edit": (0, 240)}, 0, 0)
        points = sample_frames(w, FPS, hz=.1)
        self.assertTrue({0, 24, 36, 59, 60, 83, 95, 119, 120, 135, 150, 209, 224, 239} <= set(points))
        self.assertEqual(points, sorted(set(points)))

    def test_original_survives_zoom_change(self):
        from zoom_comparison import original_key, pair_key, render_pair
        from stream_core.package import digest
        w = scene_window(*timeline(), {"edit": (0, 120)}, 0, 0)
        new = layout()
        new["webcams"][0]["box"]["height"] = 100
        updated = scene_window(*timeline(new), {"edit": (0, 120)}, 0, 0)
        def stamp(window):
            return original_key(window, "source", {"track": 0})
        self.assertEqual(stamp(w), stamp(updated))
        self.assertNotEqual(stamp(w), original_key(w, "source", {"track": 1}))
        self.assertNotEqual(pair_key(w, "source", {}), pair_key(updated, "source", {}))
        ref = self.folder / "original.mp4"
        ref.write_bytes(b"untouched")
        dest = self.folder / "new"
        dest.mkdir()
        updated["previous_original"] = [(self.folder, {"hashes": {ref.name: digest(ref)}})]
        renders = []
        def record(tools, folder, tl, source, audio, episode, **kw):
            renders.append(episode["id"])
        render_pair(dest, updated, None, {}, None, 0, 1, record)
        self.assertEqual(renders, ["zoom"])
        self.assertEqual((dest / ref.name).read_bytes(), ref.read_bytes())
        ref.write_bytes(b"damaged")
        renders.clear()
        render_pair(dest, updated, None, {}, None, 0, 1, record)
        self.assertCountEqual(renders, ["original", "zoom"])


class SceneBatch(ContextCase):
    def test_continuous_flag_and_no_alias(self):
        import argparse
        from zoom_scenes import add_options
        parser = argparse.ArgumentParser()
        add_options(parser)
        self.assertTrue(parser.parse_args(["--continuous"]).continuous)
        self.assertNotIn("--scene",parser.format_help())
        self.assertNotIn("--scene", (CORE.parent/"stream-highlights-v2/references/plan.md").read_text("utf-8"))

    def test_mixed_intervals_match_call_order_and_keep_clock(self):
        import argparse
        from zoom_scenes import add_options
        parser = argparse.ArgumentParser()
        add_options(parser)
        opts = parser.parse_args(["--continuous", "--no-sheets", "--source-range", "4", "5", "--edit-range", "4", "5"])
        rows = self.preview("mixed", **vars(opts))
        self.assertEqual([x["range"] for x in rows], [["source",[4,5]],["edit",[4,5]]])
        self.assertEqual([x["numbers"] for x in rows], [[2],[3]])

    def test_all_detects_new_zoom_during_last_render(self):
        from unittest.mock import patch
        import zoom_comparison
        current = layout()
        current["webcams"].append({**current["webcams"][0], "in":5.5, "out":5.9, "enter":0})
        run = zoom_comparison.compare_pair
        def append_effect(*args, **kw):
            self.store("plan.json", {"episodes":[current]})
            return run(*args, **kw)
        with patch.object(zoom_comparison, "compare_pair", append_effect):
            with self.assertRaisesRegex(ValueError, "selection changed"):
                self.preview("different", all=True)

    def setUp(self):
        super().setUp()
        self.plan = {"episodes": [layout()]}
        self.rendered = []

    def preview(self, name, **options):
        import json
        from types import SimpleNamespace
        from unittest.mock import patch
        import stream_edit
        cfg = dict(source=self.src, plan=self.store("plan.json", self.plan),
                   audio_track=0, context=0, hz=2, all=False, run=self.folder,
                   episode="show", folder=self.folder/name, source_time=[], zoom=[],
                   jobs=1, side_by_side=False, reuse_from=[], no_sheets=True)
        args = SimpleNamespace(**{**cfg, **options})
        def render(tools, folder, tl, source, audio, episode, **kw):
            self.rendered.append((episode["id"], episode["frames"]))
            (folder / (episode["id"]+".mp4")).write_bytes(b"preview")
        tools = SimpleNamespace(ffmpeg="test", ffprobe="test")
        with patch.object(stream_edit, "preview_inputs", return_value=(self.src, INFO, self.plan, self.plan["episodes"][0])), \
             patch.object(stream_edit, "render", render):
            stream_edit.preview_zoom(args, tools)
        return json.loads((args.folder/"zooms.json").read_text("utf8"))["items"]

    def test_all_uses_complete_scenes_and_builds_missing_zoom(self):
        rows = self.preview("together", continuous=True, zoom=[1, 2])
        self.assertEqual(self.rendered, [("zoom", 72)])
        self.assertEqual(rows[0]["numbers"], [1, 2])
        self.rendered.clear()
        rows = self.preview("final", all=True)
        self.assertEqual([x.get("scene") for x in rows], [True, True, False])
        self.assertEqual(rows[0]["folder"], rows[1]["folder"])
        self.assertCountEqual(self.rendered, [("original", 90), ("zoom", 90)])
        rows = self.preview("pairs", all=True, separate=True)
        self.assertTrue(all(not r["scene"] for r in rows))

    def test_diagnostic_trimmed_or_corrupt_is_not_credited(self):
        self.preview("trial", continuous=True, zoom=[1, 3], only_selected=True)
        self.preview("short", continuous=True, ranges=[("edit",(1,1.8))])
        self.preview("damaged", continuous=True, zoom=[1,2])
        (self.folder/"damaged"/"zoom.mp4").write_bytes(b"changed")
        rows = self.preview("check", all=True)
        self.assertFalse(any(row["scene"] for row in rows))

    def test_new_box_invalidates_scene_and_reuses_original(self):
        self.preview("first", continuous=True, zoom=[1,2], original=True)
        self.plan["episodes"][0]["webcams"][0]["box"]["height"] = 100
        self.rendered.clear()
        self.preview("second", continuous=True, zoom=[1,2], original=True, reuse_from=[self.folder/"first"])
        self.assertEqual(self.rendered, [("zoom",72)])
        self.plan["episodes"][0]["webcams"][0]["box"]["height"] = 110
        self.assertFalse(any(x["scene"] for x in self.preview("check", all=True)))

    def test_partial_failure_and_plain_scene(self):
        from stream_core import read_json
        with self.assertRaises((ValueError, RuntimeError)):
            self.preview("batch", continuous=True, ranges=[("source",(2.1,3.8)),("source",(0,.5))], original=True)
        rows = read_json(self.folder/"batch"/"zooms.json")["items"]
        self.assertEqual([z["status"] for z in rows], ["blocked","ready"])
        self.assertIn("retained", rows[0]["reason"])
        self.assertEqual(self.rendered, [("zoom",15)])

    def test_context_must_cover_both_sides(self):
        self.preview("tight", continuous=True, zoom=[1, 2])
        rows = self.preview("wider", all=True, before=.1, after=.2)
        self.assertFalse(any(row["scene"] for row in rows))

    def test_recheck_context_if_footage_returns_during_all(self):
        from unittest.mock import patch
        import zoom_comparison
        self.plan["episodes"][0]["keep"][0]["in"] = .5
        self.preview("full", continuous=True, zoom=[1, 2], context=1)
        run = zoom_comparison.compare_pair
        def prepend(*args, **kw):
            self.store("plan.json", {"episodes":[layout()]})
            return run(*args, **kw)
        with patch.object(zoom_comparison, "compare_pair", prepend):
            with self.assertRaisesRegex(ValueError, "context"):
                self.preview("after", all=True, context=1)

    def test_partial_batch_keeps_usable_scenes(self):
        with self.assertRaisesRegex(ValueError, "retained"):
            self.preview("batch", continuous=True, ranges=[("source",(2.1,3.8)),("source",(0,6))])
        rows = self.preview("recovered", all=True)
        self.assertEqual([x["scene"] for x in rows], [True,True,False])

    def test_older_component_survives_video_only_preview(self):
        from unittest.mock import patch
        def stack(tools, path, window):
            (path/"comparison.mp4").write_bytes(b"stack")
        with patch("media_export.comparison_video", stack):
            self.preview("pair", continuous=True, zoom=[1], side_by_side=True)
        self.preview("single", continuous=True, zoom=[1])
        with patch("media_export.comparison_video", side_effect=AssertionError("redundant encode")):
            self.preview("again", continuous=True, zoom=[1], side_by_side=True)
        self.assertEqual((self.folder/"again"/"comparison.mp4").read_bytes(), b"stack")

    def test_title_and_timeline_shift_leave_scene_reusable(self):
        self.preview("before", continuous=True, zoom=[1,2], before=.1)
        self.plan["episodes"][0]["keep"][0]["in"] = .2
        self.plan["episodes"][0]["title"] = "New"
        self.rendered.clear()
        rows = self.preview("after", all=True)
        self.assertEqual([x["scene"] for x in rows], [True, True, False])
        self.assertEqual(len(self.rendered), 2)

    def test_source_time_group_and_asymmetric_context(self):
        rows = self.preview("pair", continuous=True, source_time=[1.6,4.2], before=.2, after=.1)
        self.assertEqual(rows[0]["numbers"], [1,2])
        self.assertEqual(self.rendered, [("zoom",81)])
