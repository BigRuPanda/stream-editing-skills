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


class Audio(unittest.TestCase):
    def test_sample_map(self):
        from fractions import Fraction
        from stream_core.audio import sample_at, mute_bounds
        self.assertEqual(sample_at(60,60),48000)
        self.assertEqual(sample_at(30000,Fraction(30000,1001)),48048000)
        self.assertEqual(mute_bounds({"word_in":0,"word_out":100},"standard"),(15,75))

    def test_legacy_receipt(self):
        from stream_core.decode_receipt import verify_full_decode
        seen=[]
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/"movie.mp4"
            def decode():
                seen.append(path.read_bytes())
            for content in [b"old",b"old",b"new"]:
                path.write_bytes(content)
                verify_full_decode(path,decode)
        self.assertEqual(seen,[b"old",b"new"])
