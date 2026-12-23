from test_agent_context import ContextCase
from stream_core import read_json
from stream_core.agent_context import _covers, extract

class Bounds(ContextCase):
    def test_tail_and_real_gap(self):
        path=self.root/'bom.json'
        path.write_text('{"ok":1}',encoding='utf-8-sig')
        before=path.read_bytes()
        self.assertEqual(read_json(str(path)),read_json(path))
        from stream_core.time_bounds import covered_end
        d=14531.833333333334
        self.assertEqual(covered_end(14531.8333125,d,1/16000),d)
        self.assertLess(covered_end(d-2/16000,d,1/16000),d)
        self.assertFalse(_covers([{"ranges":[{"in":0,"out":2},{"in":2.000021,"out":3}]}],[(0,3)],duration=3,tick=1/16000))
        self.assertEqual(before,path.read_bytes())

    def test_requested_range(self):
        out=extract(self.folder,[(-1,62)],['speech'],{})
        self.assertEqual(out['applied_spans'],[[0,60]])
        with self.assertRaises(ValueError):
            extract(self.folder,[(61,63)],['speech'],{})
        for x in (float('nan'),float('inf')):
            with self.assertRaises(ValueError):
                extract(self.folder,[(0,x)],['speech'],{})

    def test_interior_gap_inside_last_sample_is_not_tail_rounding(self):
        rows=[{'in':0,'out':2.99995},{'in':2.999971,'out':3}]
        self.assertFalse(_covers([{'ranges':rows}],[(0,3)],duration=3,tick=1/16000))
        self.assertTrue(_covers([{'ranges':rows[:1]}],[(0,3)],duration=3,tick=1/16000))
        rows[0]['out']=2.999
        rows[1]['in']=2.99901
        self.assertFalse(_covers([{'ranges':rows}],[(0,3)],duration=3,tick=1/16000))
