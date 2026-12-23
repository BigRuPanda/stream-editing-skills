from test_agent_context import ContextCase
from stream_core import materials as m
from stream_core.plan_versions import submit_plan
class Cover(ContextCase):
    def test_removed_background(self):
        from stream_core.cover_checks import assess_cover,register_cover,refresh_cover,signature
        base=dict(episode='a',fps='60',source_signature='src',frames=dict(scene=167460,detail=None,portrait=2),
                  actual=dict(scene=2791,evidence=[]),evidence=[],caption='text')
        def check(start,proof=base,changed=False):
            return assess_cover(proof,[{'in':start,'out':170406}],fps=60,source_signature='src',facts_changed=changed)
        self.assertEqual(check(167360)['status'],'ready')
        self.assertEqual(check(167596)['issues'][0]['frame'],167460)
        self.assertEqual(check(167360,dict(base,actual=dict(scene=2780,evidence=[])))['status'],'stale')
        self.assertEqual(check(167360,changed=True)['status'],'needs_review')
        def plan(start,old=None):
            p=self.store('draft.json',dict(episodes=[dict(id='a',keep=[{'in':start/60,'out':2840.1}])]))
            return submit_plan(self.folder,'a',p,owner='lead',expected=old)['ref']
        a=plan(167360)
        art=self.folder/'cover.jpg'
        art.write_bytes(b'jpg')
        proof=self.store('proof.json',dict(base,sha256=m.file_hash(art),source_signature=signature(self.src)))
        register_cover(self.folder,'a',a,proof)
        self.assertEqual(refresh_cover(self.folder,'a',a)['status'],'ready')
        b=plan(167596,a)
        self.assertEqual(m.inputs(self.folder)['materials']['covers']['a']['status'],'stale')
        register_cover(self.folder,'a',a,proof)
        self.assertEqual(refresh_cover(self.folder,'a',b)['status'],'stale')
        self.assertIsNone(m.lookup(self.folder,'a','release'))
