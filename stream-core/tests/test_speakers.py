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


class Speakers(unittest.TestCase):
    def test_merge_context(self):
        from stream_core.speakers import summarize
        u=[dict(start=a,end=a+1,text=str(a),speaker='x',speaker_overlap=False) for a in (10,14)]
        doc=dict(duration=30,speaker_utterances=u,segments=[])
        old=json.dumps(doc)
        result=summarize(doc,[],events=[])
        self.assertEqual([(x['in'],x['out']) for x in result['windows']],[(5,20)])
        extended=summarize(doc,[(15,24)],events=[])
        self.assertEqual(extended['windows'][0]['out'],24)
        self.assertEqual(json.dumps(doc),old)

    def test_overlap_and_no_model(self):
        from stream_core.speakers import summarize
        words=[dict(start=i,end=i+.5,text='он',speaker_overlap=i>0) for i in range(3)]
        data=summarize(dict(duration=4,segments=[dict(words=words)]),[],events=[])
        self.assertEqual(set(data['overlap_ids']),{'w2','w3'})
        self.assertTrue(data['warnings'])
        self.assertEqual(data['windows'][0]['role'],'unknown')
