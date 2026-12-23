from test_agent_context import CORE
import test_tools_evidence as fixtures
from unittest.mock import patch
from stream_core import review
import sys
sys.path.insert(0,str(CORE.parent/'stream-shorts-v2'/'scripts'))
import shorts_audit

class Short(fixtures.EvidenceFixture):
    def test_no_events(self):
        self.use_shorts()
        a=self.args
        a.events=None
        a.out=None
        a.verbose=False
        with patch.object(shorts_audit.caption_audit,'source_details',return_value={'frames':3600}):
            checks=shorts_audit.audit_plan(a,None,checks=('cuts',))
        self.assertIn('data',checks['cuts'],checks)
        review.record_review(self.folder,self.scene,'draft')
        self.assertEqual(review.check_review(self.folder,'one',self.spans,'draft')['pending'],[])
        with patch('stream_core.measure.run_tool',side_effect=AssertionError('unexpected audio read')):
            shorts_audit.audit_plan(a,None,checks=('captions',))
