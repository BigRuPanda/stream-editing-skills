import io
import sys
import unittest
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "stream-core"))


class BatchTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.out = self.enterContext(redirect_stdout(io.StringIO()))
        self.err = self.enterContext(redirect_stderr(io.StringIO()))
        self.enterContext(patch.object(sys, "path", [str(ROOT / name / "scripts") for name in (
            "stream-highlights-with-thumbnails-v2", "stream-highlights-v2", "stream-shorts-v2")] + sys.path))

    def test_middle_failure(self):
        from stream_core.batch import run_items
        sent = []

        def send(key):
            if key == "b":
                raise ValueError("invalid project")
            sent.append(key)

        states = run_items(["a", "b", "c"], send)
        self.assertEqual(states, {"a": "ready", "b": "blocked", "c": "ready"})
        self.assertEqual(sent, ["a", "c"])
        self.assertIn("blocked b: invalid project", self.err.getvalue())

    def test_shared_failure(self):
        import stream_edit as edit
        media = self.root / "shared.wav"
        media.write_bytes(b"old")
        source = self.root / "source.mp4"
        source.write_bytes(b"source")
        episodes = [{"id": key, "overlays": [{"path": media.name}] if key in "ac" else []}
                    for key in "abcd"]
        edit.write_json(self.root / "timeline.json", {
            "version": 3, "episodes": episodes, "source": {"path": source.name, "signature": edit.signature(source)},
            "audio": {}, "assets": {media.name: {"path": media.name, "signature": edit.signature(media)}}})
        media.write_bytes(b"bad")
        with patch.object(sys, "argv", ["stream_edit.py", "render", str(self.root)]), \
                patch.object(edit, "render") as render, self.assertRaisesRegex(ValueError, "Не готовы — a, c"):
            edit.main()
        self.assertEqual([call.args[5]["id"] for call in render.call_args_list], ["b", "d"])

    def prepare_fixture(self):
        import stream_edit as edit
        media = self.root / "broken.wav"
        media.write_bytes(b"input")
        source = self.root / "source.mp4"
        source.write_bytes(b"source")
        info = dict(fps="60", audio_channels=2, audio_sample_rate=48000, needs_audio_extract=False,
                    audio_duration=200000/60, video_index=0, width=1920, height=1080, frames=200000)
        plan = self.root / "plan.json"
        bundle = self.root / "bundle"
        episodes = []
        for i, key in enumerate("abcd"):
            at = i * 700
            overlay = dict(kind="music", file=media.name, at=0, duration=5, gain_db=-12, **{"in": 0})
            episodes.append(dict(id=key, title=key, titles=["one", "two", "three"], tags=["tag"],
                                 chapters=[dict(source=at, title=key)], description=key,
                                 keep=[{"in": at, "out": at + 610, "kind": "talk"}],
                                 overlays=[overlay] if key in "bc" else []))
        return source, plan, bundle, info, episodes

    def test_prepare_ignores_unselected_replays_and_blocks_only_their_owner(self):
        import stream_edit as edit
        source, plan, bundle, info, episodes = self.prepare_fixture()
        for episode in episodes:
            episode["overlays"] = []
        episodes[1]["replays"] = [{"in": 700, "out": 701}]
        edit.write_json(plan, dict(episodes=episodes, watch=[]))
        for name, options, expected in (("single", ["--episode", "a"], ["a"]),
                                        ("all", [], ["a", "c", "d"])):
            output = bundle / name
            command = ["stream_edit.py", "prepare", *map(str, (source, plan, output)), *options]
            with self.subTest(name=name), patch.object(sys, "argv", command), \
                    patch.object(edit, "inspect_source", return_value=info):
                if options:
                    edit.main()
                else:
                    with self.assertRaisesRegex(ValueError, "blocked b: Remove replays"):
                        edit.main()
                result = edit.load_json(output / "timeline.json")
                self.assertEqual([ep["id"] for ep in result["episodes"]], expected)

    def test_prepare_skips_consumers_of_failed_audio(self):
        import stream_edit as edit
        source, plan, bundle, info, episodes = self.prepare_fixture()
        edit.write_json(plan, dict(episodes=episodes, watch=[]))
        with patch.object(sys, "argv", ["stream_edit.py", "prepare", *map(str, (source, plan, bundle)),
                                        "--audio-library", str(self.root)]), \
                patch.object(edit, "inspect_source", return_value=info), \
                patch.object(edit.MediaTools, "prepare_audio", side_effect=ValueError("broken audio")) as prep, \
                self.assertRaisesRegex(ValueError, "Не готовы — b, c"):
            edit.main()
        result = edit.load_json(bundle / "timeline.json")
        self.assertEqual([ep["id"] for ep in result["episodes"]], ["a", "d"])
        self.assertEqual(result["assets"], {})
        self.assertEqual(prep.call_count, 1)

    def test_cuda_failure_rechecks_on_cpu(self):
        import stream_edit as edit
        import review_mutes
        config = self.root / "config.json"
        config.write_text("{}")
        args = SimpleNamespace(runtime_config=config, asr_device="cuda", audio_track=0)
        with patch.object(review_mutes, "review_mutes", side_effect=[RuntimeError("GigaAM (cuda): unavailable"),
                                                                   {"word": "ok"}]) as review:
            with ExitStack() as stack:
                check = edit.mute_checker(stack, args, None, self.root, 48000)
                self.assertEqual(check("a", [{"id": "word"}], []), {"word": "ok"})
        self.assertEqual(review.call_count, 2)
        self.assertEqual([call.args[7] for call in review.call_args_list], ["cuda", "cpu"])

    def test_shorts_command_continues(self):
        import shorts
        argv = ["shorts.py", "render", "--source", "source", "--selection", "selection", "--out", str(self.root), "--jobs", "1"]
        for key in "abc":
            plan = self.root / f"{key}.json"
            shorts.write_json(plan, {"id": key})
            argv += ["--plan", str(plan)]
        calls = []

        def render(args, runtime):
            calls.append(args.plan.stem)
            if args.plan.stem == "b":
                raise ValueError("bad plan")

        with patch.object(sys, "argv", argv), patch.object(shorts, "Runtime"), \
                patch.object(shorts, "render", side_effect=render), self.assertRaisesRegex(ValueError, "b"):
            shorts.main()
        self.assertEqual(calls, ["a", "b", "c"])

    def delivery_fixture(self):
        import stream_edit as edit
        scratch = self.root / "scratch"
        scratch.mkdir()
        (scratch / "draft.txt").write_text("fixture")
        source = self.root / "source.mp4"
        source.write_bytes(b"source")
        episodes = []
        for i, key in enumerate("abc"):
            episodes.append(dict(id=key, title=key, frames=100, clips=[{"in": i * 100}], overlays=[]))
            for suffix in (".mp4", ".prproj", ".youtube.txt"):
                if key != "b" or suffix != ".mp4":
                    (self.root / (key + suffix)).write_bytes(b"test")
        edit.write_json(self.root / "timeline.json", {
            "version": 3, "episodes": episodes, "source": {"path": source.name, "signature": edit.signature(source)},
            "audio": {}, "assets": {}, "fps": "60"})

    def test_bad_fps_only_blocks_its_bundle(self):
        import finish_run
        import stream_edit as edit
        self.delivery_fixture()
        source_map = edit.load_json(self.root / "timeline.json")
        source_map["source"]["path"] = str(self.root / "source.mp4")
        bad, good = self.root / "bad", self.root / "good"
        for bundle, episode in zip((bad, good), source_map["episodes"][:2], strict=True):
            bundle.mkdir()
            for suffix in (".mp4", ".prproj", ".youtube.txt"):
                (bundle / (episode["id"] + suffix)).write_bytes(b"fixture")
        edit.write_json(good / "timeline.json", {**source_map, "episodes": [source_map["episodes"][1]]})
        argv = ["finish_run.py", "report", str(self.root), "--bundle", str(bad), "--bundle", str(good)]
        for fps in ("1/0", "0", "-24"):
            edit.write_json(bad / "timeline.json", {**source_map, "episodes": [source_map["episodes"][0]], "fps": fps})
            with self.subTest(fps=fps), patch.object(finish_run, "check_episode", create=True), \
                    patch.object(sys, "argv", argv), redirect_stdout(io.StringIO()) as table:
                with self.assertRaisesRegex(ValueError, "blocked a: Invalid FPS"):
                    finish_run.main()
                self.assertIn("/good/b.mp4", table.getvalue())
                self.assertNotIn("/bad/a.mp4", table.getvalue())
                self.assertFalse(list(self.root.glob(".stream-highlights-cleanup-*.json")))

    def test_bad_asset_path_only_blocks_its_consumer(self):
        import finish_run
        import stream_edit as edit
        self.delivery_fixture()
        (self.root / "b.mp4").write_bytes(b"test")
        path = self.root / "timeline.json"
        timeline = edit.load_json(path)
        timeline["episodes"][1]["overlays"] = [{"path": "bad"}]
        timeline["assets"]["bad"] = {"path": None}
        edit.write_json(path, timeline)
        with patch.object(finish_run, "check_episode", create=True), \
                patch.object(sys, "argv", ["finish_run.py", "report", str(self.root), "--bundle", str(self.root)]), \
                self.assertRaisesRegex(ValueError, "Не готовы — b[.]"):
            finish_run.main()
        for key in "ac":
            self.assertIn(f"/{key}.mp4", self.out.getvalue())
        self.assertNotIn("/b.mp4", self.out.getvalue())
        self.assertFalse(list(self.root.glob(".stream-highlights-cleanup-*.json")))
        scope = dict(run=str(self.root), bundles=[str(self.root)], source=None, keep=[], jobs=[])
        with patch.object(finish_run, "check_episode", create=True), self.assertRaisesRegex(ValueError, "blocked b"):
            finish_run.scan(scope)

    def test_cleanup_protects_unused_assets_from_the_timeline(self):
        import finish_run
        import stream_edit as edit
        self.delivery_fixture()
        (self.root / "b.mp4").write_bytes(b"test")
        path = self.root / "timeline.json"
        timeline = edit.load_json(path)
        timeline["assets"]["unused"] = {"path": "scratch/draft.txt"}
        edit.write_json(path, timeline)
        scope = dict(run=str(self.root), bundles=[str(self.root)], source=None, keep=[], jobs=[])
        with patch.object(finish_run, "check_episode", create=True):
            rows, files = finish_run.scan(scope)
        self.assertEqual(len(rows), 3)
        self.assertEqual(files, {})

    def test_delivery_partial_and_cleanup_fail_closed(self):
        import finish_run
        self.delivery_fixture()
        with patch.object(finish_run, "check_episode", create=True), \
                patch.object(sys, "argv", ["finish_run.py", "report", str(self.root), "--bundle", str(self.root)]), \
                self.assertRaisesRegex(ValueError, "b"):
            finish_run.main()
        for key in "ac":
            self.assertIn(f"/{key}.mp4", self.out.getvalue())
        self.assertNotIn("/b.mp4", self.out.getvalue())
        self.assertFalse(list(self.root.glob(".stream-highlights-cleanup-*.json")))

    def test_release_excludes_broken_rows(self):
        import editorial
        data = {"run_id": "test", "source": "source", "frames": 60, "audio_track": 0}
        data["revisions"] = []
        selection = {key: {"id": key, "purpose": "story", "number": 1} for key in "abcd"}
        handoff = self.root / "handoff.json"
        report = {"clips": []}
        for key in selection:
            folder = self.root / key / "v001"
            row = {"id": key, "package": str(folder)}
            report["clips"].append(row)
            if key == "b":
                continue
            if key == "c":
                row.update(status="blocked", reason="not approved")
            folder.mkdir(parents=True)
            editorial.write_json(folder / "timeline.json", {
                "id": key, "editorial": {"run_id": "test", "clip": selection[key]},
                "source": {"path": "source", "frames": 60, "audio_track": 0}})
            for name in (key + ".mp4", key + ".prproj", "media", "edit.json", "subtitles.srt", "publication.txt"):
                (folder / name).write_bytes(b"fixture")
            from stream_core.package import seal,bind_acceptance
            seal(folder,key,dict(movie=folder/(key+'.mp4')))
            bind_acceptance(folder,key,dict(id=key,version=1,run_id='test',decision='d'*64),
                            dict(id=key,version=1,run_id='test',approved=['final'],pending=[],status='ok'))
        with patch.object(editorial, "active", return_value=selection), \
                patch("rendering.check_short"), patch.object(editorial, "check_publication"), \
                self.assertRaisesRegex(ValueError, "b, c"):
            editorial.release(data, report, self.root, handoff)
        self.assertEqual([(row["number"], row["id"]) for row in editorial.read_json(handoff)["rows"]],
                         [(1, "a"), (2, "d")])

    def test_bad_cover_excluded_from_both_sheets(self):
        import thumbnails
        episodes = []
        bundle = self.root / "bundle"
        bundle.mkdir()
        for key in "abc":
            episodes.append({"id": key, "frames": 600, "clips": [{"in": 0, "out": 600}]})
            draft = self.root / "scratch" / "previews" / key
            draft.mkdir(parents=True)
            image = draft / "cover.jpg"
            image.write_bytes(key.encode())
            thumbnails.write_json(draft / "proof.json", {
                "episode": key, "fps": "60", "source_signature": "same",
                "sha256": "bad" if key == "b" else thumbnails.sha256(image),
                "frames": {"scene": 0, "detail": None}, "evidence": []})
        thumbnails.write_json(bundle / "timeline.json", {"fps": "60", "source": {"signature": "same"},
                                                        "episodes": episodes})
        from stream_core.package import seal
        base = {"timeline.json": bundle / "timeline.json"}
        for key in "abc":
            seal(bundle, key, base)
        sheets = {}

        def draw(command, manifest, dest):
            sheets[command] = thumbnails.load_json(manifest)
            dest.write_bytes(b"sheet")

        args = SimpleNamespace(run=self.root, bundle=[bundle], source=None)
        rows = [(i, key, f"| {key} |") for i, key in enumerate("abc")]
        with patch.object(thumbnails, "delivery", return_value=(rows, set())), \
                patch.object(thumbnails, "canvas", side_effect=draw), \
                patch.object(thumbnails, "package_files", return_value=(thumbnails.load_json(bundle / "timeline.json"),
                                                                       None, None), create=True), \
                patch.object(thumbnails, "episode_files", return_value=base), self.assertRaisesRegex(ValueError, "b"):
            thumbnails.finish(args)
        self.assertEqual([x["episode"] for x in sheets["duration-check"]], ["a", "c"])
        self.assertEqual([Path(x).parent.name for x in sheets["overview"]], ["a", "c"])
        self.assertFalse((bundle / "b.thumbnail.jpg").exists())
        self.assertTrue((bundle / "c.thumbnail.jpg").is_file())

    def test_conflict_prevents_all_output(self):
        from stream_core.batch import run_items
        sent = []
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            run_items(["a", "b", "a"], sent.append)
        self.assertEqual(sent, [])

    def test_unexpected_error_is_not_swallowed(self):
        from stream_core.batch import run_items
        with self.assertRaises(AssertionError):
            run_items(["a"], lambda key: self.fail(key))
        with self.assertRaises(ZeroDivisionError):
            run_items(["a"], lambda key: 1 / 0)

    def test_shorts_cuda_review_rechecks_on_cpu_only_in_auto(self):
        import shorts
        from unittest.mock import Mock
        cause = RuntimeError("GigaAM (cuda): unavailable")
        failure = ValueError(str(cause))
        failure.__cause__ = cause
        runtime = Mock()
        runtime.censor.side_effect = [failure, ("checked", "ok"), failure]
        self.assertEqual(shorts.check_speech(runtime, "a", "auto", self.root), ("checked", "ok"))
        self.assertEqual([call.args[-1] for call in runtime.censor.call_args_list], ["auto", "cpu"])
        with self.assertRaisesRegex(ValueError, "cuda"):
            shorts.check_speech(runtime, "b", "cuda", self.root)
        self.assertEqual(runtime.censor.call_count, 3)
