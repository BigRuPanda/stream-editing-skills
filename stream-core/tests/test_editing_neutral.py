from test_tools_evidence import EvidenceFixture
from test_agent_context import CORE
from stream_core import materials as m
from stream_core.plan_versions import submit_plan
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace
import sys,io,contextlib

class Neutral(EvidenceFixture):
    def test_late_draft_and_shared_manifest(self):
        sys.path.insert(0,str(CORE.parent/'stream-highlights-v2/scripts'))
        import stream_edit
        from stream_core.draft_frames import bound
        def submit(i,prev):
            f=self.store('draft.json',dict(episodes=[dict(id='one',title=str(i),keep=[{'in':1,'out':3,'kind':'talk'}])]))
            return submit_plan(self.folder,'one',f,owner='lead',expected=prev)
        first=submit(1,None)
        self.args.episode='one'
        self.args.plan=Path(first['path'])
        self.args.folder=self.folder/'neutral'
        tools=SimpleNamespace(source_info=lambda *_:dict(width=1920,height=1080,frames=3600,fps='60',video_index=1))
        create=stream_edit.write_json
        def delayed(target,doc):
            create(target,doc)
            if target.name=='draft.json' and not hasattr(self,'next'):
                self.next=submit(2,first['ref'])
        with patch.object(stream_edit,'write_json',delayed),patch.object(stream_edit,'render',side_effect=AssertionError('unexpected render')),contextlib.redirect_stdout(io.StringIO()):
            late=stream_edit.review_draft(self.args,tools)
            self.assertFalse(late['selected'])
            self.assertIsNone(m.lookup(self.folder,'one','review'))
            self.args.plan=Path(self.next['path'])
            self.args.folder=self.folder/'second'
            now=stream_edit.review_draft(self.args,tools)
            self.assertTrue(now['selected'])
            self.assertNotEqual(now['draft_ref'],late['draft_ref'])
            a=m.entry_for(self.folder,late['draft_ref'])
            b=bound(self.folder,now['draft_ref'])
            self.assertTrue(Path(a['path']).samefile(b['path']))
            self.assertEqual(Path(now['draft']).name,'draft.json')
            (self.args.folder/'speech.tsv').write_text('bad')
            repaired=stream_edit.review_draft(self.args,tools)
            self.assertEqual(repaired['draft_ref'],now['draft_ref'])
            self.assertFalse(list(self.folder.rglob('draft.mp4')))
