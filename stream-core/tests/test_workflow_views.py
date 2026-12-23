from test_agent_context import ContextCase

class Views(ContextCase):
    def test_views(self):
        from stream_core.sheet_views import expand_view,match_views
        rows=expand_view({'windows':[{'in':1.25,'out':2.5,'hz':3}],'panels':[{}, {}, {}]},self.meta,allowed=True)
        self.assertEqual(len(rows),12)
        self.assertEqual([x['t'] for x in rows[:3]],[1.25]*3)
        with self.assertRaises(ValueError):expand_view({'targets':{'kind':'edges'}},self.meta,allowed=False)
        self.assertEqual(match_views(rows,rows[:1],'source')[1]['status'],'unmatched')

    def test_cut_targets_are_local(self):
        from stream_core.sheet_views import target_windows
        windows=target_windows({'kind':'edges','hz':3,'ids':['1'],'context':1},
                               dict(cuts=[{'in':0,'out':30},{'in':130,'out':200}],duration=300))
        self.assertEqual([(r['in'],r['out']) for r in windows],[(29,31),(129,131)])
