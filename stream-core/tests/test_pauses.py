import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

K = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(K))
S = K.parent / 'stream-shorts-v2' / 'scripts'
L = K.parent / 'stream-highlights-v2' / 'scripts'
CONFIG = S / 'asr-local.json'
CFG = json.loads(CONFIG.read_text(encoding='utf-8-sig'))


from media_fixture import MediaFixture


class Pauses(MediaFixture):
    def test_rounding_only(self):
        from stream_core.pauses import assess

        doc = dict(segments=[dict(words=[dict(start=49.48, end=49.52, text='вот'),
                                         dict(start=50.68, end=50.72, text='да')])])
        rounded, unrounded = assess(doc, [(2971/60, 3041/60), (49.518, 50.686)], [], {})
        self.assertIn('short_word', rounded['reasons'])
        self.assertNotIn('speech_inside', rounded['reasons'])
        self.assertFalse(rounded['repeat'])
        self.assertTrue(unrounded['repeat'])

    def test_fractional_grid_preserves_overlap_at_half_frame(self):
        from fractions import Fraction
        from stream_core.pauses import assess_on_grid

        fps = Fraction(60000, 1001)
        doc = dict(segments=[dict(words=[dict(start=0.08, end=0.125125, text='да')])])
        [finding] = assess_on_grid(doc, [(float(7 / fps), 0.5)], [], {}, fps)
        self.assertIn('speech_inside', finding['reasons'])
        self.assertTrue(finding['repeat'])

    def test_short_word_inside(self):
        from stream_core.pauses import assess

        for start, end, gap_end in [(2.002, 2.04, 2.5), (2.002, 2.006, 2.5),
                                    (1.998, 2.006, 2.5), (1.94, 2.006, 2.003)]:
            with self.subTest(start=start, end=end, gap_end=gap_end):
                doc = dict(segments=[dict(words=[dict(start=start, end=end, text='ой')])])
                [actual] = assess(doc, [(2, gap_end)], [], {})
                self.assertIn('speech_inside', actual['reasons'])
                self.assertTrue(actual['repeat'])
                self.assertFalse(actual['auto_cut'])

    def test_rounding_still_checks_voice_change(self):
        from stream_core.pauses import assess

        words = [dict(start=1.94, end=2, text='вот', speaker='a'),
                 dict(start=2.498, end=2.54, text='да', speaker='b')]
        [finding] = assess(dict(segments=[dict(words=words)]), [(2, 2.5)], [], {})
        self.assertIn('voice_change', finding['reasons'])
        self.assertNotIn('speech_inside', finding['reasons'])
        self.assertTrue(finding['repeat'])

    def test_rounding_only_at_cut_does_not_repeat(self):
        from unittest.mock import patch
        from stream_core.recheck import review_edges
        from stream_core.run import initialize

        source = self.media()
        run = self.root / 'run'
        initialize(run, source, CONFIG, 'highlights', 'search', 0)
        doc = dict(source=str(source), audio_track=0, ranges=[{'in': 0, 'out': 8}],
                   segments=[dict(words=[dict(start=1.94, end=2.01, text='вот')])])
        with patch('stream_core.recheck.repeat', return_value=[]) as recheck:
            finding = review_edges(run, [(0, 2), (3, 8)], [], doc, [], device='cpu')
        recheck.assert_not_called()
        self.assertEqual(finding['checks'][1]['status'], 'review')

    def test_session_scope(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from stream_core.onnx_speech import GigaAMSession
        from stream_core.recheck import repeat, review_audio, review_edges
        from stream_core.run import initialize

        source = self.media()
        run, next_run = self.root / 'run', self.root / 'next-run'
        config = self.root / 'runtime.json'
        config.write_text(json.dumps({**CFG, 'models': {'gigaam': str(self.root)},
                                      'python_paths': [], 'dll_paths': []}), encoding='utf-8')
        for folder in (run, next_run):
            initialize(folder, source, config, 'shorts', 'search', 0)
        doc = dict(source=str(source), audio_track=0, ranges=[{'in': 0, 'out': 8}], segments=[])
        recognizer = SimpleNamespace(recognize=lambda pcm, *, sample_rate:
                                     SimpleNamespace(tokens=['ой'], timestamps=[1.0]))
        with patch('stream_core.onnx_speech.load_recognizer', return_value=(recognizer, 0.04)) as loader:
            with GigaAMSession(config, 'cpu') as session:
                pauses = review_audio(run, doc, [(1, 2)], [dict(kind='unrecognized_speech', start=1.5)],
                                      device='cpu', session=session)
                edges = review_edges(run, [(0, 8)], [(4, 5)], doc, [], device='cpu', session=session)
                self.assertEqual(len(pauses['shifted']), 1)
                self.assertEqual(len(edges['shifted']), 1)
                self.assertNotEqual(pauses['shifted'], edges['shifted'])
                self.assertEqual(loader.call_count, 1)
                with self.assertRaises(ValueError):
                    repeat(run, [(1, 2)], config, device='cuda', session=session)
                with self.assertRaises(ValueError):
                    repeat(next_run, [(1, 2)], config, device='cpu', session=session)
            other_config = self.root / 'other-runtime.json'
            other_config.write_bytes(config.read_bytes())
            for incompatible in (GigaAMSession(other_config, 'cpu'),
                                 GigaAMSession(config, 'cpu', self.root / 'other-model')):
                with incompatible, self.assertRaises(ValueError):
                    repeat(run, [(1, 2)], config, device='cpu', session=incompatible)
            self.assertEqual(repeat(run, [(1, 2)], config, device='cpu'),
                             list(map(Path, pauses['shifted'])))
            self.assertEqual(loader.call_count, 1)
            with GigaAMSession(config, 'cpu') as session:
                self.assertEqual(len(repeat(next_run, [(1, 2)], config, device='cpu', session=session)), 1)
            self.assertEqual(loader.call_count, 2)
            cuda_paths = repeat(run, [(1, 2)], config, device='cuda')
            self.assertNotEqual(list(map(str, cuda_paths)), pauses['shifted'])
            self.assertEqual(json.loads(cuda_paths[0].read_text(encoding='utf-8'))['device'], 'cuda')
            self.assertEqual(loader.call_count, 3)

    def test_music_not_idle(self):
        from stream_core.pauses import assess
        events=[dict(start=5790,end=5820,
                 kind="music",confirmed=True),dict(start=779,end=780,kind="audio_spike")]
        row,spike=assess(dict(segments=[]),[(5794.52,5812),(772,783)],events,{})
        self.assertTrue({"music"}<=set(row["reasons"]))
        self.assertFalse(row["auto_cut"])
        self.assertNotIn("music",spike["reasons"])
        self.assertNotIn("laughter",spike["reasons"])
        self.assertFalse(spike["repeat"])

    def test_shifted_union(self):
        from unittest.mock import patch
        from stream_core.recheck import combine,repeat
        from stream_core.run import initialize
        from stream_core import write_json
        def term(a,b,text):
            return dict(start=a,end=b,text=text)
        primary=dict(segments=[dict(words=[term(1,1.3,'бургеры'),term(3,3.8,'нищие')])])
        shifted=dict(segments=[dict(words=[term(3.1,3.7,'нищие'),term(3.85,4.2,'нищие')])])
        self.assertEqual([x['text'] for x in combine(primary,[shifted])],['бургеры','нищие','нищие'])
        run=self.root/'run'
        initialize(run,self.media(),CONFIG,'shorts','search',0)
        def fake(args,path,session):
            self.assertTrue(args.shift_windows)
            write_json(args.output,dict(shifted,source=str(path),audio_track=0))
        with patch("stream_core.recheck.save_transcript",side_effect=fake) as call:
            files=repeat(run,[(2,3),(2.6,4)],CONFIG)
            self.assertEqual(repeat(run,[(2,4)],CONFIG),files)
            self.assertEqual(call.call_count,1)
