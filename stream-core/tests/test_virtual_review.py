"""Neutral playback, local evidence and handoff regressions."""
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import sys
import unittest

from test_agent_context import CORE
from test_tools_evidence import EvidenceFixture
from stream_core import draft_frames, read_json
from stream_core.frames import FrameResult


class Virtual(EvidenceFixture):
    def setUp(self):
        super().setUp()
        sys.path.insert(0,str(CORE.parent/'stream-highlights-v2/scripts'))
        self.addCleanup(sys.path.pop,0)
        import stream_edit
        self.meta.update(pts_deltas='',video_base='1/60000',container_origin=0,
                         width=1920,height=1080,source_frames=3600,video_index=1)
        self.store('run.json',self.meta)
        self.store('timebase.json',dict(self.meta,units='original_seconds',audio_rate=48000,offset_to_original=0))
        self.args.episode='one'
        self.args.folder=self.folder/'neutral'
        self.args.quiet=True
        self.args.plan=self.store('work.json',dict(episodes=[dict(id='one',keep=[{'in':1,'out':3,'kind':'talk'}])]))
        self.register_work()
        tools=SimpleNamespace(source_info=lambda *_:dict(width=1920,height=1080,frames=3600,fps='60',video_index=1))
        self.out=stream_edit.review_draft(self.args,tools)
        self.ref=self.out['draft_ref']

    def test_changed_work_cannot_restore_an_old_ref(self):
        from stream_core import materials as m
        new=self.store('replacement.json',dict(episodes=[dict(id='one',title='B',keep=[{'in':1,'out':3,'kind':'talk'}])]))
        old=m.lookup(self.folder,'one','work')['ref']
        base=m.register(self.folder,dict(kind='plan',item='one',path=new,parent_ref=old))
        m.select(self.folder,'one','work',base,owner='lead',expected=old)
        with self.assertRaises(ValueError):
            m.select(self.folder,'one','review',self.ref,owner='lead',expected=None)
        def force_old(data,j):
            j['selected']['one']['review']=self.ref
        m.update(self.folder,force_old)
        with self.assertRaises(ValueError):
            draft_frames.bound(self.folder,self.ref)

    def test_adaptive_sheet_keeps_single_picture(self):
        from PIL import Image
        spec=dict(cell=[160,90],windows=[{'in':0,'out':1,'hz':1}])
        args=SimpleNamespace(command='sheets',plan=self.store('adaptive.json',spec),media=None,stream=None,
                             draft_ref=self.ref,detail_source=None,jobs=1,out=self.folder/'pages')
        def read(run,path,index,queries,**kw):
            for q in queries:
                yield FrameResult(q.id,q.t,q.t,Image.new('RGB',q.size or (1920,1080)),None)
        with patch.object(draft_frames,'read_many',read):
            draft_frames.command(args,self.folder)
        with Image.open(args.out/'page-0001.jpg') as img:
            self.assertGreaterEqual(img.width,1280)

    def test_blind_panels(self):
        from PIL import Image
        spec=dict(windows=[{'in':0,'out':2,'hz':1}],panels=[{},dict(crop=[100,0,100,100])])
        args=SimpleNamespace(command='sheets',plan=self.store('windows.json',spec),media=None,stream=None,
                             draft_ref=self.ref,detail_source=None,jobs=1,out=self.folder/'pages')
        def read(run,path,index,queries,**kw):
            self.assertEqual([q.t for q in queries],[1,1,2,2])
            self.assertEqual(queries[1].crop,(150,0,150,150))
            for q in reversed(queries):
                yield FrameResult(q.id,q.t,q.t,Image.new('RGB',(16,16)),None)
        with patch.object(draft_frames,'read_many',read):
            data=read_json(draft_frames.command(args,self.folder))
        self.assertEqual([x['actual'] for x in data['frames']],[0,0,1,1])
        self.assertNotIn('source_',str(data))
        self.assertTrue((args.out/'page-0001.jpg').exists())
        Path(self.out['cuts']).write_text('changed')
        with self.assertRaises(ValueError):
            draft_frames.bound(self.folder,self.ref)

    def test_superseded_attempt_is_invisible(self):
        from stream_core.recheck import current_review
        from stream_core import write_json
        write_json(current_review(self.folder,'one'),dict(status='incomplete'))
        with self.assertRaises(ValueError):
            draft_frames.bound(self.folder,self.ref)

    def test_missing_run(self):
        import stream_edit
        with self.assertRaisesRegex(ValueError,'--run'):
            stream_edit.review_draft(SimpleNamespace(folder=self.root/'empty'),None)
        self.assertFalse((self.root/'empty').exists())

    def test_window(self):
        import review_samples as rs
        dest=self.folder/'views'
        def fake(tools,tmp,timeline,video,audio,part,**kwargs):
            self.assertEqual(part['id'],'draft')
            self.assertEqual(part['frames'],30)
            self.assertEqual(part['clips'][0]['in'],75)
            self.assertEqual(part['source_audio'][0]['in'],60000)
            self.assertFalse(part.get('webcams'))
            (tmp/(part['id']+'.mp4')).write_bytes(b'test')
        with patch.object(rs,'render',fake):
            rs.blind_windows(self.folder,self.ref,[('0.25','0.75')],dest,object())
        self.assertEqual((dest/'001.mp4').read_bytes(),b'test')
        self.assertNotIn('source_',str(read_json(dest/'windows.json')))
        with self.assertRaises(ValueError):
            rs.blind_windows(self.folder,self.ref,[(0,3)],self.folder/'bad',object())
        self.assertFalse((self.folder/'bad').exists())

    def test_join_audio(self):
        import review_samples as rs
        clips=[{'at':0,'in':60,'out':120},{'at':60,'in':240,'out':300}]
        alt=[{'at':44000,'in':188000,'out':192000,'fade_in':4000}]
        part,skip,skip_audio=rs.sample_part('test',clips,Fraction(60),120,
            dict(source_audio_alt=alt),58,63)
        self.assertEqual([x['in'] for x in part['clips']],[115,240])
        self.assertEqual((skip,skip_audio),(3,2400))
        self.assertEqual(part['source_audio_alt'][0]['fade_in'],4000)

class Local(unittest.TestCase):
    def test_only_local_transcript_affects_edge(self):
        from stream_core.draft_changes import _edge_keys
        m=dict(source_id='v',fps='60',analysis_source=str(Path('original').resolve()),analysis_track=0)
        ep=dict(keep=[dict(kind='talk'),dict(kind='talk')])
        def key(docs,idx=1,roles=None,word="w1",text="word"):
            report=dict(cuts=[[0,2],[3,4]],checks=[{},dict(words=[dict(pass_index=idx,text=text,word_id=word,start=2.2,end=2.5)]),{}])
            return _edge_keys(m,report,docs,[],roles or {},ep,{})[1]
        local=dict(source='original',audio_track=0,ranges=[{'in':2,'out':3}],segments=[])
        far=dict(local,ranges=[{'in':20,'out':21}])
        self.assertEqual(key([local]),key([far,local],2))
        self.assertEqual(key([local]),key([local,far]))
        self.assertEqual(key([local]),key([local],word='w12'))
        self.assertNotEqual(key([local]),key([local],text='different'))
        self.assertNotEqual(key([local]),key([]))
        self.assertNotEqual(key([local]),key([dict(local,model='other')]))
        role={'intervals':{},'words':{'1':{'in':1,'out':2,'speaker':None}}}
        self.assertNotEqual(key([local]),key([local],roles=role))
        with self.assertRaises(ValueError):
            key([dict(far,audio_track=2)])

    def test_auto_context(self):
        sys.path.insert(0,str(CORE.parent/'stream-highlights-v2/scripts'))
        self.addCleanup(sys.path.pop,0)
        import review_samples as rs
        doc=dict(version=3,pending=[0,2])
        result=rs.pending_windows(doc,[(0,1),(3,4)],Fraction(30),.5)
        self.assertEqual([(w['id'],w['start'],w['end']) for w in result],[(0,0,15),(2,45,60)])


class Compose(EvidenceFixture):
    def test_only_explicit_parts(self):
        sys.path.insert(0,str(CORE.parent/'stream-highlights-v2/scripts'))
        self.addCleanup(sys.path.pop,0)
        import stream_edit
        base=self.store('series.json',dict(episodes=[dict(id='first',type='game'),dict(id='second',title='B')],shared=[],watch=[]))
        episode=dict(id='first',title='A',keep=[{'in':1,'out':3,'kind':'talk'}],music=[dict(file='music/example.wav')])
        item=self.store('first/episode.json',episode)
        words=self.store('first/censors.json',[dict(id='m1',word={'in':1.2,'out':1.5})])
        out=self.folder/'map.json'
        action=lambda:stream_edit.assemble_plan(base,[('first',item)],[words],out)
        action()
        doc=read_json(out)
        self.assertEqual(doc['episodes'],[episode,dict(id='second',title='B')])
        self.assertEqual(doc['censors'],read_json(words))
        self.assertNotIn('title',read_json(base)['episodes'][0])
        with self.assertRaises(FileExistsError):action()
        with self.assertRaises(ValueError):
            stream_edit.assemble_plan(base,[('second',item)],[],self.folder/'bad.json')
        self.assertFalse((self.folder/'bad.json').exists())
