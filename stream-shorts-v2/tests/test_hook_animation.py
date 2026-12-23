from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from dialogue import hook_cues


class HookAnimationTests(unittest.TestCase):
    def setUp(self):
        self.style = {"text": "Самолёт полетел сам", "style": "outline", "position": "top",
                      "typeface": "headline", "animation": "rise-fade"}
        self.cuts = [
            {"at": 0, "in": 100, "out": 108, "game": [None, [0, 420]]},
            {"at": 8, "in": 600, "out": 802, "game": [None, [0, 601]]},
        ]

    def test_title_design_and_animation_survive_a_layout_change(self):
        cues = hook_cues(self.style, self.cuts, 210, lambda value: round(value * 60))
        self.assertEqual([(cue.get("typeface"), cue.get("animation"), cue.get("animation_frames")) for cue in cues],
                         [("headline", "rise-fade", 120), ("headline", "rise-fade", 120)])

    def test_fades_at_both_ends_with_a_steady_middle(self):
        from hook_effect import animation_keys, animated_value

        cue = {"in": 0, "out": 120, "animation": "rise-fade", "animation_frames": 120}
        keys = animation_keys(cue)
        self.assertEqual(animated_value(keys, 0), (24, 0))
        self.assertGreater(animated_value(keys, 8)[1], 0)
        self.assertLess(animated_value(keys, 8)[1], 100)
        self.assertEqual(animated_value(keys, 25), (0, 100))
        self.assertEqual(animated_value(keys, 99), (0, 100))
        self.assertGreater(animated_value(keys, 112)[1], 0)
        self.assertLess(animated_value(keys, 112)[1], 100)
        self.assertEqual(animated_value(keys, 119), (-14, 0))

    def test_second_panel_starts_at_the_global_opacity(self):
        from hook_effect import animation_keys, animated_value

        first, second = hook_cues(self.style, self.cuts, 210, lambda value: round(value * 60))
        full = {**first, "out": 120}
        self.assertEqual(animated_value(animation_keys(second), 0), animated_value(animation_keys(full), 8))


if __name__ == "__main__":
    unittest.main()
