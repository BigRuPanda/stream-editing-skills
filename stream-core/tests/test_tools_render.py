import sys
from test_agent_context import ContextCase,CORE
sys.path.insert(0,str(CORE.parent/'stream-shorts-v2'/'scripts'))
from unittest.mock import patch
from threading import Lock, Event
from stream_core import write_json
from stream_core.batch import map_jobs
from asr_worker import AsrWorker
import shorts,rendering


class Render(ContextCase):
    def test_mixed_render(self):
        argv=['shorts.py','render','--source',str(self.src),'--selection','selection','--out',str(self.root)]
        for k in 'abc':
            argv+=['--plan',str(self.store(k+'.json',{'id':k,'cuts':[]}))]
        first=self.root/'b/v002'
        second=self.root/'c/v001'
        for key,d in [('b',first),('c',second)]:
            write_json(d/'timeline.json',dict(id=key))
            movie=d/(key+'.mp4')
            movie.write_bytes(b'checked')
            rendering.record_revision(movie,dict(picture='old',sound='mix'))
        (second/'c.mp4').write_bytes(b'damaged')
        argv+=['--reuse-from',str(second),'--reuse-from',str(first)]
        built={}
        def process(args,runtime):
            if args.reuse_from:
                rendering.previous_revision(args.reuse_from,args.recipe['id'],strict=True)
            built[args.recipe['id']]=args.reuse_from
        with patch.object(sys,'argv',argv),patch.object(shorts,'Runtime'),patch.object(shorts,'render',process):
            with self.assertRaisesRegex(ValueError,'blocked c'):
                shorts.main()
        self.assertEqual(built,dict(a=None,b=first))

    def test_shared_worker(self):
        worker=AsrWorker('fake','config')
        busy=Lock()
        def exchange(operation,device,**kw):
            self.assertTrue(busy.acquire(blocking=False))
            try:
                return kw['clip']
            finally:
                busy.release()
        with patch.object(worker,'_exchange',exchange):
            self.assertEqual(map_jobs(['a','b','c'],lambda k:worker.call('x','cpu',clip=k),jobs=3),['a','b','c'])

    def test_publish_checks_current_plan(self):
        p=self.store('p.json',{'id':'one'})
        with self.assertRaises(ValueError):
            shorts.check_current_plan(p,{'id':'one','cuts':[]})

    def test_no_silent_rebuild(self):
        with patch.object(rendering,'direct_eligible',return_value=False), \
             patch.object(rendering,'direct_clock',return_value={}), \
             patch.object(rendering,'prepare_project_source'), \
             patch.object(rendering,'revision_inputs',return_value={'sound':'new','picture':'new'}), \
             patch.object(rendering,'build_package',side_effect=AssertionError('unexpected full build')):
            from types import SimpleNamespace
            runtime=SimpleNamespace(tools=SimpleNamespace(ffmpeg='fake'))
            with self.assertRaisesRegex(ValueError,'reuse'):
                with shorts.verified_package(runtime,self.src,dict(id='a'),{},None,self.root,self.root,
                         'cpu',previous=self.folder,saved=dict(sound='old',picture='old')):
                    self.fail('unexpected output')
