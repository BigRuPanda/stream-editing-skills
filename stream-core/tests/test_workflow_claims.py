from test_agent_context import ContextCase
from concurrent.futures import ThreadPoolExecutor
from threading import Event
import json

class Claims(ContextCase):
    def test_same_zoom_two_callers(self):
        from stream_core.result_claims import run_once
        created=[]
        go,started=Event(),Event()
        def produce(folder):
            created.append(folder)
            started.set()
            go.wait(3)
            (folder/'zooms.json').write_text('{"status":"ready"}')
        def verify(folder):
            self.assertEqual(json.loads((folder/'zooms.json').read_text())['status'],'ready')
            return folder/'zooms.json'
        spec={'item':'id','kind':'zoom','inputs':'checked'}
        args=(self.folder,spec,produce,verify)
        with ThreadPoolExecutor(2) as pool:
            one=pool.submit(run_once,*args)
            self.assertTrue(started.wait(2))
            self.assertEqual(run_once(*args,wait=False)['status'],'busy')
            two=pool.submit(run_once,*args)
            go.set()
            first,second=one.result(),two.result()
        self.assertEqual(len(created),1)
        self.assertEqual(first['ref'],second['ref'])
        self.assertEqual(second['action'],'reused')
        other=run_once(self.folder,dict(spec,inputs='changed'),produce,verify)
        self.assertNotEqual(first['path'],other['path'])
        def fail(folder):raise ValueError('bad input')
        with self.assertRaisesRegex(ValueError,'bad input'):
            run_once(self.folder,dict(spec,inputs='failed'),fail,verify)

    def test_no_infinite_wait(self):
        from stream_core.result_claims import owner_alive
        import os
        self.assertTrue(owner_alive(os.getpid()))
        self.assertFalse(owner_alive(-2))
