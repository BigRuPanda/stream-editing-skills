from test_agent_context import ContextCase
from stream_core import materials as m
from stream_core.plan_versions import submit_plan
from stream_core.source_review import coverage, record_seen, require_gap_review


class Changes(ContextCase):
    def test_internal_cut_is_reviewed_as_a_gap(self):
        m.assign(self.folder, 'a', 'lead', 'ed', spans=[[0,20]])
        def submit(name, keep, previous):
            p = self.store(name, dict(id="a",keep=keep))
            return submit_plan(self.folder,"a",p,owner="lead",expected=previous)['ref']
        first = submit("a.json", [{"in":0,"out":20}], None)
        second = submit("b.json", [{"in":0,"out":5},{"in":14,"out":20}], first)
        self.assertEqual(coverage(self.folder)['items']['a']['pending'], [[5,14]])
        with self.assertRaises(ValueError):
            require_gap_review(self.folder, "a", second)
        record_seen(self.folder,item="a",owner="review",purpose="independent",area="main",
                    evidence=dict(manual=True,span=[[5,14]],hz=2,cell=[320,180]))
        require_gap_review(self.folder, "a", second)

    def test_obsolete_markers_rejected_before_selecting(self):
        for field in ('required','required_decisions'):
            p = self.store(field+'.json',{'id':'a','keep':[{'in':0,'out':2}],field:[]})
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, 'Unsupported'):
                submit_plan(self.folder,'a',p,owner='lead',expected=None)
        self.assertIsNone(m.lookup(self.folder,'a','work'))
