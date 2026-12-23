from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import wave
from array import array

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0, str(SCRIPTS))
from shorts import frame_at, normalize
import shorts


class ShortsV2Tests(unittest.TestCase):
    def setUp(self):
        self.source = {'frames': 240, 'width': 1920, 'height': 1080}
        self.recipe = {'id': 'example', 'title': 'Тема', 'description': 'Описание',
                       'cuts': [{'in': 0, 'out': 1, 'game': [0, 0, 1080, 1080], 'webcam': None},
                                {'in': 2, 'out': 4, 'game': [0, 0, 1080, 1080], 'webcam': None}],
                       'captions': [[2.1, 2.8, 'Первый второй.']]}

    def test_installed_runtime_requires_no_sibling_skill(self):
        program = 'from shorts import Runtime; r=Runtime(None); import premiere_project; print(r.scripts)'
        process = subprocess.run([sys.executable, '-X', 'utf8', '-B', '-c', program], cwd=SCRIPTS,
                                 capture_output=True, encoding='utf-8')
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(Path(process.stdout.strip()), SCRIPTS)

    def test_render_uses_cpu_unless_an_encoder_is_requested(self):
        plan = Path(self.enterContext(TemporaryDirectory())) / 'plan.json'
        shorts.write_json(plan, self.recipe)
        command = ['shorts.py', 'render', '--source', 'stream.mp4', '--plan', str(plan),
                   '--selection', 'selection.json', '--out', 'output']
        for extra, expected in (([], 'cpu'), (['--encoder', 'auto'], 'auto'), (['--encoder', 'nvenc'], 'nvenc')):
            with self.subTest(extra=extra), patch.object(sys, 'argv', command + extra), \
                    patch.object(shorts, 'Runtime'), patch.object(shorts, 'render') as render:
                shorts.main()
                render.assert_called_once()
                parsed = render.call_args.args[0]
                self.assertEqual((parsed.plan, parsed.recipe, parsed.encoder), (plan, self.recipe, expected))

    def test_optional_hook_uses_output_time_across_source_gap(self):
        self.recipe['hook'] = {'text': 'У него остался 1 HP'}
        timeline = normalize(self.recipe, self.source, 'demo')
        self.assertEqual(timeline.get('hooks'), [{'in': 0, 'out': 120, 'top': 104,
                                                'position': 'top', 'text': 'У него остался 1 HP'}])

    def test_word_cues_follow_cut_and_preserve_full_phrase(self):
        from dialogue import caption_graphics
        words = [{'start': 2.1, 'end': 2.33, 'text': 'первый'}, {'start': 2.4, 'end': 2.7, 'text': 'второй'}]
        transcript = {'engine': 'gigaam', 'segments': [{'words': words}]}
        timeline = normalize(self.recipe, self.source)
        cues = caption_graphics(self.recipe, timeline['cuts'], [transcript], frame_at)
        self.assertEqual([(c['in'], c['out'], c['active'], c['text']) for c in cues],
                         [(66, 84, 0, 'Первый второй.'), (84, 108, 1, 'Первый второй.')])
        self.assertEqual(timeline['captions'], [{'in': 66, 'out': 108, 'top': 0, 'text': 'Первый второй.'}])

    def test_conflicting_transcript_does_not_change_gigaam_highlight(self):
        from dialogue import caption_graphics
        gigaam = {'engine': 'gigaam', 'segments': [{'words': [
            {'start': 2.1, 'end': 2.2, 'text': 'первый'}]}]}
        other = {'engine': 'other', 'segments': [{'words': [
            {'start': 2.6, 'end': 2.7, 'text': 'первый'}]}]}
        timeline = normalize(self.recipe, self.source)
        original = caption_graphics(self.recipe, timeline['cuts'], [gigaam], frame_at)
        both = caption_graphics(self.recipe, timeline['cuts'], [other, gigaam], frame_at)
        self.assertEqual(both, original)
        self.assertEqual(both[0]['active'], 0)

    def test_caption_and_graphic_out_times_bridge_only_one_or_two_frames(self):
        from dialogue import caption_graphics
        self.recipe['cuts'] = [self.recipe['cuts'][0]]
        for gap in (0, 1, 2, 3, 10):
            with self.subTest(gap=gap):
                second = (24 + gap) / 60
                self.recipe['captions'] = [[0, .4, 'Вот', [[0, .05, .1]]],
                                           [second, .9, 'Дальше', [[0, second, .8]]]]
                timeline = normalize(self.recipe, self.source)
                graphics = caption_graphics(self.recipe, timeline['cuts'], [], frame_at)
                expected = 24 + gap if gap <= 2 else 24
                self.assertEqual(timeline['captions'][0]['out'], expected)
                self.assertEqual([(c['in'], c['out']) for c in graphics
                                  if c['text'] == 'Вот' and c['active'] == 0], [(3, expected)])

    def test_short_output_gap_at_an_edit_keeps_its_original_boundaries(self):
        from dialogue import caption_graphics
        self.recipe['captions'] = [[.5, 59/60, 'Вот', [[0, .5, .55]]],
                                   [121/60, 2.5, 'Там', [[0, 2.1, 2.2]]]]
        timeline = normalize(self.recipe, self.source)
        graphics = caption_graphics(self.recipe, timeline['cuts'], [], frame_at)
        self.assertEqual([(c['in'], c['out']) for c in timeline['captions']], [(30, 59), (61, 90)])
        self.assertEqual([(c['in'], c['out'], c['active']) for c in graphics],
                         [(30, 59, 0), (61, 66, None), (66, 90, 0)])

    def test_repeated_phrase_keeps_two_distinct_srt_cues(self):
        self.recipe['captions'] = [[0, .4, 'Да.'], [25/60, .9, 'Да.']]
        timeline = normalize(self.recipe, self.source)
        self.assertEqual([(c['in'], c['out']) for c in timeline['captions']], [(0, 25), (25, 54)])

    def test_phrase_keeps_position_when_webcam_layout_changes(self):
        from dialogue import caption_graphics
        self.recipe['cuts'][1]['webcam'] = [1400, 700, 400, 240]
        self.recipe['captions'] = [[.8, 2.4, 'Первый второй.', [[0, .8, .97], [1, 2.1, 2.38]]]]
        timeline = normalize(self.recipe, self.source, 'demo')
        cues = caption_graphics(self.recipe, timeline['cuts'], [], frame_at)
        self.assertEqual({cue['top'] for cue in cues}, {104})
        self.assertEqual(len(timeline['captions']), 1)

    def test_sound_effect_requires_an_explicit_file(self):
        from shorts import Runtime
        from sound_effects import prepare_sfx
        with TemporaryDirectory() as root:
            folder = Path(root)
            (folder / 'media').mkdir()
            with self.assertRaisesRegex(ValueError, 'file'):
                prepare_sfx(Runtime(None).tools, [{'name': 'record-scratch', 'at': .25}], 120, folder)

    def test_two_overlapping_effects_remain_separately_mixable(self):
        from shorts import Runtime
        from sound_effects import mix_effects, prepare_sfx
        runtime = Runtime(None)
        with TemporaryDirectory() as root:
            folder = Path(root)
            (folder / 'media').mkdir()
            def tone(path, level, frames):
                with wave.open(str(path), 'wb') as output:
                    output.setparams((2, 2, 48000, 0, 'NONE', 'not compressed'))
                    output.writeframes(array('h', [level] * (frames * 800 * 2)).tobytes())
            fx = folder / 'effect.wav'
            dry = folder / 'dry.wav'
            tone(fx, 2000, 30)
            tone(dry, 1000, 120)
            effects = prepare_sfx(runtime.tools, [{'file': str(fx), 'at': .25, 'gain_db': 0},
                                                  {'file': str(fx), 'at': .5, 'gain_db': 0}], 120, folder)
            self.assertEqual([(e['at'], e['lane']) for e in effects], [(15, 0), (30, 1)])
            target = folder / 'mix.wav'
            mix_effects(runtime.tools, dry, effects, folder, target)
            with wave.open(str(target), 'rb') as output:
                output.setpos(16000)
                self.assertEqual(array('h', output.readframes(1)).tolist(), [3000, 3000])
                output.setpos(32000)
                self.assertEqual(array('h', output.readframes(1)).tolist(), [5000, 5000])
                self.assertEqual(output.getnframes(), 96000)


if __name__ == '__main__':
    unittest.main()
