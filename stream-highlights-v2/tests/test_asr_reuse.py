import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))

from onnx_speech import GigaAMSession
from review_mutes import review_mutes


class TestAudio:
    def read_pcm(self, source, start, length, *, rate, channels, audio_track):
        return b'\x00\x40' * length


class TestRecognizer:
    def recognize(self, pcm, *, sample_rate):
        if pcm[3520]:
            return SimpleNamespace(tokens=['shit'], timestamps=[0.2])
        return SimpleNamespace(tokens=[], timestamps=[])


class AsrReuseTests(unittest.TestCase):
    def test_same_model_reviews_two_episodes_with_separate_decisions(self):
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            config_path = folder / 'runtime.json'
            config_path.write_text(json.dumps({'models': {'gigaam': str(folder)}}), encoding='utf-8')
            with patch('onnx_speech.load_recognizer', return_value=(TestRecognizer(), 0.04)) as loader:
                with GigaAMSession(config_path, 'cpu') as session:
                    for episode_id in ('first', 'second'):
                        decisions = review_mutes(TestAudio(), folder / 'session.wav', 0, 96000,
                                                 [{'id': episode_id, 'word_in': 9600, 'word_out': 11520,
                                                   'text': 'shit', 'cut': False}],
                                                 [], config_path, 'cpu', episode_id, session=session)
                        self.assertEqual(decisions, {episode_id: {'decision': 'standard',
                                                                  'reason': 'Проверка GigaAM до и после глушения'}})
                self.assertEqual(loader.call_count, 1)


if __name__ == '__main__':
    unittest.main()
