from test_agent_context import ContextCase
from copy import deepcopy

class Coverage(ContextCase):
    def test_before_acceptance(self):
        from stream_core.review_coverage import coverage
        for n,i,delta in [(16,12,-9),(34,17,5)]:
            old=dict(id='episode',run_id='r',fps='60',cuts=[[2*j,2*j+1] for j in range(n)],edges=list(range(n+1)))
            new=deepcopy(old)
            new['cuts'][i][int(delta<0)]+=delta/60
            new['edges'][i]=-2
            check=dict(owner='review_01',method='frames',result='done',evidence='checked',
                       scope={'pass':'independent','frames':[[0,60*n]]})
            only=coverage(old,new,[])
            self.assertFalse(only['first_pass_done'])
            self.assertEqual(only['unseen'],[[0,60*n-abs(delta)]])
            a=coverage(old,new,[check])
            self.assertTrue(a['first_pass_done'])
            self.assertIn(i,a['pending'])
            self.assertEqual(len(a['matched']),n)
            self.assertFalse(a['unseen'])
            check['scope']['frames']=[[0,44]]
            self.assertTrue(coverage(old,new,[check])['unseen'])
        old['cuts'][1]=old['cuts'][0]
        self.assertTrue(coverage(old,new,[check])['unseen'])
        with self.assertRaises(ValueError):coverage(old,dict(new,run_id='other'),[check])
