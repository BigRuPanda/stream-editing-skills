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


class Sheets(MediaFixture):
    def test_context_end_30fps(self):
        path=self.media()
        asr=self.root/'words.json'
        asr.write_text(json.dumps(dict(source=str(path),audio_track=0,engine='gigaam',
                    ranges=[{'in':0,'out':8}],segments=[])),encoding='utf-8')
        out=self.root/'check'
        r=subprocess.run([sys.executable,'-B',S/'shorts.py','review-context','--source',path,'--start','0',
             '--end','8','--cut','0','2.85','--cut','5','8','--trial','--asr',asr,'--out',out],capture_output=True)
        self.assertEqual(r.returncode,0,r.stderr)
        self.assertTrue(all((out/f).is_file() for f in ('source-context.mp4','trial-cut.mp4','context.json')))
        checks=json.loads((out/'context.json').read_text(encoding="utf-8"))['frame_checks']
        self.assertEqual(round(checks[-1]['actual'],3),7.967)

    def test_one_missing_cell(self):
        from stream_core.frames import FrameRequest
        from stream_core.sheets import make_sheet
        path=self.media()
        for required in False,True:
            req=[FrameRequest(str(i),t,(0,8),'exact',required=required)
                 for i,t in enumerate([1,1.005,2])]
            cells=make_sheet(CONFIG,path,0,req,self.root/'cells.jpg')
            self.assertEqual([x['status'] for x in cells],['ok','incomplete' if required else 'missing','ok'])
