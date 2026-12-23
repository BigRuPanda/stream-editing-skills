from concurrent.futures import ThreadPoolExecutor
from test_agent_context import ContextCase
from pathlib import Path
from stream_core import materials as m,read_json
class Versions(ContextCase):
    def test_same_scene_two_maps(self):
        from stream_core.plan_versions import submit_plan
        self.store('roles.json',dict(scenes={'a':dict(version=6),'b':dict(version=6)}))
        def create(n):
            return self.store(f'{n}/map.json',dict(episodes=[dict(id='a',webcams=[n],overlays=[{'file':'x.wav'}]),dict(id='b')]))
        files=[create(n) for n in range(3)]
        for i,f in enumerate(files):(f.parent/'x.wav').write_bytes(bytes([i]))
        def go(i,expected=None):return submit_plan(self.folder,'a',files[i],owner='lead',expected=expected)
        sibling=submit_plan(self.folder,'b',files[0],owner='lead',expected=None)
        a=go(0)
        self.assertEqual(go(0,a['ref'])['ref'],a['ref'])
        files[0].write_text('{}')
        self.assertEqual(read_json(Path(a['path']))['episodes'][0]['webcams'],[0])
        with ThreadPoolExecutor(2) as pool:
            result=list(pool.map(lambda i:go(i,a['ref']),[1,2]))
        self.assertEqual(sorted(r['status'] for r in result),['conflict','selected'])
        chosen=m.lookup(self.folder,'a','work')
        self.assertEqual(chosen['version'],6)
        self.assertNotEqual(chosen['ref'],a['ref'])
        self.assertNotEqual(chosen['base_dir'],str(files[0].parent))
        self.assertEqual(m.lookup(self.folder,'b','work')['ref'],sibling['ref'])
        with self.assertRaises(ValueError):submit_plan(self.folder,'a',files[1],owner='other',expected=None)
