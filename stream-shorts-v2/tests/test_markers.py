from pathlib import Path
import sys
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0, str(SCRIPTS))


GEOMETRY = [[10, 20, 100, 100], [40, 100, 200, 200]]


def cut(start, end, at=0, **changes):
    return {'in': start, 'out': end, 'at': at, 'game': GEOMETRY, 'insets': [], **changes}


def marker(start, end, points, **changes):
    return {'in': start / 60, 'out': end / 60, 'layer': 'game', 'shape': 'ring',
            'points': [[frame / 60, x, y] for frame, x, y in points], **changes}


def normalize(markers, cuts):
    from markers import normalize_markers
    from shorts import frame_at

    return normalize_markers({'markers': markers}, cuts, frame_at)


class MarkerTests(unittest.TestCase):
    def test_stationary_point_maps_into_the_game_crop(self):
        [cue] = normalize([marker(1, 4, [(1, 35, 45)])], [cut(0, 6)])
        self.assertEqual(cue, {'in': 1, 'out': 4, 'positions': [[90, 150]] * 3,
                               'shape': 'ring', 'size': 38, 'lane': 0})

    def test_moving_point_remaps_each_retained_cut_without_sampling_the_gap(self):
        cues = normalize([marker(1, 9, [(0, 10, 20), (9, 100, 110)])], [
            cut(0, 4), cut(6, 10, 4, game=[[20, 20, 100, 100], [40, 300, 200, 200]])])
        self.assertEqual([(cue['in'], cue['out'], cue['positions']) for cue in cues], [
            (1, 4, [[60, 120], [80, 140], [100, 160]]),
            (4, 7, [[140, 420], [160, 440], [180, 460]]),
        ])

    def test_points_interpolate_between_subframe_source_times(self):
        [cue] = normalize([marker(1, 3, [(0.5, 20, 30), (2.5, 40, 50)])], [cut(0, 6)])
        self.assertEqual(cue['positions'], [[70, 130], [90, 150]])

    def test_inset_marker_uses_source_coordinates_and_disappears_between_insets(self):
        insets = [
            {'in': 2, 'out': 5, 'geometry': [[390, 100, 20, 10], [50, 110, 40, 20]]},
            {'in': 6, 'out': 8, 'geometry': [[390, 100, 25, 10], [120, 110, 75, 30]]},
        ]
        cues = normalize([marker(0, 9, [(0, 400, 105)], layer='inset', shape='arrow', size=45)],
                         [cut(0, 9, 10, insets=insets)])
        self.assertEqual([(cue['in'], cue['out'], cue['positions']) for cue in cues], [
            (12, 15, [[70, 120]] * 3), (16, 18, [[150, 125]] * 2),
        ])
        self.assertEqual([(cue['shape'], cue['size']) for cue in cues], [('arrow', 45)] * 2)

    def test_game_marker_follows_zoom_at_ramp_peak_and_release(self):
        zoom = {'in': 0, 'out': 9, 'layer': 'game', 'scale': 1.5, 'focus': [0, 1]}
        [cue] = normalize([marker(0, 9, [(0, 50, 80)])], [cut(0, 9, zooms=[zoom])])
        self.assertEqual(cue['positions'], [
            [120, 220], [140, 200], *([[160, 180]] * 5), [140, 200], [120, 220],
        ])

    def test_point_cropped_out_by_zoom_disappears_and_returns(self):
        zoom = {'in': 0, 'out': 9, 'layer': 'game', 'scale': 2, 'focus': [0, 0]}
        cues = normalize([marker(0, 9, [(0, 90, 100)])], [cut(0, 9, zooms=[zoom])])
        self.assertEqual([(cue['in'], cue['out'], cue['positions']) for cue in cues], [
            (0, 1, [[200, 260]]), (8, 9, [[200, 260]]),
        ])

    def test_game_point_freezes_on_held_frame_and_keeps_requested_end(self):
        [cue] = normalize([marker(0, 7, [(0, 20, 30), (6, 80, 90)])], [cut(0, 9, hold=3)])
        self.assertEqual(cue['out'], 7)
        self.assertEqual(cue['positions'], [[60, 120], [80, 140], [100, 160], *([[120, 180]] * 4)])

    def test_overlapping_markers_use_distinct_lanes_reused_at_the_end_frame(self):
        cues = normalize([marker(0, 5, [(0, 35, 45)]), marker(2, 4, [(2, 60, 70)]),
                          marker(5, 7, [(5, 35, 45)])], [cut(0, 9)])
        self.assertEqual([(cue['in'], cue['out'], cue['lane']) for cue in cues],
                         [(0, 5, 0), (2, 4, 1), (5, 7, 0)])

    def test_invalid_or_invisible_markers_are_reported(self):
        valid = marker(0, 4, [(0, 35, 45)])
        for invalid in [
            dict(valid, layer='webcam'), dict(valid, shape='star'), dict(valid, points=[]),
            dict(valid, size=0), dict(valid, points=[[0, 35, float('nan')]]),
            dict(valid, points=[[0, 35, 45], [0, 40, 50]]), dict(valid, **{'out': 0}),
            dict(valid, layer='inset'), marker(5, 7, [(5, 35, 45)]),
        ]:
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, 'Marker 1'):
                normalize([invalid], [cut(0, 8, hold=4)])
        self.assertEqual(normalize([], [cut(0, 8)]), [])

    def test_ring_leaves_target_open_and_has_high_contrast_edges(self):
        from markers import marker_image

        ring = marker_image('ring', 18, 120, 100)
        self.assertEqual(ring.getpixel((60, 50))[3], 0)
        edge = [ring.getpixel((x, 50)) for x in range(72, 83)]
        self.assertTrue(any(r > 220 and g > 170 and b < 80 and a > 240 for r, g, b, a in edge))
        self.assertTrue(any(max(r, g, b) < 70 and a > 240 for r, g, b, a in edge))

    def test_arrow_points_down_from_the_upper_left_and_translation_clips(self):
        from markers import marker_frame, marker_image

        arrow = marker_image('arrow', 22, 120, 100)
        self.assertGreater(arrow.getpixel((49, 39))[3], 240)
        self.assertGreater(arrow.getpixel((59, 49))[3], 120)
        self.assertEqual(arrow.getpixel((70, 60))[3], 0)
        translated = marker_frame(arrow, 4, 4)
        self.assertGreater(translated.getpixel((3, 3))[3], 120)
        self.assertEqual(translated.getpixel((119, 99))[3], 0)
        self.assertGreater(arrow.getpixel((49, 39))[3], 240)


if __name__ == '__main__':
    unittest.main()
