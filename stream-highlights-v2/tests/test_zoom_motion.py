import gzip
import json
import subprocess
import sys
import tempfile
import unittest
from collections import deque
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree as ET

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

from media_export import MediaTools, render, verify_video, video_sections
from premiere_project import MOTION, PREFERENCES, frame_ticks, build_project, py_premiere
from stream_edit import normalize_clips, normalize_webcams, preview_zoom


CROP = {"left": 126, "top": 64, "width": 20, "height": 16}
BOX = {"left": 101, "top": 45, "width": 54, "height": 42}


def webcam(start, end, **settings):
    return {"in": start, "out": end, "crop": CROP, "box": BOX, **settings}


def episode_layout(rate, keep, overlays):
    fps = Fraction(rate)
    info = {"width": 160, "height": 90, "frames": 6 * rate}
    raw = {"id": "zoom", "keep": keep}
    clips, frames = normalize_clips(raw, fps, info)
    return {
        "id": "zoom", "title": "Zoom check", "frames": frames, "clips": clips,
        "webcams": normalize_webcams(overlays, clips, fps, info), "overlays": [], "chapters": [],
    }


class ZoomTimingTests(unittest.TestCase):
    def test_require_both_webcam_timings(self):
        for params in ({}, dict(enter=0), dict(exit=.25), dict(enter=.1, exit=-1),
                       dict(enter=True, exit=0), dict(enter=0, exit=float('inf')),
                       dict(enter=0, exit=0, emotion='laughter')):
            with self.subTest(params=params), self.assertRaises(ValueError):
                episode_layout(60,[dict(kind='game', **{'in':0,'out':3})],[webcam(1,2,**params)])


    def test_zero_timing_preserves_static_webcam(self):
        episode = episode_layout(30, [
            {"in": 0, "out": 3, "kind": "watch"},
            {"in": 4, "out": 6, "kind": "game", "zoom": {"scale": 1.6, "x": 1, "y": 1}},
        ], [webcam(1, 2, enter=0, exit=0)])
        self.assertEqual(episode["webcams"], [{"in": 30, "out": 60, "at": 30, "crop": CROP, "box": BOX}])
        self.assertEqual(episode["clips"][1], {"in": 120, "out": 180, "at": 90, "kind": "game",
                                             "crop": {"left": 60, "top": 34, "width": 100, "height": 56}})

    def test_webcam_handles_preserve_core_share_gaps_and_stop_at_cuts(self):
        for rate in (30, 60):
            with self.subTest(rate=rate):
                episode = episode_layout(rate, [
                    {"in": 0.2, "out": 3.2, "kind": "watch"},
                    {"in": 3.5, "out": 6, "kind": "talk"},
                ], [webcam(0.9, 1.5, enter=0.3, exit=0.3),
                    webcam(1.8, 2.1, enter=0.3, exit=0),
                    webcam(2.2, 2.5, enter=0, exit=0.3),
                    webcam(2.55, 3.2, enter=0.3, exit=0.3),
                    webcam(3.5, 3.7, enter=0.3, exit=0.3)])
                first, second, before_tiny_gap, after_tiny_gap, after_cut = episode["webcams"]
                self.assertEqual(first["in"], round(0.6 * rate))
                self.assertLessEqual(abs(first["out"] - 1.65 * rate), 0.5)
                self.assertEqual(second["in"], first["out"])
                self.assertEqual(before_tiny_gap["out"], round(2.5 * rate))
                self.assertEqual(after_tiny_gap["in"], round(2.55 * rate))
                self.assertEqual(after_tiny_gap["out"], round(3.2 * rate))
                self.assertEqual(after_cut["in"], round(3.5 * rate))
                self.assertEqual(after_cut["at"], 3 * rate)
                held = [frame for frame, progress in first["motion"] if progress == 1]
                self.assertEqual(held, [round(0.9 * rate), round(1.5 * rate) - 1])
                self.assertEqual(first["motion"][0], [first["in"], 0])
                self.assertEqual(first["motion"][-1], [first["out"] - 1, 0])
                self.assertEqual((first["crop"], first["box"]), (CROP, BOX))
                self.assertEqual(episode["frames"], round(5.5 * rate))

    def test_explicit_ramps_obey_visual_bounds(self):
        for rate in (30, 60):
            with self.subTest(rate=rate):
                keep = [{"in": 0, "out": 6, "kind": "talk"}]
                full = episode_layout(rate, keep, [webcam(3.5, 4.5, enter=3, exit=0.55)])["webcams"][0]
                limited = episode_layout(rate, keep, [webcam(3.5, 4.5, enter=3, exit=0.55,
                                                             visual_in=2, visual_out=4.6)])["webcams"][0]
                self.assertEqual(full["in"], round(0.5 * rate))
                self.assertEqual(limited["in"], 2 * rate)
                self.assertEqual(limited["out"], round(4.6 * rate))
                self.assertEqual(limited["motion"][-1], [round(4.6 * rate) - 1, 0])

    def test_two_ramps_fit_a_point_two_second_gap(self):
        episode = episode_layout(60, [{"in": 0, "out": 4, "kind": "talk"}], [
            webcam(1, 2, enter=0, exit=0.25), webcam(2.2, 3, enter=3, exit=0),
        ])
        ends, begins = episode["webcams"]
        self.assertEqual(ends["out"], 126)
        self.assertEqual(begins["in"], 126)
        self.assertEqual(ends["motion"][-1], [125, 0])
        self.assertEqual(begins["motion"][0], [126, 0])


class ZoomOutputTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        config = json.loads((SCRIPTS / "asr-local.json").read_text(encoding="utf-8-sig"))
        cls.tools = MediaTools(config["ffmpeg"], config["ffprobe"])

    def make_source(self, folder, rate):
        source = folder / "source.mp4"
        self.tools.encode("-f", "lavfi", "-i", f"color=black:s=160x90:r={rate}:d=6",
                          "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=6",
                          "-vf", "drawbox=x=126:y=64:w=20:h=16:color=red:t=fill",
                          "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-ac", "2", source)
        frames = round(6 * rate)
        timeline = {"fps": str(rate), "width": 160, "height": 90, "source_frames": frames,
                    "source": {"video_index": 0, "frames": frames},
                    "audio": {"channels": 2, "sample_rate": 48000}}
        return source, timeline

    def red_bounds(self, raw, frame):
        start = frame * 160 * 90 * 3
        data = raw[start:start + 160 * 90 * 3]
        points = [(index % 160, index // 160) for index in range(len(data) // 3)
                  if data[index * 3] > 170 and data[index * 3 + 1] < 65 and data[index * 3 + 2] < 65]
        x, y = zip(*points)
        return min(x), min(y), max(x) - min(x) + 1, max(y) - min(y) + 1

    def decode(self, path):
        return subprocess.run([self.tools.ffmpeg, "-v", "error", "-i", str(path), "-map", "0:v:0",
                               "-fps_mode", "passthrough", "-pix_fmt", "rgb24", "-f", "rawvideo", "-"], check=True,
                              capture_output=True).stdout

    def frame_timestamps(self, path):
        frames = subprocess.run([self.tools.ffprobe, "-v", "error", "-select_streams", "v:0",
                                 "-show_entries", "frame=pts", "-of", "json", str(path)],
                                check=True, capture_output=True)
        return [frame["pts"] for frame in json.loads(frames.stdout)["frames"]]

    def assert_size_near(self, raw, frame, width, height):
        actual = self.red_bounds(raw, frame)[2:]
        self.assertLessEqual(abs(actual[0] - width), 2, (frame, actual, width))
        self.assertLessEqual(abs(actual[1] - height), 2, (frame, actual, height))

    def make_episode(self, rate):
        return episode_layout(rate, [
            {"in": 0.2, "out": 3.8, "kind": "watch"},
            {"in": 4, "out": 5.8, "kind": "game",
             "zoom": {"scale": 1.6, "x": 1, "y": 1, "start": 4.5, "end": 5, "enter": 0.4, "exit": 0.4}},
        ], [webcam(1, 1.9, enter=0.4, exit=0.2), webcam(2.5, 3, enter=0, exit=0)])

    def test_decoded_ramps_at_30_and_60_fps(self):
        for rate in (30, 60):
            with self.subTest(rate=rate), tempfile.TemporaryDirectory(dir=TESTS) as work:
                folder = Path(work)
                source, timeline = self.make_source(folder, rate)
                episode = self.make_episode(rate)
                render(self.tools, folder, timeline, source, source, episode)
                path = folder / "zoom.mp4"
                verify_video(self.tools, path, timeline, episode, decode=True)
                raw = self.decode(path)
                for at, width, height in ((0.4, 20, 16), (0.6, 37, 29), (0.8, 54, 42),
                                          (1.8 - 1 / rate, 37, 29), (1.9, 20, 16), (2.3, 54, 42),
                                          (3.6, 20, 16), (3.9, 26, 21), (4.1, 32, 26),
                                          (4.5, 32, 26), (4.8 - 1 / rate, 26, 21), (5.0, 20, 16)):
                    self.assert_size_near(raw, round(at * rate), width, height)
                for at, left, top in ((0.4, 126, 64), (0.6, 114, 55), (0.8, 101, 45), (1.9, 126, 64)):
                    x, y, _, _ = self.red_bounds(raw, round(at * rate))
                    self.assertLessEqual(abs(x - left), 2)
                    self.assertLessEqual(abs(y - top), 2)

    def test_native_project_has_editable_motion_at_30_and_60_fps(self):
        for rate in (30, 60):
            with self.subTest(rate=rate), tempfile.TemporaryDirectory(dir=TESTS) as work:
                folder = Path(work)
                source, timeline = self.make_source(folder, rate)
                episode = self.make_episode(rate)
                project_path = folder / "zoom.prproj"
                build_project(project_path, folder, timeline, source, source, episode)
                document = ET.fromstring(gzip.decompress(project_path.read_bytes()))
                animated_positions = [param for param in document.findall("PointComponentParam")
                                      if param.findtext("Name") == "Position" and param.find("Keyframes") is not None]
                self.assertEqual(len(animated_positions), 2)
                for param in animated_positions:
                    children = [child.tag for child in param]
                    self.assertEqual(children.index("Keyframes"), children.index("StartKeyframe") + 1)
                project = py_premiere.parse(project_path, preferences_path=PREFERENCES).project
                sequence = project.active_sequence
                self.assertEqual([len(track.clips) for track in sequence.video_tracks], [2, 2])
                self.assertEqual(sequence.end.ticks, round(5.4 * rate) * frame_ticks(rate))
                animated, static = [clip.components.get(MOTION) for clip in sequence.video_tracks[1].clips]
                position, height, width = animated.properties[:3]
                keys = position.keys
                self.assertTrue(keys, "Premiere Motion Position must hold editable keyframes")
                ticks = frame_ticks(rate)
                self.assertEqual(keys[0].ticks, round(0.6 * rate) * ticks)
                self.assertEqual(keys[-1].ticks, (round(2.1 * rate) - 1) * ticks)
                self.assertEqual(position.get_value_at_key(keys[0]), [0.5, 0.5])
                self.assertEqual(position.get_value_at_key(keys[-1]), [0.5, 0.5])
                self.assertEqual(height.keys, keys)
                self.assertEqual(width.keys, keys)
                plateau = next(key for key in keys if key.ticks == rate * ticks)
                self.assertAlmostEqual(position.get_value_at_key(plateau)[0], -0.145, places=5)
                self.assertAlmostEqual(position.get_value_at_key(plateau)[1], -0.0541667, places=5)
                self.assertAlmostEqual(height.get_value_at_key(plateau), 262.5)
                self.assertAlmostEqual(width.get_value_at_key(plateau), 270)
                self.assertEqual(static.properties[0].keys, [])
                game = sequence.video_tracks[0].clips[1].components.get(MOTION)
                self.assertTrue(all(param.keys for param in game.properties[:3]))

    def test_off_center_gameplay_ramps_and_native_keys_at_60000_over_1001(self):
        rate = Fraction(60000, 1001)
        with tempfile.TemporaryDirectory(dir=TESTS) as work:
            folder = Path(work)
            source, timeline = self.make_source(folder, rate)
            episode = episode_layout(rate, [{"in": 0.8, "out": 3.8, "kind": "game", "zoom": {
                "scale": 1.5, "x": 0.64, "y": 0.60, "start": 1.8, "end": 2.4, "enter": 0.45, "exit": 0.30,
            }}], [])
            render(self.tools, folder, timeline, source, source, episode)
            path = folder / "zoom.mp4"
            verify_video(self.tools, path, timeline, episode, decode=True)
            raw = self.decode(path)
            for frame, expected in (
                    (32, (126, 64, 20, 16)), (47, (121, 62, 25, 20)), (60, (116, 60, 30, 24)),
                    (95, (116, 60, 30, 24)), (104, (121, 62, 25, 20)), (114, (126, 64, 20, 16))):
                coordinates = self.red_bounds(raw, frame)
                for observed, target in zip(coordinates, expected, strict=True):
                    self.assertLessEqual(abs(observed - target), 2, (frame, coordinates, expected))

            project_path = folder / "zoom.prproj"
            build_project(project_path, folder, timeline, source, source, episode)
            sequence = py_premiere.parse(project_path, preferences_path=PREFERENCES).project.active_sequence
            self.assertEqual(len(sequence.video_tracks), 1)
            self.assertEqual(len(sequence.video_tracks[0].clips), 1)
            ticks = frame_ticks(rate)
            clip = sequence.video_tracks[0].clips[0]
            self.assertEqual((clip.in_point.ticks, clip.start.ticks, clip.end.ticks), (48 * ticks, 0, 180 * ticks))
            position, height, width = clip.components.get(MOTION).properties[:3]
            expected_frames = {48, 81, 108, 143, 161, 227}
            self.assertTrue(expected_frames <= {key.ticks // ticks for key in position.keys})
            plateau = next(key for key in position.keys if key.ticks == 108 * ticks)
            self.assertAlmostEqual(position.get_value_at_key(plateau)[0], 0.29245283, places=6)
            self.assertAlmostEqual(position.get_value_at_key(plateau)[1], 0.35, places=6)
            self.assertAlmostEqual(height.get_value_at_key(plateau), 150)
            self.assertAlmostEqual(width.get_value_at_key(plateau), 150.943396, places=4)
            self.assertEqual(position.get_value_at_key(position.keys[-1]), [0.5, 0.5])

    def test_fractional_frame_boundaries_at_24000_over_1001(self):
        rate = Fraction(24000, 1001)
        with tempfile.TemporaryDirectory(dir=TESTS) as work:
            folder = Path(work)
            source = folder / "source.mp4"
            self.tools.encode("-f", "lavfi", "-i", f"color=white:s=640x360:r={rate}:d=6",
                              "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=6",
                              "-vf", "drawbox=x=480:y=270:w=80:h=60:color=black:t=fill",
                              "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-ac", "2", source)
            timeline = {"fps": str(rate), "width": 640, "height": 360, "source": {"video_index": 0}}
            raw_episode = {"id": "zoom", "keep": [
                {"in": 0.2, "out": 1, "kind": "watch"},
                {"in": 1, "out": 5.5, "kind": "game", "zoom": {
                    "scale": 1.7, "x": 1, "y": 1, "start": 2.5, "end": 3.5, "enter": 0.4, "exit": 0.4,
                }},
                {"in": 5.5, "out": 5.95, "kind": "game"},
            ]}
            info = {**timeline, "frames": 144}
            clips, frames = normalize_clips(raw_episode, rate, info)
            webcams = normalize_webcams([{"in": 0.4, "out": 0.7, "enter": 0.3, "exit": 0.25,
                                          "crop": {"left": 480, "top": 270, "width": 80, "height": 60},
                                          "box": {"left": 440, "top": 250, "width": 120, "height": 80}}],
                                        clips, rate, info)
            episode = {"id": "zoom", "clips": clips, "frames": frames, "overlays": [], "webcams": webcams}
            render(self.tools, folder, timeline, source, source, episode)
            path = folder / "zoom.mp4"
            verify_video(self.tools, path, timeline, episode, decode=True)
            raw = self.decode(path)
            frame_bytes = 640 * 360 * 3
            self.assertEqual(len(raw), 138 * frame_bytes)
            self.assertEqual(self.frame_timestamps(path), [index * 1001 for index in range(138)])
            for frame, expected_left in ((50, 424), (55, 368), (78, 368), (83, 424)):
                start = frame * frame_bytes + 300 * 640 * 3
                row = raw[start:start + 640 * 3]
                self.assertTrue(row)
                left = next(x for x in range(640) if row[x * 3] < 60)
                self.assertLessEqual(abs(left - expected_left), 2, (frame, left, expected_left))

    def test_single_frame_zoom_sections_keep_every_presentation_timestamp(self):
        for rate in (30, 60):
            with self.subTest(rate=rate), tempfile.TemporaryDirectory(dir=TESTS) as work:
                folder = Path(work)
                source = folder / "source.mp4"
                self.tools.encode("-f", "lavfi", "-i", f"nullsrc=s=144x80:r={rate}:d=6",
                                  "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=6",
                                  "-vf", r"geq=lum=16+mod(N*17\,200):cb=128:cr=128", "-c:v", "libx264",
                                  "-pix_fmt", "yuv420p", "-c:a", "aac", "-ac", "2", source)
                timeline = {"fps": str(rate), "width": 144, "height": 80, "source": {"video_index": 0}}
                input_frames = self.decode(source)
                frame_bytes = 144 * 80 * 3
                for label, start, end in (("lead", 1 + 1 / rate, 3.5), ("hold", 2.5, 2.5 + 1 / rate)):
                    with self.subTest(section=label):
                        keep = [{"in": 0.233, "out": 1, "kind": "watch"},
                                {"in": 1, "out": 5.5, "kind": "game", "zoom": {
                                    "scale": 1.7, "x": 1, "y": 1, "start": start, "end": end,
                                    "enter": 0.4, "exit": 0.4}},
                                {"in": 5.5, "out": 5.95, "kind": "game"}]
                        clips, frames = normalize_clips({"id": label, "keep": keep}, rate,
                                                        {**timeline, "frames": 6 * rate})
                        episode = {"id": label, "clips": clips, "frames": frames, "overlays": [], "webcams": []}
                        render(self.tools, folder, timeline, source, source, episode)
                        path = folder / f"{label}.mp4"
                        self.assertEqual(self.frame_timestamps(path), list(range(frames)))
                        verify_video(self.tools, path, timeline, episode, decode=True)
                        frame_data = self.decode(path)
                        self.assertEqual(len(frame_data), frames * frame_bytes)
                        first_game = rate - round(0.233 * rate)
                        for at in (0, first_game - 1, first_game, first_game + 1, frames - 1):
                            original = input_frames[(at + round(0.233 * rate)) * frame_bytes]
                            rendered = frame_data[at * frame_bytes]
                            self.assertLessEqual(abs(original - rendered), 3, (at, original, rendered))

    def test_gameplay_preview_bounds_context_to_the_active_motion(self):
        with tempfile.TemporaryDirectory(dir=TESTS) as work:
            folder = Path(work)
            source, timeline = self.make_source(folder, 30)
            plan = folder / "plan.json"
            raw_episode = {"id": "zoom", "keep": [{"in": 0, "out": 6, "kind": "game", "zoom": {
                "scale": 1.6, "x": 1, "y": 1, "start": 2.5, "end": 3, "enter": 0.4, "exit": 0.4,
            }}]}
            plan.write_text(json.dumps({"episodes": [raw_episode]}), encoding="utf-8")
            args = SimpleNamespace(source=source, plan=plan, episode="zoom", audio_track=0, source_time=2.2,
                                   context=0.2, folder=folder / "preview")
            preview_zoom(args, self.tools)
            self.assertEqual(self.frame_timestamps(args.folder / "zoom.mp4"), list(range(51)))
            self.assertEqual(self.frame_timestamps(args.folder / "original.mp4"), list(range(51)))
            with self.assertRaisesRegex(ValueError, "No zoom at source time"):
                preview_zoom(SimpleNamespace(**{**vars(args), "source_time": 0.5, "folder": folder / "idle"}), self.tools)

            clips, _ = normalize_clips(raw_episode, 30, {**timeline, "frames": 180})
            sections = [(part["in"], part["out"], bool(part.get("motion")))
                        for part, _ in video_sections(clips[0], deque())]
            self.assertEqual(sections, [(0, 64, False), (64, 75, True), (75, 90, False),
                                        (90, 101, True), (101, 180, False)])

    def test_scene_keeps_full_size_through_cut_and_outside_reaction(self):
        with tempfile.TemporaryDirectory(dir=TESTS) as work:
            folder = Path(work)
            source, _ = self.make_source(folder, 30)
            plan = folder / "plan.json"
            # The gesture starts at 1.5 s, resumes at the cut and ends at 4.5 s.
            plan.write_text(json.dumps({"episodes": [{"id": "zoom", "keep": [
                {"in": 0, "out": 2, "kind": "talk"}, {"in": 4, "out": 6, "kind": "talk"}],
                "webcams": [webcam(1.2, 2, enter=.4, exit=0), webcam(4, 4.8, enter=0, exit=.4)]}]}))
            dest = folder / "preview"
            preview_zoom(SimpleNamespace(source=source, plan=plan, episode="zoom", audio_track=0,
                                         continuous=True, zoom=[1,2], context=0, folder=dest), self.tools)
            raw = self.decode(dest / "zoom.mp4")
            self.assertEqual(self.frame_timestamps(dest / "zoom.mp4"), list(range(72)))
            for index in (12, 20, 35, 36, 52, 59):
                self.assert_size_near(raw, index, 54, 42)
            for index in (0, 71):
                self.assert_size_near(raw, index, 20, 16)
            self.assertFalse((dest / "original.mp4").exists())

    def test_preview_includes_the_selected_webcam_entrance(self):
        with tempfile.TemporaryDirectory(dir=TESTS) as work:
            folder = Path(work)
            source, _ = self.make_source(folder, 30)
            plan = folder / "plan.json"
            plan.write_text(json.dumps({"episodes": [{"id": "zoom", "keep": [
                {"in": 0.2, "out": 3.8, "kind": "watch"},
            ], "webcams": [webcam(1, 1.9, enter=0.3, exit=0.2)]}]}), encoding="utf-8")
            destination = folder / "preview"
            preview_zoom(SimpleNamespace(source=source, plan=plan, episode="zoom", audio_track=0, source_time=0.8,
                                         context=0, folder=destination), self.tools)
            self.assert_size_near(self.decode(destination / "original.mp4"), 4, 20, 16)
            self.assert_size_near(self.decode(destination / "zoom.mp4"), 4, 34, 27)


if __name__ == "__main__":
    unittest.main()
