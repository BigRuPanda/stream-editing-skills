import sys
from test_agent_context import ContextCase,CORE
sys.path.insert(0,str(CORE.parent/'stream-shorts-v2'/'scripts'))
from fractions import Fraction
from unittest.mock import patch,Mock
from contextlib import ExitStack
from types import SimpleNamespace
import gzip
from stream_core import read_json,write_json
import rendering as r
import editorial


class Verify(ContextCase):
    def setUp(self):
        super().setUp()
        self.stage=self.folder/'a/.building-1'
        self.final=self.stage.parent/'v001'
        (self.stage/'media').mkdir(parents=True)
        for name in ['a.mp4','edit.json','publication.txt','subtitles.srt']:
            (self.stage/name).write_text('fixture')
        (self.stage/'a.prproj').write_bytes(gzip.compress(str(self.stage/'media/item').encode()))
        self.data=dict(id='a',version=1,package_schema=2,frames=60,censors=[],project_source={'video':str(self.src)},
                       source={'path':str(self.src)})
        write_json(self.stage/'timeline.json',self.data)
        self.runtime=Mock(config={'ffmpeg':'fake'})
        self.runtime.media.stream_duration.return_value=Fraction(1)
        self.runtime.tools.probe.return_value=dict(streams=[
            dict(codec_name='h264',width=r.WIDTH,height=r.HEIGHT,avg_frame_rate='60/1',nb_frames=60),
            dict(codec_name='aac',channels=2,sample_rate=48000)])
        stack=self.enterContext(ExitStack())
        for module,name,val in [(r,'srt_text','fixture'),(r,'check_publication',None),
                (r,'verify_audio_sync',None)]:
            stack.enter_context(patch.object(module,name,return_value=val))
        self.project=stack.enter_context(patch.object(r,'verify_project'))
        self.heavy=stack.enter_context(patch.object(r,'verify_layout'))

    def test_move_and_reuse(self):
        r.verify(self.runtime,self.stage,decode=True,scratch=self.root)
        self.assertTrue(r.relocate(self.stage,self.final,'a'))
        self.assertEqual(self.project.call_args.args[0],self.final)
        r.verify(self.runtime,self.final,decode=True,scratch=self.root)
        self.assertEqual(self.heavy.call_count,1)
        self.src.write_text('other file')
        self.assertFalse(r.verified_steps(self.final,self.data,self.runtime))

    def test_failed_relocation(self):
        r.verify(self.runtime,self.stage,decode=True,scratch=self.root)
        self.project.side_effect=ValueError('bad link')
        with self.assertRaises(ValueError):
            r.relocate(self.stage,self.final,'a')
        self.assertFalse((self.final/'a.verified.json').exists())

    def test_forced_decode(self):
        r.verify(self.runtime,self.stage,decode=True,scratch=self.root)
        r.verify(self.runtime,self.stage,decode=True,scratch=self.root,force_decode=True)
        self.assertEqual(self.runtime.tools.encode.call_count,2)

    def test_release_order(self):
        selection={i:dict(id=i,number=1,purpose='story') for i in 'abc'}
        rows=[]
        for k in 'ca':
            folder=self.root/k/'v001'
            write_json(folder/'timeline.json',dict(id=k,editorial=dict(run_id='x',clip=selection[k])))
            for name in (k+'.mp4',k+'.prproj','publication.txt','edit.json','timeline.json'):
                if name!='timeline.json':
                    (folder/name).write_text('x')
            from stream_core.package import seal,bind_acceptance
            seal(folder,k,dict(movie=folder/(k+'.mp4')))
            bind_acceptance(folder,k,dict(id=k,version=1,run_id='x',decision='d'*64),
                            dict(id=k,version=1,run_id='x',approved=['final'],pending=[],status='ok'))
            rows.append(dict(id=k,package=str(folder)))
        handoff=self.root/'order.json'
        with patch.object(editorial,'active',return_value=selection),patch.object(editorial,'receipt',side_effect=lambda d,m:m['editorial']), \
             patch.object(r,'check_short'),patch.object(editorial,'check_publication'), \
             self.assertRaisesRegex(ValueError,'blocked b'):
            editorial.release(dict(run_id='x',revisions=[]),dict(clips=rows),self.root,handoff,jobs=2)
        self.assertEqual([x['id'] for x in read_json(handoff)['rows']],['a','c'])

    def test_force_failure_revokes_receipt(self):
        r.verify(self.runtime,self.stage,decode=True,scratch=self.root)
        self.heavy.side_effect=ValueError('bad layout')
        with self.assertRaisesRegex(ValueError,'bad layout'):
            r.verify(self.runtime,self.stage,decode=True,scratch=self.root,force=True)
        with self.assertRaises(ValueError):
            r.check_short(self.stage,'a',self.data)
        self.assertEqual(r.verified_steps(self.stage,self.data,self.runtime),set())
        self.heavy.side_effect=None
        r.verify(self.runtime,self.stage,decode=True,scratch=self.root)
        self.assertEqual(self.heavy.call_count,3)
