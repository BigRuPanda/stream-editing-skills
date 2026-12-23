import json
import math
import subprocess
import sys
import tempfile
import unittest
import wave
from array import array
from fractions import Fraction
from pathlib import Path


SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0, str(SCRIPTS))

from censor_audio import audio_tracks
from media_export import MediaTools, render_audio_preview
from verify_mute_audio import check_source_gaps, verify_mute_audio


class AudioDeliveryTest(unittest.TestCase):
    def test_actual_overlap_uses_an_editable_original_audio_lane(self):
        sound = {'in': 81600, 'out': 96000, 'at': 33600}
        episode = {'source_audio': [], 'source_audio_alt': [sound], 'overlays': []}
        self.assertEqual(audio_tracks(episode)[-1], ([sound], 'samples'))

    def test_mute_check_includes_the_second_source_lane(self):
        episode = {'source_audio': [], 'source_audio_alt': [{'in': 100, 'out': 200, 'at': 20}]}
        with self.assertRaisesRegex(ValueError, 'overlaps a mute interval'):
            check_source_gaps(episode, [(30, 60)])

    def test_delivery_does_not_accept_missing_sound_around_a_mute(self):
        config = json.loads((SCRIPTS / 'asr-local.json').read_text(encoding='utf-8-sig'))
        tools = MediaTools(config['ffmpeg'], config['ffprobe'])
        fps = Fraction(30)
        event = {'id': 'muted-word', 'mode': 'mute', 'at': 21000, 'end': 24000,
                 'in': 21000, 'out': 24000, 'word_in': 21000, 'word_out': 24000}
        episode = {'id': 'verify-mute', 'frames': 30, 'overlays': [], 'censors': [event],
                   'clips': [{'in': 0, 'out': 30, 'at': 0}], 'source_audio': []}
        with tempfile.TemporaryDirectory(dir=SCRIPTS.parent.parent) as temporary:
            folder = Path(temporary)
            source = folder / 'source.wav'
            with wave.open(str(source), 'wb') as output:
                output.setparams((2, 2, 48000, 0, 'NONE', 'not compressed'))
                output.writeframes((array('h', [10200, 10200]) * 48000).tobytes())
            invalid = folder / 'fully-muted.wav'
            render_audio_preview(tools, folder, fps, source, episode, invalid, 0, samples=48000)
            with self.assertRaisesRegex(ValueError, 'planned mute or its context'):
                verify_mute_audio(tools, folder, invalid, {'fps': '30'}, source, episode)

    def test_delivery_checks_a_transition_even_without_mute_events(self):
        config = json.loads((SCRIPTS / 'asr-local.json').read_text(encoding='utf-8-sig'))
        tools = MediaTools(config['ffmpeg'], config['ffprobe'])
        fps = Fraction(30)
        # A low tone before the cut and a different tone for the incoming source.
        before = {'in': 0, 'out': 25440, 'at': 0, 'fade_out': 2880}
        after = {'in': 70560, 'out': 96000, 'at': 22560, 'fade_in': 2880}
        episode = {
            'id': 'verify-transition', 'frames': 30, 'overlays': [],
            'source_audio': [before], 'source_audio_alt': [after],
            'audio_transition_report': [{'status': 'applied', 'kind': 'crossfade', 'source': 45,
                                         'at': 22560, 'end': 25440, 'cut': 24000}],
        }
        with tempfile.TemporaryDirectory(dir=SCRIPTS.parent.parent) as temporary:
            folder = Path(temporary)
            source = folder / 'source.wav'
            with wave.open(str(source), 'wb') as output:
                output.setparams((2, 2, 48000, 0, 'NONE', 'not compressed'))
                data = array('h')
                for position in range(96000):
                    frequency = 380 if position < 48000 else 910
                    level = round(13500 * math.sin(2 * math.pi * frequency * position / 48000))
                    data.extend((level, level))
                output.writeframes(data.tobytes())
            timeline = {'fps': '30'}
            good = folder / 'good.wav'
            render_audio_preview(tools, folder, fps, source, episode, good, 0, samples=48000)
            verify_mute_audio(tools, folder, good, timeline, source, episode)
            broken = folder / 'broken.wav'
            render_audio_preview(tools, folder, fps, source,
                                 dict(episode, source_audio_alt=[]), broken, 0, samples=48000)
            with self.assertRaisesRegex(ValueError, 'audio transition'):
                verify_mute_audio(tools, folder, broken, timeline, source, episode)

            mute = {'id': 'nearby-mute', 'mode': 'mute', 'at': 27000, 'end': 30000,
                    'in': 75000, 'out': 78000, 'word_in': 75000, 'word_out': 78000}
            with_mute = dict(episode, clips=[{'in': 0, 'out': 15, 'at': 0}, {'in': 45, 'out': 60, 'at': 15}],
                             censors=[mute],
                             source_audio=[before, {'in': 73440, 'out': 75000, 'at': 25440},
                                           {'in': 78000, 'out': 96000, 'at': 30000}],
                             source_audio_alt=[dict(after, out=73440)])
            adjacent = folder / 'adjacent-mute.wav'
            render_audio_preview(tools, folder, fps, source, with_mute, adjacent, 0, samples=48000)
            verify_mute_audio(tools, folder, adjacent, timeline, source, with_mute)

    def test_delivery_checks_the_short_audio_fade_separately_from_the_rest_of_a_j_cut(self):
        config = json.loads((SCRIPTS / 'asr-local.json').read_text(encoding='utf-8-sig'))
        tools = MediaTools(config['ffmpeg'], config['ffprobe'])
        fps = Fraction(30)
        before = {'in': 0, 'out': 22080, 'at': 0, 'fade_out': 2880}
        preroll = {'in': 72000, 'out': 96000, 'at': 19200, 'fade_in': 2880}
        incoming = {'in': 96000, 'out': 105600, 'at': 43200}
        episode = {
            'id': 'verify-j-cut', 'frames': 33, 'overlays': [],
            'source_audio': [before, incoming], 'source_audio_alt': [preroll],
            'audio_transition_report': [{'status': 'applied', 'kind': 'j_cut', 'source': 60,
                                         'at': 19200, 'end': 43200, 'cut': 43200, 'fade_end': 22080}],
        }
        with tempfile.TemporaryDirectory(dir=SCRIPTS.parent.parent) as temporary:
            folder = Path(temporary)
            source = folder / 'source.wav'
            with wave.open(str(source), 'wb') as output:
                output.setparams((2, 2, 48000, 0, 'NONE', 'not compressed'))
                data = array('h')
                for position in range(105600):
                    frequency = 380 if position < 48000 else 910
                    level = round(10000 * math.sin(2 * math.pi * frequency * position / 48000))
                    data.extend((level, level))
                output.writeframes(data.tobytes())
            correct = folder / 'correct.wav'
            render_audio_preview(tools, folder, fps, source, episode, correct, 0, samples=52800)
            verify_mute_audio(tools, folder, correct, {'fps': '30'}, source, episode)
            broken = folder / 'without-fades.wav'
            render_audio_preview(tools, folder, fps, source,
                                 dict(episode, source_audio=[dict(before, fade_out=0), incoming],
                                      source_audio_alt=[dict(preroll, fade_in=0)]), broken, 0, samples=52800)
            with self.assertRaisesRegex(ValueError, 'audio transition'):
                verify_mute_audio(tools, folder, broken, {'fps': '30'}, source, episode)


class AudioPackageTest(unittest.TestCase):
    def test_prepare_and_deliver_keeps_the_cuts_and_edits_audio_on_a_second_lane(self):
        config = json.loads((SCRIPTS / 'asr-local.json').read_text(encoding='utf-8-sig'))
        tools = MediaTools(config['ffmpeg'], config['ffprobe'])
        with tempfile.TemporaryDirectory(dir=SCRIPTS.parent.parent) as temporary:
            folder = Path(temporary)
            source = folder / 'source.mp4'
            tools.encode('-f', 'lavfi', '-i', 'testsrc2=s=320x180:r=30:d=7', '-f', 'lavfi', '-i',
                         r'aevalsrc=0.25*sin(2*PI*if(lt(t\,3)\,310\,730)*t):s=48000:d=7',
                         '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-ac', '2', source)
            plan = folder / 'plan.json'
            plan_data = {
                'description_footer': '', 'watch': [], 'episodes': [{
                    'id': 'test', 'title': 'Audio transitions',
                    'keep': [{'in': 0, 'out': 2, 'kind': 'game'}, {'in': 4, 'out': 6, 'kind': 'game'}],
                    'webcams': [{'in': 1, 'out': 1.5, 'enter': 0.30, 'exit': 0.25,
                                 'crop': {'left': 0, 'top': 0, 'width': 32, 'height': 24},
                                 'box': {'left': 0, 'top': 0, 'width': 64, 'height': 48}}],
                    'audio_transitions': [{'kind': 'crossfade', 'source': 4, 'duration': .06,
                                           'handles': [{'in': 2, 'out': 2.03}, {'in': 3.97, 'out': 4}]}],
                    'chapters': [{'source': 0, 'title': 'Start'}, {'source': 4, 'title': 'Second stage'}],
                    'titles': ['First title', 'Second title', 'Third title'],
                    'description': 'The fixture moves from one scene to another.', 'tags': ['test'],
                }],
            }
            plan.write_text(json.dumps(plan_data), encoding='utf-8')
            bundle = folder / 'bundle'
            cli = [config['python'], '-B', str(SCRIPTS / 'stream_edit.py'), '--ffmpeg', config['ffmpeg'],
                   '--ffprobe', config['ffprobe']]
            self.run_cli(cli, 'prepare', source, plan, bundle)
            timeline = json.loads((bundle / 'timeline.json').read_text(encoding='utf-8'))
            self.assertGreater(timeline['version'], 2, 'The previous exporter must not silently flatten v2 effects')
            episode = timeline['episodes'][0]
            self.assertEqual(episode['frames'], 120)
            self.assertEqual([(clip['in'], clip['out'], clip['at']) for clip in episode['clips']],
                             [(0, 60, 0), (120, 180, 60)])
            hold = [frame for frame, progress in episode['webcams'][0]['motion'] if progress == 1]
            self.assertEqual(hold, [30, 44])
            report = episode.get('audio_transition_report', [])
            self.assertEqual([entry['status'] for entry in report], ['applied'])
            self.assertTrue(episode['source_audio_alt'])
            self.run_cli(cli, 'deliver', bundle)
            self.assertTrue((bundle / 'test.prproj').is_file())
            self.assertTrue((bundle / 'test.mp4').is_file())
            self.run_cli(cli, 'verify', bundle, '--project', '--decode')

            plan_data['episodes'][0]['audio_transitions'] = [{
                'kind': 'j_cut', 'source': 4, 'duration': .3, 'handles': [{'in': 3.7, 'out': 4}],
            }]
            plan.write_text(json.dumps(plan_data), encoding='utf-8')
            j_bundle = folder / 'j-bundle'
            self.run_cli(cli, 'prepare', source, plan, j_bundle)
            j_cut = json.loads((j_bundle / 'timeline.json').read_text(encoding='utf-8'))['episodes'][0]
            self.assertEqual(j_cut['source_audio_alt'][0]['at'], 81600)
            self.assertEqual(j_cut['source_audio'][1]['in'], 192000)
            self.assertEqual(j_cut['source_audio'][1]['at'], 96000)
            self.run_cli(cli, 'deliver', j_bundle)
            self.run_cli(cli, 'verify', j_bundle, '--project', '--decode')

            candidates = folder / 'candidates.json'
            candidates.write_text(json.dumps({'source': str(source), 'candidates': [{'in': 3.8, 'out': 3.9}]}),
                                  encoding='utf-8')
            censored = folder / 'protected-bundle'
            self.run_cli(cli, 'prepare', source, plan, censored, '--candidates', candidates)
            protected = json.loads((censored / 'timeline.json').read_text(encoding='utf-8'))['episodes'][0]
            self.assertEqual(protected['audio_transition_report'][0]['reason'], 'protected_source')
            self.assertNotIn('source_audio_alt', protected)

    def run_cli(self, command, *args):
        result = subprocess.run([*command, *map(str, args)], capture_output=True, encoding='utf-8', errors='replace')
        self.assertEqual(result.returncode, 0, result.stdout + '\n' + result.stderr)


if __name__ == '__main__':
    unittest.main()
