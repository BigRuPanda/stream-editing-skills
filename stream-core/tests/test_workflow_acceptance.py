from test_agent_context import ContextCase
from stream_core import materials

class Accepted(ContextCase):
    def test_preserve_v5(self):
        from stream_core.acceptance import freeze_acceptance, accepted, revoke
        def approve(v,name):
            movie=self.root/name
            movie.write_bytes(b'v5')
            if name=='a.mp4':
                from stream_core.package import seal
                seal(self.root,'a',{'movie':movie})
            state=dict(id='a',run_id='current',version=v,approved=['draft','final'],status='ok',pending=[],movie=str(movie))
            decision=freeze_acceptance(self.folder,'a',state,{'movie':movie})
            return decision, materials.register(self.folder,dict(item='a',version=v,path=movie,decision=decision,kind='package'))
        d5,r5=approve(5,'a.mp4')
        self.assertEqual(materials.select(self.folder,'a','release',r5,owner='lead',expected=None)['ref'],r5)
        self.store('review/a.json',dict(version=6,status='pending'))
        self.assertEqual(accepted(self.folder,'a',d5)['approved'][-1],'final')
        self.assertEqual(materials.lookup(self.folder,'a','release')['version'],5)
        d6,r6=approve(6,'b.mp4')
        self.assertNotEqual(d5,d6)
        revoke(self.folder,'a',d5,reason='privacy')
        self.assertEqual(accepted(self.folder,'a',d5)['status'],'revoked')
        self.assertEqual(accepted(self.folder,'a',d6)['status'],'ok')
        with self.assertRaises(ValueError): materials.select(self.folder,'a','release',r5,owner='lead',expected=r5)
        with self.assertRaises(ValueError): freeze_acceptance(self.folder,'a',dict(id='a',run_id='current',status='pending'),{})
