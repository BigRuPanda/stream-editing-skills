from test_tools_evidence import EvidenceFixture
from stream_core import materials as m, read_json
from stream_core.plan_versions import submit_plan
from stream_core import remarks
from unittest.mock import Mock,patch
from pathlib import Path
class Decisions(EvidenceFixture):
    def test_no_invented_approval(self):
        from stream_core.workflow import approve_build,accept_final
        m.assign(self.folder,'one','lead','ed',spans=[[1,3]])
        work=submit_plan(self.folder,'one',self.plan,owner='lead',expected=None)
        self.args.plan=Path(work['path'])
        report=self.check()
        self.store('edges/unrelated/cuts-review.json',dict(scene_id='one',attempt='wrong'))
        export=Mock(return_value=dict(path='out'))
        def go(row):return approve_build(self.folder,'one',row,owner='lead',adapter=export)
        decision=dict(id='one',version=1,work_ref=work['ref'],attempt=report['attempt'],decisions=['ok'])
        for bad in [dict(attempt='wrong'),dict(work_ref='foreign'),dict(decisions=[])]:
            with self.assertRaises(ValueError):go(dict(decision,**bad))
        self.assertFalse(export.called)
        with self.assertRaisesRegex(ValueError, 'remarks'):
            go(decision)
        export.assert_not_called()
        remarks.finish(self.folder,'one','reviewer',0,work_ref=work['ref'])
        self.assertEqual(go(decision)['path'],'out')
        self.assertEqual(export.call_count,1)
        approved=read_json(self.folder/'review'/'one.json')
        self.assertNotIn('required',approved)
        self.assertNotIn('details',approved)
        self.assertIsNotNone(m.lookup(self.folder,'one','build'))
        self.assertIsNone(m.lookup(self.folder,'one','release'))
        with self.assertRaises(ValueError):
            accept_final(self.folder,dict(decision,technical_ref='wrong'),owner='lead',verify=Mock())

    def test_gate_before_commit(self):
        from stream_core.workflow import approve_build
        from stream_core.review import record_review
        from stream_core.source_review import record_seen
        m.assign(self.folder, "one", "lead", "ed", spans=[[0, 3]])
        work = submit_plan(self.folder, "one", self.plan, owner="lead", expected=None)
        self.args.plan = Path(work["path"])
        report = self.check()
        decision = dict(self.scene, work_ref=work["ref"], attempt=report["attempt"])
        remarks.finish(self.folder,'one','reviewer',0,work_ref=work['ref'])
        export = Mock(return_value='done')
        with self.assertRaisesRegex(ValueError, 'one.*0.*1'):
            record_review(self.folder, decision, 'draft')
        with self.assertRaisesRegex(ValueError, 'one.*0.*1'):
            approve_build(self.folder, 'one', decision, owner='lead', adapter=export)
        self.assertFalse((self.folder/'review/one.json').exists())
        self.assertIsNone(m.lookup(self.folder,'one','build'))
        export.assert_not_called()
        record_seen(self.folder, item='one', owner='reviewer', area='main', purpose='independent',
                    evidence=dict(manual=True, span=[[0,1]], hz=2, cell=[230,129]))
        self.assertEqual(approve_build(self.folder,'one',decision,owner='lead',adapter=export),'done')
        export.assert_called_once()
