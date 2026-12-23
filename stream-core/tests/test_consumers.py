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


class Consumers(MediaFixture):
    def test_consumers_same_pts(self):
        from stream_core.sheets import check_frames
        from stream_core import frames
        from unittest.mock import patch
        from PIL import Image
        calls=[]
        decode=frames._decode
        def count(*args):
            for hit in decode(*args):
                calls.append(hit[0])
                yield hit
        base=dict(t=1,span=[0,8],mode="at")
        items=[dict(base,id="raw"), dict(base,id="crop",crop=[12,10,40,36]),
               dict(base,id="small",size=[32,18])]
        with patch.object(frames,"_decode",count):
            rows=check_frames(CONFIG,self.media(),0,{"items":items},self.root)
        self.assertEqual(len(calls),1)
        self.assertEqual([x['actual'] for x in rows],[1,1,1])
        with Image.open(self.root/'raw.png') as im, Image.open(self.root/'crop.png') as c, Image.open(self.root/'small.png') as s:
            self.assertEqual(im.crop((12,10,52,46)).tobytes(), c.tobytes())
            self.assertEqual(im.resize((32,18),Image.Resampling.LANCZOS).tobytes(),s.tobytes())

    def test_sparse_and_mandatory(self):
        from stream_core.sheets import check_frames
        from stream_core.frames import FrameRequest,_groups
        self.assertEqual(len(list(_groups([FrameRequest(str(t),t,(0,4000),"at") for t in (1,3601)]))),2)
        row=dict(t=1.01,span=[0,2],mode="exact",required=True,id="mask")
        [r]=check_frames(CONFIG,self.media(),0,{"items":[row]},self.root)
        self.assertEqual(r["status"],"incomplete")
