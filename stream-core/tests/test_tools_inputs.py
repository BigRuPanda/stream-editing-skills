from test_agent_context import ContextCase
from stream_core import batch_inputs as inputs


class Inputs(ContextCase):
    def test_ambiguous_folder(self):
        for key, version in [('a',2),('b',1),('a',10)]:
            self.store(f'plans/{key}-v{version}.json',dict(id=key,cuts=[]))
        self.store('plans/other.json',dict(id='other'))
        def pick(mode):
            return inputs.select_items([],directory=self.folder/'plans',
                                       identify=inputs.identify_plan,versions=mode)
        rows, errors = pick('ask')
        self.assertEqual([x[0] for x in rows],['b'])
        self.assertIn('a',errors)
        self.assertEqual(pick('latest')[0][0][:2],('a',10))
        self.assertEqual([v for k,v,_ in pick('all')[0] if k=='a'],[2,10])

    def test_explicit_subset(self):
        paths=[self.store(f'{k}.json',dict(id=k,cuts=[])) for k in 'abc']
        rows,errors=inputs.select_items(paths,directory=None,identify=inputs.identify_plan,ids=['c','a'])
        self.assertEqual([x[0] for x in rows],['c','a'])
        self.assertFalse(errors)

    def test_package_folder(self):
        self.store('out/a/v002/timeline.json',dict(id='a',version=1))
        rows,errors=inputs.select_items([],directory=self.folder/'out',identify=inputs.identify_package)
        self.assertEqual(rows,[('a',2,self.folder/'out/a/v002')])
        self.assertFalse(errors)

    def test_incomplete_latest(self):
        for key in ('a','b','c','d'):
            self.store(f'out/{key}/v001/timeline.json',dict(id=key))
        (self.folder/'out/a/v002').mkdir()
        (self.folder/'out/b/v001/timeline.json').write_text('not json')
        self.store('out/c/v002/timeline.json',dict(id='other'))
        for mode in ('ask','latest'):
            rows,errors=inputs.select_items([],directory=self.folder/'out',
                identify=inputs.identify_package,versions=mode)
            self.assertEqual([k for k,_,_ in rows],['d'])
            self.assertEqual(set(errors),{'a','b','c'})
        rows,errors=inputs.select_items([],directory=self.folder/'out',ids=['d'],
            identify=inputs.identify_package,versions='latest')
        self.assertEqual([k for k,_,_ in rows],['d'])
        self.assertFalse(errors)

    def test_broken_versioned_plan(self):
        self.store('cards/one-v1.json',dict(id='one',cuts=[]))
        (self.folder/'cards/one-v2.json').write_text('{')
        rows,errors=inputs.select_items([],directory=self.folder/'cards',identify=inputs.identify_plan,versions='latest')
        self.assertEqual(rows,[])
        self.assertIn('one',errors)

    def test_version_folder_direct(self):
        for v in ['v001','v002']:
            self.store(f'out/clip/{v}/timeline.json',dict(id='clip'))
        rows,errors=inputs.select_items([],directory=self.folder/'out/clip',
            identify=inputs.identify_package,versions='all')
        self.assertEqual([r[1] for r in rows],[1,2])
        self.assertFalse(errors)
