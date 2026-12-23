from test_agent_context import ContextCase
from pathlib import Path
import sys

class Draft(ContextCase):
    def test_rat_v2_v3(self):
        sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'stream-highlights-v2/scripts'))
        from stream_edit import draft_profile,draft_media_key
        p=draft_profile(1920,1080,60)
        self.assertEqual((p['width'],p['height']),(1280,720))
        self.assertEqual(draft_profile(960,540,30)['width'],960)
        def key(**v):
            return draft_media_key(self.meta,[{'in':0,'out':54478,**v}],{},p)
        self.assertEqual(key(zoom=1),key(zoom=2))
        old=key()
        self.meta['analysis_track']=2
        self.assertNotEqual(old,key())

from test_tools_evidence import EvidenceFixture
from unittest.mock import patch
from types import SimpleNamespace
class BoundDraft(EvidenceFixture):
    def test_review_twice(self):
        from stream_core.materials import inputs
        from stream_core.draft_frames import bound
        from stream_core.review import record_review
        sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'stream-highlights-v2/scripts'))
        import stream_edit
        self.args.episode='one'
        self.args.folder=self.folder/'neutral'
        tools=SimpleNamespace(source_info=lambda *_:dict(width=1920,height=1080,frames=3600,fps='60',video_index=1))
        with patch.object(stream_edit,'render') as render:
            for i in [1,2]:
                episode=dict(id='one',keep=[{'in':1,'out':3,'kind':'talk'}],title=f'Current title {i}')
                self.args.plan=self.store(f'work-{i}.json',dict(episodes=[episode]))
                self.register_work()
                self.args.folder=self.folder/f'neutral-{i}'
                stream_edit.review_draft(self.args,tools)
                ref=[k for k,v in inputs(self.folder)['materials']['entries'].items() if v['kind']=='draft'][-1]
                self.assertEqual(bound(self.folder,ref)['intervals'],[(0,120,60,180)])
                if i==1:
                    with self.assertRaisesRegex(ValueError,'Independent'):
                        record_review(self.folder,self.scene,'draft')
                from stream_core.acceptance import record_check
                record_check(self.folder,'one',ref,owner='review_01',method='frames',
                    scope={'pass':'independent','frames':[[0,120]]},result='done',evidence='checked',required=True)
                accepted=record_review(self.folder,self.scene,'draft')
                self.assertEqual(accepted['status'],'ok')
        render.assert_not_called()
