import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import stream_edit


class RevisionTests(unittest.TestCase):
    def test_description_audio_and_zoom_changes_are_independent(self):
        with TemporaryDirectory() as temp:
            source = Path(temp) / 'source.mp4'
            source.write_bytes(b'original')
            timeline = {
                'source': {'signature': stream_edit.signature(source), 'video_index': 0},
                'audio': {'channels': 2, 'sample_rate': 48000, 'track': 0},
                'assets': {'music.wav': {'signature': {'bytes': 'one'}}},
                'fps': '60', 'width': 1920, 'height': 1080,
            }
            clips = [{'in': 0, 'out': 60, 'at': 0}]
            episode = {'id': 'test', 'description': 'old', 'frames': 60, 'clips': clips,
                       'webcams': [], 'overlays': []}
            baseline = stream_edit.revision_inputs(timeline, source, episode)
            self.assertEqual(stream_edit.revision_inputs(timeline, source, {**episode, 'description': 'new'}), baseline)
            music = {'kind': 'music', 'path': 'music.wav', 'in': 0, 'out': 60, 'at': 0}
            picture, sound = stream_edit.revision_inputs(timeline, source, {**episode, 'overlays': [music]})
            self.assertEqual(picture, baseline[0])
            self.assertNotEqual(sound, baseline[1])
            picture, sound = stream_edit.revision_inputs(timeline, source, {
                **episode, 'clips': [{**clips[0], 'crop': {'zoom': 1.2}}],
            })
            self.assertNotEqual(picture, baseline[0])
            self.assertEqual(sound, baseline[1])

    def test_revision_requires_the_same_verified_movie(self):
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            movie = folder / 'test.mp4'
            movie.write_bytes(b'first')
            self.assertEqual(stream_edit.reusable_streams(folder, 'test', ('picture', 'sound')), (None, None))
            stream_edit.record_revision(movie, ('picture', 'sound'))
            self.assertEqual(stream_edit.reusable_streams(folder, 'test', ('picture', 'new')), (movie, None))
            self.assertEqual(stream_edit.reusable_streams(folder, 'test', ('new', 'sound')), (None, movie))
            movie.write_bytes(b'other')
            self.assertEqual(stream_edit.reusable_streams(folder, 'test', ('picture', 'sound')), (None, None))
