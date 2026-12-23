from test_tools_evidence import EvidenceFixture
from test_agent_context import CORE
from stream_core import materials as m,read_json
from stream_core.plan_versions import submit_plan
from stream_core.acceptance import record_check
from stream_core.review import record_review
from unittest.mock import patch
from types import SimpleNamespace
from pathlib import Path
import sys
class Audio(EvidenceFixture):
    def test_gain_reuses_draft(self):
        from stream_core.materials import assign
        assign(self.folder,'one','lead','ed',spans=[[1,3]])
        sys.path.insert(0,str(CORE.parent/'stream-highlights-v2/scripts'))
        import stream_edit
        tools=SimpleNamespace(source_info=lambda *_:dict(width=1920,height=1080,frames=3600,fps='60',video_index=1))
        self.args.episode='one'
        self.args.auto_folder=True
        self.args.quiet=True
        prior=None
        from stream_core import recheck
        with patch.object(stream_edit,'render',side_effect=AssertionError('unexpected render')) as render,patch.object(recheck,'review_edges',wraps=recheck.review_edges) as edges:
            for i,db in enumerate([0,-2,-3.5,-1.6,-3.1,-1.4]):
                f=self.store('draft.json',dict(episodes=[dict(id='one',mix_gain_db=db,keep=[{'in':1,'out':3,'kind':'talk'}])]))
                row=submit_plan(self.folder,'one',f,owner='lead',expected=prior)
                self.args.plan=Path(row['path']);prior=row['ref']
                self.args.folder=self.folder/f'v{i}'
                out=stream_edit.review_draft(self.args,tools)
                if i==0:
                    record_check(self.folder,'one',out['draft_ref'],owner='review',method='frames',
                        scope={'pass':'independent','frames':[[0,120]]},result='done',required=True,evidence='seen')
                else:
                    self.assertEqual(out['action'],'reused')
                    self.assertFalse(self.args.folder.exists())
                self.assertEqual(record_review(self.folder,self.scene,'draft')['status'],'ok')
        render.assert_not_called()
        self.assertEqual(edges.call_count,1)
        self.assertFalse(list(self.folder.rglob('draft.mp4')))

    def setup_drafts(self):
        from stream_core.materials import assign
        assign(self.folder,'one','lead','ed',spans=[[1,3]])
        sys.path.insert(0,str(CORE.parent/'stream-highlights-v2/scripts'))
        import stream_edit
        tools=SimpleNamespace(source_info=lambda *_:dict(width=1920,height=1080,frames=3600,fps='60',video_index=1))
        self.args.episode='one'
        self.args.auto_folder=True
        self.args.quiet=True
        self.enterContext(patch.object(stream_edit,'render',side_effect=AssertionError('unexpected render')))
        self.render=lambda: stream_edit.review_draft(self.args,tools)
        self.active=None
        def submit(db):
            f=self.store('draft.json',dict(episodes=[dict(id='one',mix_gain_db=db,keep=[{'in':1,'out':3,'kind':'talk'}])]))
            row=submit_plan(self.folder,'one',f,owner='lead',expected=self.active)
            self.args.plan=Path(row['path']);self.active=row['ref']
            self.args.folder=self.folder/f'v{db}'
            return self.render()
        self.submit=submit
        self.first=submit(0)
        self.mark('done')

    def mark(self,result,owner='review',required=True):
        return record_check(self.folder,'one',self.first['draft_ref'],owner=owner,method='frames',
               scope={'pass':'independent','frames':[[0,120]]},result=result,required=required,evidence='seen')

    def test_isolated_tables_recover(self):
        self.setup_drafts()
        second=self.submit(1)
        self.assertNotEqual(self.first['speech'],second['speech'])
        self.assertNotEqual(self.first['cuts'],second['cuts'])
        speech=Path(second['speech'])
        prior=speech.read_bytes()
        speech.write_text('broken')
        self.assertEqual(Path(self.first['speech']).read_bytes(),prior)
        self.assertEqual(self.render()['draft_ref'],second['draft_ref'])
        self.assertEqual(speech.read_bytes(),prior)

    def test_cannot_inherit_failed_required(self):
        self.setup_drafts()
        self.mark('failed','review2')
        self.submit(2)
        with self.assertRaises(ValueError):record_review(self.folder,self.scene,'draft')

    def test_late_withdrawal(self):
        self.setup_drafts()
        self.submit(2)
        record_review(self.folder,self.scene,'draft')
        self.mark('failed')
        with self.assertRaises(ValueError):record_review(self.folder,self.scene,'draft')

    def test_superseded_plan_cannot_touch_current_audit(self):
        from stream_core.recheck import current_review,edge_directory
        self.setup_drafts()
        old=self.args.plan
        self.submit(2)
        marker=current_review(self.folder,'one')
        folder=edge_directory(self.folder,'one',self.spans,[])
        before=(read_json(marker),read_json(folder/'cuts-review.json'))
        self.args.plan=old
        with self.assertRaises(ValueError):self.check(draft_mode='audit')
        self.assertEqual(before,(read_json(marker),read_json(folder/'cuts-review.json')))

    def test_resume_before_bind_and_changed_transcript(self):
        with patch('stream_core.draft_changes.bind_draft',side_effect=RuntimeError('interrupted')):
            with self.assertRaises(RuntimeError):self.setup_drafts()
        first=self.render()
        self.assertTrue(first['selected'])
        self.args.force_cuts=True
        again=self.render()
        self.assertNotEqual(first['attempt'],again['attempt'])
        self.assertTrue(again['selected'])
