from argparse import Namespace
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from dialogue import caption_graphics, model_words, spoken_captions, word_spans


def gigaam(*words):
    return {"engine": "gigaam", "segments": [{"words": [
        {"start": start, "end": end, "text": text} for start, end, text in words
    ]}]}


def cues(text, transcript, *, review=None, timing=None, cuts=None):
    row = [2.78, 4.0, text]
    if timing is not None:
        row.append(timing)
    if cuts is None:
        cuts = [{"in": 162, "out": 270, "at": 0, "game": [None, [0, 420]]}]
    kwargs = {} if review is None else {"review": review}
    return caption_graphics({"captions": [row]}, cuts, [transcript], lambda time: round(time * 60), **kwargs)


class CaptionWordTests(unittest.TestCase):
    def test_partial_patch(self):
        row = [2.78, 4.0, "Кто такой Магнум Опус?"]
        words = model_words(gigaam(
            (2.80, 2.90, "кто"), (2.92, 3.02, "такой"), (3.15, 3.32, "магнум"), (3.40, 3.72, "опус"),
        ))
        times = [word[0] for word in words]
        auto, _ = word_spans(row, words, times)
        patch = {"patch": [[1, 2.95, 3.10]]}
        patched, issues = word_spans([*row, patch], words, times)
        self.assertEqual(patched[1], (2.95, 3.10, 1))
        self.assertEqual(patched[:1] + patched[2:], auto[:1] + auto[2:])
        self.assertEqual(issues, [])
        self.assertEqual(word_spans([*row, []], words, times), ([], []))
        self.assertEqual(list(spoken_captions({"captions": [[*row, patch]]})), [[*row, patch]])
        for invalid in (
            [[1, 2.95, 3.02], [1, 3.04, 3.10]],
            [[1, 2.85, 3.10]],
            [[1, 3.73, 3.90]],
            [[1, 2.70, 2.79]],
        ):
            with self.subTest(patch=invalid), self.assertRaises(ValueError):
                word_spans([*row, {"patch": invalid}], words, times)

    def test_partial_patch_keeps_warnings_for_other_words(self):
        review = []
        rendered = cues("Кто такой Магнум Опус?", gigaam(
            (2.80, 2.89, "кто"), (3.55, 3.83, "опус"),
        ), review=review, timing={"patch": [[1, 2.95, 3.16]]})
        self.assertEqual([cue["active"] for cue in rendered if cue["active"] is not None], [0, 1, 3])
        self.assertTrue(all(cue["text"] == "Кто такой Магнум Опус?" for cue in rendered))
        self.assertEqual([(issue["word"], issue["reason"]) for issue in review], [("Магнум", "unmatched")])

    def test_partial_patch_changes_picture_revision_and_preserves_srt(self):
        from rendering import revision_inputs, srt_text
        from shorts import frame_at, normalize

        row = [2.78, 4.0, "Кто такой Магнум Опус?"]
        recipe = {
            "id": "test", "title": "Title", "description": "Description", "captions": [row],
            "cuts": [{"in": 2.7, "out": 4.5, "game": [0, 0, 1080, 1080], "webcam": None}],
        }
        source = {"frames": 270, "width": 1920, "height": 1080, "audio_track": 0}
        transcript = gigaam((2.8, 2.89, "кто"), (2.92, 3.02, "такой"),
                            (3.15, 3.32, "магнум"), (3.40, 3.72, "опус"))

        def revision(plan):
            manifest = normalize(plan, source)
            manifest.update(audio=[], censors=[])
            manifest["caption_graphics"] = caption_graphics(plan, manifest["cuts"], [transcript], frame_at)
            inputs = revision_inputs(Path("source.mp4"), manifest, plan, None, "auto", source_stamp="fixture")
            return srt_text(manifest), inputs

        auto_srt, auto = revision(recipe)
        patch_srt, patched = revision({**recipe, "captions": [[*row, {"patch": [[1, 2.95, 3.10]]}]]})
        self.assertIn(row[2], patch_srt)
        self.assertEqual(patch_srt, auto_srt)
        self.assertNotEqual(patched["picture"], auto["picture"])
        self.assertEqual(patched["sound"], auto["sound"])
        with self.assertRaises(ValueError):
            normalize({**recipe, "captions": [[*row, {"patch": [[4, 2.95, 3.10]]}]]}, source)

    def test_caption_audit_checks_phrase_coverage_in_each_timing_mode(self):
        from caption_audit import audit

        row = [2.78, 4.0, "Кто такой Магнум Опус?"]
        cuts = [{"in": 2.7, "out": 4.5}]
        transcript = gigaam(
            (2.8, 2.89, "кто"), (2.92, 3.02, "такой"), (3.15, 3.32, "магнум"), (3.40, 3.72, "опус"),
            (4.1, 4.2, "дальше"),
        )
        transcript["segments"][0].update(start=2.8, end=4.2)

        with TemporaryDirectory() as temp:
            source = Path(temp, "source.mp4").resolve()
            source.touch()
            asr = Path(temp, "asr.json")
            asr.write_text(json.dumps({**transcript, "source": str(source), "ranges": cuts}), encoding="utf-8")
            plan = Path(temp, "plan.json")
            args = Namespace(source=source, plan=plan, asr=[asr], audio_track=0)

            reviewed = [[1, 2.95, 3.10]]
            timing_fields = {"automatic": [], "manual": [reviewed], "white": [[]], "patch": [{"patch": reviewed}]}
            for mode, timing_field in timing_fields.items():
                with self.subTest(mode=mode):
                    recipe = {"cuts": cuts, "captions": [[*row, *timing_field]]}
                    plan.write_text(json.dumps(recipe), encoding="utf-8")
                    with redirect_stdout(StringIO()) as output:
                        audit(args)
                    self.assertEqual(json.loads(output.getvalue()), {
                        "gigaam": [{"cut": 1, "in": 4.1, "out": 4.2, "text": "дальше"}],
                    })

    def test_one_gigaam_transcript_is_enough(self):
        rendered = cues("Он взял рычаг.", gigaam(
            (2.80, 2.84, "он"), (3.02, 3.13, "взял"), (3.22, 3.50, "рычаг"),
        ))
        self.assertEqual([cue["active"] for cue in rendered if cue["active"] is not None], [0, 1, 2])
        first = next(cue for cue in rendered if cue["active"] == 0)
        self.assertEqual((first["in"], first["out"]), (6, 19))

    def test_pause_holds_word_until_next_start_and_last_until_phrase_end(self):
        rendered = cues("Вот оно!", gigaam((2.80, 2.89, "вот"), (3.51, 3.83, "оно")))
        self.assertEqual([(c["in"], c["out"], c["active"]) for c in rendered],
                         [(5, 6, None), (6, 49, 0), (49, 78, 1)])

    def test_joined_caption_word_has_source_boundary(self):
        rendered = cues("Это робоголос.", gigaam(
            (2.82, 2.89, "это"), (3.02, 3.25, "робо"), (3.27, 3.54, "голос"),
        ))
        self.assertTrue(any(cue["active"] == 1 and cue["in"] == 19 and cue["out"] >= 50 for cue in rendered))

    def test_word_absent_from_the_only_transcript_stays_white(self):
        rendered = cues("Ставь блок.", gigaam((3.0, 3.37, "блок")))
        self.assertEqual([cue["active"] for cue in rendered if cue["active"] is not None], [1])

    def test_short_enclosed_gap_recovers_missing_word_without_white_flash(self):
        rendered = cues("Он точно выжил?", gigaam(
            (2.80, 2.85, "он"), (2.87, 2.97, "прям"), (3.02, 3.40, "выжил"),
        ))
        active = [cue for cue in rendered if cue["active"] is not None]
        self.assertEqual([cue["active"] for cue in active], [0, 1, 2])
        self.assertEqual(active[0]["out"], active[1]["in"])
        self.assertEqual(active[1]["out"], active[2]["in"])

    def test_fast_word_on_same_frame_is_preserved_in_order(self):
        rendered = cues("Он взял рычаг.", gigaam(
            (2.800, 2.804, "он"), (2.805, 2.87, "взял"), (2.89, 3.30, "рычаг"),
        ))
        active = [cue for cue in rendered if cue["active"] is not None]
        self.assertEqual([cue["active"] for cue in active], [0, 1, 2])
        self.assertEqual((active[0]["in"], active[0]["out"], active[1]["in"]), (6, 7, 7))

    def test_uncertain_long_gap_is_reported_at_its_kept_timeline_interval(self):
        review = []
        rendered = cues("Вот теперь оно!", gigaam((2.80, 2.89, "вот"), (3.51, 3.83, "оно")), review=review)
        self.assertEqual([cue["active"] for cue in rendered if cue["active"] is not None], [0, 2])
        self.assertEqual([(issue["word"], issue["in"], issue["out"], issue["reason"]) for issue in review],
                         [("теперь", 11, 49, "unmatched")])

    def test_short_word_on_layout_cut_gets_a_frame_and_does_not_restart_the_next_word(self):
        cuts = [{"in": 162, "out": 169, "at": 0, "game": [None, [0, 420]]},
                {"in": 169, "out": 240, "at": 7, "game": [None, [0, 104]]}]
        rendered = cues("Он взял рычаг.", gigaam(
            (2.800, 2.804, "он"), (2.805, 2.87, "взял"), (2.89, 3.30, "рычаг"),
        ), cuts=cuts)
        self.assertEqual([(cue["in"], cue["out"], cue["active"]) for cue in rendered if cue["active"] is not None],
                         [(6, 7, 0), (7, 11, 1), (11, 78, 2)])

    def test_manual_intervals_are_authoritative_including_an_explicit_white_phrase(self):
        transcript = gigaam((2.80, 2.85, "он"), (2.89, 3.05, "точно"), (3.15, 3.40, "выжил"))
        review = []
        rendered = cues("Он точно выжил?", transcript, timing=[(1, 3.00, 3.10)], review=review)
        self.assertEqual([(cue["in"], cue["out"], cue["active"]) for cue in rendered if cue["active"] is not None],
                         [(18, 78, 1)])
        self.assertEqual(review, [])
        self.assertTrue(all(cue["active"] is None for cue in cues("Он точно выжил?", transcript, timing=[])))

    def test_word_beyond_caption_is_not_reused(self):
        rendered = cues("Назад!", gigaam((4.15, 4.29, "назад")))
        self.assertEqual([cue["active"] for cue in rendered], [None])

    def test_manual_onsets_control_the_handoff(self):
        rendered = cues("Вот оно!", gigaam(), timing=[(0, 2.80, 2.82), (1, 3.51, 3.53)])
        self.assertEqual([(c["in"], c["out"], c["active"]) for c in rendered],
                         [(5, 6, None), (6, 49, 0), (49, 78, 1)])

    def test_subframe_word_at_a_rounded_phrase_start_still_gets_an_accent(self):
        rendered = caption_graphics({"captions": [[.010, .8, "Вот", [[0, .010, .015]]]]},
                                    [{"in": 0, "out": 60, "at": 0, "game": [None, [0, 0]]}],
                                    [], lambda t: round(t * 60))
        self.assertEqual([(c["in"], c["out"], c["active"]) for c in rendered], [(1, 48, 0)])

    def test_cut_inside_the_same_spoken_word_fires_the_spring_once(self):
        rendered = caption_graphics({"captions": [[.5, 1.5, "Вот", [[0, .5, 1.25]]]]},
                                    [{"in": 0, "out": 60, "at": 0, "game": [None, [0, 0]]},
                                     {"in": 61, "out": 120, "at": 60, "game": [None, [0, 0]]}],
                                    [], lambda t: round(t * 60))
        self.assertEqual([(c["in"], c["out"], c["active"]) for c in rendered], [(30, 89, 0)])

    def test_cut_into_a_pause_starts_again_with_a_white_phrase(self):
        cuts = [{"in": 162, "out": 171, "at": 0, "game": [None, [0, 420]]},
                {"in": 174, "out": 240, "at": 9, "game": [None, [0, 420]]}]
        rendered = cues("Вот оно!", gigaam((2.80, 2.84, "вот"), (3.03, 3.40, "оно")), cuts=cuts)
        self.assertEqual([(c["in"], c["out"], c["active"]) for c in rendered],
                         [(5, 6, None), (6, 9, 0), (9, 17, None), (17, 75, 1)])


if __name__ == "__main__":
    unittest.main()
