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


class Layout(unittest.TestCase):
    def test_move_and_fullscreen(self):
        from stream_core.layout import regions,validate
        row=dict(mode='corner',screen='game',confirmed=True,webcam=[.75,0,.25,.3])
        layout=validate([dict(row,**{'in':0,'out':2}),dict(row,mode='full',**{'in':2,'out':4})])
        self.assertEqual(regions(layout,1)['mode'],'corner')
        self.assertEqual(regions(layout,2)['mode'],'full')
        self.assertEqual(regions(layout,4)['mode'],'unknown')
