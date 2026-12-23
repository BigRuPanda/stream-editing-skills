from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from test_agent_context import ContextCase
from stream_core import read_json

class Registry(ContextCase):
    def test_concurrent_registration(self):
        from stream_core.materials import register, lookup
        path=self.store("agent-inputs.json",dict(run_id='current',paths={'asr':['a']},footer_file=None))
        entries=[dict(item='a',kind=k,path=self.store(k+'.json',{})) for k in ('plan','draft')]
        bar=Barrier(2)
        def add(e):
            bar.wait(2)
            return register(self.folder,e)
        with ThreadPoolExecutor(2) as pool:
            refs=list(pool.map(add,entries))
        saved=read_json(path)
        self.assertEqual(set(saved['materials']['entries']),set(refs))
        self.assertEqual(saved['paths']['asr'],['a'])
        self.assertIsNone(saved['footer_file'])
        self.assertIsNone(lookup(self.folder,'a','release'))
        with self.assertRaises(ValueError): register(self.folder,dict(entries[0],run_id='other'))
    def test_late_v5(self):
        from stream_core.materials import register,select,lookup
        def add(v):
            return register(self.folder,dict(item='a',kind='plan',version=v,path=self.store(f'a{v}.json',{'v':v})))
        r5,r6=add(5),add(6)
        select(self.folder,'a','work',r6,owner='lead',expected=None)
        self.assertEqual(select(self.folder,'a','work',r5,owner='lead',expected=None)['status'],'conflict')
        self.assertEqual(lookup(self.folder,'a','work')['ref'],r6)
        self.assertEqual(add(5),r5)
        with self.assertRaises(ValueError):select(self.folder,'a','release',r5,owner='lead',expected=None)

    def test_selection_has_own_identity(self):
        from stream_core.materials import register,inputs
        sel=self.store('selection.json',dict(run_id='own',analysis_run_id='current'))
        register(self.folder,dict(kind='selection',path=sel))
        self.assertEqual(inputs(self.folder)['paths']['selection'],['selection.json'])

    def test_unassigned_cannot_select(self):
        from stream_core.materials import register,select
        p=self.store('draft.json',dict(id='s'))
        ref=register(self.folder,dict(item='s',kind='plan',path=p))
        with self.assertRaises(ValueError):select(self.folder,'s','work',ref,owner=None,expected=None)
