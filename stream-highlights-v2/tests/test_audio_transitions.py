import sys
import unittest
from fractions import Fraction
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from audio_transitions import compile_audio_transitions


class AudioTransitionTests(unittest.TestCase):
    def setUp(self):
        self.clips = [
            {"in": 0, "out": 30, "at": 0, "kind": "game"},
            {"in": 60, "out": 90, "at": 30, "kind": "game"},
        ]
        self.crossfade = {"kind": "crossfade", "source": 60, "duration": 2880,
                          "handles": [(48000, 49440), (94560, 96000)]}
        self.j_cut = {"kind": "j_cut", "source": 60, "duration": 14400,
                      "handles": [(81600, 96000)]}

    def compile(self, *requests, **safety):
        return compile_audio_transitions(self.clips, 30, requests, **safety)

    def test_crossfade_mixes_both_sources_and_preserves_picture_sync(self):
        result = self.compile(self.crossfade)

        self.assertEqual(result["source_audio"], [
            {"in": 0, "out": 49440, "at": 0, "fade_out": 2880},
            {"in": 97440, "out": 144000, "at": 49440},
        ])
        self.assertEqual(result["source_audio_alt"], [
            {"in": 94560, "out": 97440, "at": 46560, "fade_in": 2880},
        ])
        report, = result["audio_transition_report"]
        self.assertEqual((report["status"], report["at"], report["cut"], report["end"]),
                         ("applied", 46560, 48000, 49440))

    def test_j_cut_leads_with_the_original_preroll(self):
        result = self.compile(self.j_cut)

        self.assertEqual(result["source_audio"], [
            {"in": 0, "out": 36480, "at": 0, "fade_out": 2880},
            {"in": 96000, "out": 144000, "at": 48000},
        ])
        self.assertEqual(result["source_audio_alt"], [
            {"in": 81600, "out": 96000, "at": 33600, "fade_in": 2880},
        ])
        report, = result["audio_transition_report"]
        self.assertEqual((report["status"], report["at"], report["cut"], report["end"]),
                         ("applied", 33600, 48000, 48000))

    def assert_skipped(self, result, reason):
        self.assertEqual(set(result), {"audio_transition_report"})
        report, = result["audio_transition_report"]
        self.assertEqual((report["status"], report["reason"]), ("skipped", reason))

    def test_preroll_requires_positive_evidence_for_every_sample(self):
        request = dict(self.j_cut, handles=[(81601, 96000)])
        self.assert_skipped(self.compile(request), "unverified_source_handle")

    def test_crossfade_requires_both_deleted_handles(self):
        request = dict(self.crossfade, handles=[(94560, 96000)])
        self.assert_skipped(self.compile(request), "unverified_source_handle")

    def test_j_cut_avoids_a_known_word_in_removed_source(self):
        self.assert_skipped(self.compile(self.j_cut, blocked_source=[(85000, 86000)]),
                            "protected_source")

    def test_j_cut_avoids_any_existing_word_gap_in_edited_audio(self):
        source = [{"in": 0, "out": 35500, "at": 0}, {"in": 36000, "out": 48000, "at": 36000},
                  {"in": 96000, "out": 144000, "at": 48000}]
        mark = {"at": 35500, "end": 36000, "in": 35500, "out": 36000,
                "word_in": 35000, "word_out": 36500}
        self.assert_skipped(self.compile(self.j_cut, source_audio=source, censors=[mark]), "protected_censor")

    def test_preserves_an_existing_mute_far_from_the_join(self):
        source = [{"in": 0, "out": 1000, "at": 0}, {"in": 2000, "out": 48000, "at": 2000},
                  {"in": 96000, "out": 144000, "at": 48000}]
        mark = {"at": 1000, "end": 2000, "in": 1000, "out": 2000,
                "word_in": 700, "word_out": 2900}

        result = self.compile(self.j_cut, source_audio=source, censors=[mark])

        self.assertEqual(result["source_audio"][0], {"in": 0, "out": 1000, "at": 0})
        self.assertEqual(result["source_audio"][1], {"in": 2000, "out": 36480, "at": 2000, "fade_out": 2880})
        self.assertEqual(source[1]["out"], 48000)

    def test_keeps_intentionally_empty_source_audio_silent(self):
        self.assert_skipped(self.compile(self.j_cut, source_audio=[]), "insufficient_retained_audio")

    def test_protected_watch_and_excerpt_keep_their_audio(self):
        for kind in ("watch", "watch-excerpt"):
            with self.subTest(kind=kind):
                self.clips[0]["kind"] = kind
                self.assert_skipped(self.compile(self.crossfade), "protected_clip")

    def test_contiguous_source_does_not_create_an_audio_transition(self):
        self.clips[0]["out"] = self.clips[1]["in"] = 30
        self.assert_skipped(self.compile(dict(self.crossfade, source=30)), "not_a_discontinuous_join")

    def test_preroll_does_not_extend_outside_the_removed_source_gap(self):
        self.clips[1].update({"in": 35, "out": 65})
        request = dict(self.j_cut, source=35, handles=[(0, 100000)])
        self.assert_skipped(self.compile(request), "insufficient_source_handle")

    def test_overlapping_transitions_leave_one_clean_edit(self):
        self.clips[1]["out"] = 66
        self.clips.append({"in": 120, "out": 150, "at": 36, "kind": "game"})
        second = dict(self.j_cut, source=120, duration=9120, handles=[(182880, 192000)])

        result = self.compile(second, self.crossfade)

        self.assertEqual(len(result["source_audio_alt"]), 1)
        first, second = result["audio_transition_report"]
        self.assertEqual((first["source"], first["status"], second["source"], second["reason"]),
                         (60, "applied", 120, "overlapping_transition"))

    def test_fractional_fps_preserves_compiled_sample_offsets(self):
        clips = [{"in": 1, "out": 2, "at": 0, "kind": "game"},
                 {"in": 8, "out": 12, "at": 1, "kind": "game"}]
        request = dict(self.crossfade, source=8, handles=[(3204, 4644), (11373, 12813)])
        result = compile_audio_transitions(clips, Fraction(30000, 1001), [request])

        self.assertEqual(result["source_audio"], [
            {"in": 1602, "out": 4644, "at": 0, "fade_out": 2880},
            {"in": 14253, "out": 19219, "at": 3042},
        ])
        self.assertEqual(result["source_audio_alt"], [
            {"in": 11373, "out": 14253, "at": 162, "fade_in": 2880},
        ])

    def test_legacy_episode_without_requests_does_not_change_representation(self):
        self.assertEqual(self.compile(), {})


if __name__ == "__main__":
    unittest.main()
