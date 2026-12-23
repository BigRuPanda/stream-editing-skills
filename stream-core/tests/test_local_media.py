from test_agent_context import ContextCase
from unittest.mock import patch
import json
from stream_core import frames,write_json

class Media(ContextCase):
    def test_track(self):
        resolve=frames.resolve_video
        self.assertEqual(resolve(self.folder,self.src,None),1)
        with self.assertRaisesRegex(ValueError,'1'):
            resolve(self.folder,self.src,0)
        draft=self.root/'draft'
        draft.write_bytes(b'other')
        rows=[dict(index=0,codec_type='audio'),dict(index=2,codec_type='video',width=100,height=100)]
        cfg={'ffprobe':'ffprobe'}
        with patch('subprocess.check_output',side_effect=lambda *a,**kw:json.dumps({'streams':rows,'format':{'duration':'7'}})):
            self.assertEqual(resolve(cfg,draft,None),2)
            rows.append(dict(rows[-1],index=4))
            with self.assertRaisesRegex(ValueError,'2.*4'):
                resolve(cfg,draft,None)
            self.assertEqual(resolve(cfg,draft,4),4)
    def test_busy_file(self):
        from stream_core.diagnostics import describe_error
        path=self.store('busy.json',{})
        before=path.read_bytes()
        err=PermissionError('busy')
        err.winerror=32
        with patch('os.replace',side_effect=err) as move,patch('time.sleep') as wait:
            with self.assertRaises(PermissionError):write_json(path,{'v':3})
        self.assertEqual((move.call_count,wait.call_count,path.read_bytes()),(1,0,before))
        msg=describe_error(err,operation='publish',path=path)
        self.assertIn(str(path),msg)
        self.assertIn('32',msg)

    def test_request_ranges_and_draft_end(self):
        from stream_core.sheets import check_frames,render_pages
        from stream_core import read_json
        with patch("stream_core.sheets.read_many",return_value=[frames.FrameResult('s',59,None,None,'missing')]):
            check_frames(self.folder,self.src,None,{'items':[dict(id='s',span=[58,62],mode='near',t=59)]},self.root/'frames')
        row=read_json(self.root/'frames'/'frames.json')['frames'][0]
        self.assertEqual(row['span'],[58,60])
        self.assertEqual(row['requested_span'],[58,62])
        cuts=self.root/'cuts.tsv'
        cuts.write_text("draft_in\tdraft_out\tsource_in\tsource_out\n0\t67\t0\t67\n")
        plan=dict(cuts=str(cuts),windows=[{'in':61,'out':63,'hz':1}])
        with patch('stream_core.sheets.make_sheet',return_value=[]):
            with self.assertRaisesRegex(ValueError,'range'):
                render_pages(self.folder,self.src,1,plan,self.root/'pages')
