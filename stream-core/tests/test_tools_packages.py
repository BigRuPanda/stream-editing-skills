import sys
from types import SimpleNamespace
from unittest.mock import patch
from test_agent_context import ContextCase
import analysis


class Packages(ContextCase):
    def check_batch(self, kind, failures):
        paths=[self.store(f'{k}/timeline.json',dict(id=k)).parent for k in 'abc']
        checked=set()
        def verify(folder,*args):
            checked.add(folder.name)
            if folder.name in failures:
                raise ValueError('missing media')
        def files(folder,*args,**kw):
            return {'episodes':[{'id':folder.name}]},None,None
        args=SimpleNamespace(bundle=paths,id=list('abc'),source=None,format=kind,runtime_config=None,jobs=2)
        adapter=SimpleNamespace(check_short=verify,check_episode=verify,package_files=files,
                                check_episode_assets=lambda *a:None)
        with patch.dict(sys.modules,{'rendering':adapter,'stream_edit':adapter}):
            with self.assertRaises(ValueError) as error:
                analysis.check_packages(args)
        self.assertEqual(checked,set('abc'))
        for slug in failures:
            self.assertIn('blocked '+slug+':',str(error.exception))

    def test_broken_middle_package(self):
        for kind in ['highlights','shorts']:
            self.check_batch(kind,'b')

    def test_shared_dependency(self):
        self.check_batch('highlights','ac')
