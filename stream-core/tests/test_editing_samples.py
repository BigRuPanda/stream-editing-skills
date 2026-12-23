from test_agent_context import ContextCase,CORE
from fractions import Fraction
import sys
class Samples(ContextCase):
    def test_split_pause_is_local(self):
        sys.path.insert(0,str(CORE.parent/'stream-highlights-v2/scripts'))
        from review_samples import windows
        from stream_core.review_coverage import review_scope
        from stream_core.edit_dependencies import impact
        prev=dict(id='a',clock='60',cuts=[[0,600]],values={'cuts':'x'})
        delta=impact(prev,dict(prev,cuts=[[0,240],[300,600]],values={'cuts':'y'}))
        self.assertFalse(delta['full_review'])
        c=dict(version=3,coverage=dict(first_pass_done=True,unseen=[]),impact=delta,pending=[1])
        self.assertEqual(review_scope(c,requested='local')['selected'],'local')
        self.assertEqual(review_scope(c,requested='full')['selected'],'full')
        c['coverage']['first_pass_done']=False
        self.assertEqual(review_scope(c,requested='local')['selected'],'full')
        opts=dict(version=3,edges=[dict(id=1,before=3,after=4)])
        [window]=windows(c,opts,[(0,4),(5,10)],Fraction(60))
        self.assertEqual([window['start'],window['end']],[60,480])
        with self.assertRaises(ValueError):windows(c,dict(opts,version=2),[(0,4),(5,10)],Fraction(60))
