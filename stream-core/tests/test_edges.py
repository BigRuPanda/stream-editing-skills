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
from unittest.mock import patch


class Edges(MediaFixture):
    def setUp(self):
        super().setUp()
        from stream_core.run import initialize
        from stream_core import write_json
        self.video=self.media()
        self.run=self.root/"run"
        initialize(self.run,self.video,CONFIG,"shorts","search",0)
        self.doc=dict(source=str(self.video),audio_track=0,engine='gigaam',duration=8,
            ranges=[{'in':0,'out':8}],segments=[dict(start=0,end=8,words=[
                dict(start=1.68,end=2.28,text='нищие'),dict(start=5.16,end=5.2,text='вот')])])
        self.shifted=self.root/'shifted.json'
        write_json(self.shifted,dict(self.doc,segments=[dict(start=0,end=8,words=[
                dict(start=2.72,end=3.4,text='нищие')])]))

    def test_second_shout(self):
        from stream_core.recheck import review_edges
        cuts=[(0,2.416667),(4.933333,6),(6,7)]
        base=review_edges(self.run,cuts,[],self.doc,[])
        self.assertEqual(base['checks'][1]['status'],'clear')
        with patch("stream_core.recheck.repeat",return_value=[self.shifted]):
            out=review_edges(self.run,cuts,[],self.doc,[dict(kind='unrecognized_speech',start=2.75,end=3.4)])
        self.assertEqual(out['checks'][1]['status'],'review')
        self.assertIn('inside-gap',out['checks'][1]['reasons'])
        self.assertEqual(out['checks'][2]['status'],'continuous')

    def test_handles_and_output(self):
        from stream_core.recheck import review_edges
        with patch("stream_core.recheck.repeat",return_value=[self.shifted]):
            out=review_edges(self.run,[(0,2),(4,7)],[(2.65,3.8)],self.doc,[])
        self.assertIn("нищие",[x["text"] for x in out["handle_words"]])
        from stream_core import write_json
        write_json(self.root/'in.json',self.doc)
        write_json(self.root/'plan.json',{"cuts":[{"in":0,"out":8}]})
        data=json.loads(subprocess.check_output([sys.executable,'-B',S/'shorts.py','audit','--only','pauses',
            '--source',self.video,'--plan',self.root/'plan.json','--asr',self.root/'in.json']))
        self.assertEqual(data["draft"]["pauses"]["data"],[{"in":137/60,"out":310/60,"seconds":173/60}])
