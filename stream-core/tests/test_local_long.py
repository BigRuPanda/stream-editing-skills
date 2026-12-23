from test_agent_context import CORE
import test_tools_evidence as fixtures
import sys
from unittest.mock import patch
from stream_core import review,read_json
from pathlib import Path
sys.path.insert(0,str(CORE.parent/'stream-highlights-v2'/'scripts'))
import stream_edit

class Long(fixtures.EvidenceFixture):
    def test_no_events(self):
        self.args.events=None
        self.args.episode='one'
        plan={'episodes':[{'id':'one','keep':[{'in':1,'out':3,'kind':'talk'}]}]}
        self.store('plan.json',plan)
        info=dict(fps='60',frames=3600,width=320,height=180)
        with patch.object(stream_edit,'preview_inputs',return_value=(self.src,info,plan,plan['episodes'][0])):
            report=stream_edit.draft_inputs(self.args,None,'audit')[-1]
        self.assertTrue(Path(report['events']).is_file())
        self.assertEqual(read_json(report['events'])['timeline'],[])
        self.assertEqual(self.check(draft_mode='audit')['attempt'],report['attempt'])

    def test_manual_update(self):
        self.register_work()
        self.check()
        review.record_review(self.folder,self.scene,'draft')
        self.store('events.json',dict(read_json(self.args.events),timeline=[dict(start=2,end=2.1,kind='reply')]))
        self.assertIn('cuts',review.check_review(self.folder,'one',self.spans,'draft')['pending'])
