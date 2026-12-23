from test_agent_context import ContextCase
from stream_core import materials as m

class Resolver(ContextCase):
    def test_rat_bindings(self):
        from stream_core.material_select import resolve,describe
        def add(f,title,sec):
            p=self.store(f+'.json',{'episodes':[dict(id='rat',title=title,keep=[{'in':0,'out':30}],webcams=[{'out':sec}])]})
            return m.register(self.folder,dict(item='rat',version=6,kind='plan',path=p))
        a=add('v3','a',9)
        b=add('v3-checked','a',8)
        r=resolve(self.folder,'rat','work','plan')
        self.assertEqual(r['status'],'conflict')
        self.assertIn('webcams',str(r))
        m.select(self.folder,'rat','work',b,expected=None,owner='lead')
        self.assertEqual(resolve(self.folder,'rat','work','plan')['ref'],b)
        self.assertNotIn('v3',str(describe(self.folder,['rat'],view='blind',verbose=True)))
    def test_same_name_different_asset(self):
        from stream_core.material_select import equivalent
        def doc(f,v,title):
            p=self.store(f+'/map.json',dict(id='s',title=title,keep=[{'in':0,'out':1}],overlays=[{'file':'x.wav'}]))
            (p.parent/'x.wav').write_bytes(v)
            return p
        a,b=doc('a',b'a','one'),doc('b',b'b','two')
        self.assertTrue(equivalent(a,b,'s','picture'))
        self.assertFalse(equivalent(a,b,'s','publication'))
        self.assertFalse(equivalent(a,b,'s','sound'))
