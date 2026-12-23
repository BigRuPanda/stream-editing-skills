import sys
from unittest.mock import patch
from types import SimpleNamespace
from fractions import Fraction
from test_agent_context import ContextCase, CORE
from PIL import Image
from stream_core.frames import FrameResult
sys.path.append(str(CORE.parent/'stream-highlights-v2'/'scripts'))
from zoom_preview import preview_window
import zoom_comparison as compare


class ZoomPairs(ContextCase):
    def setUp(self):
        super().setUp()
        self.clips=[{'in':0,'out':90,'at':0}]
        rect=dict(left=0,top=0,width=16,height=16)
        self.camera={'in':10,'out':40,'at':10,'crop':rect,'box':rect,
                     'motion':[(10,0),(15,1),(32,1),(39,0)]}
        self.w=preview_window(self.camera,self.clips,90,10)
        self.w.update(fps='60',pair_key='test')
        for side in ['original','zoom']:
            (self.folder/(side+'.mp4')).write_bytes(b'fake')

    def test_ramps_and_static(self):
        points=compare.sample_frames(self.w,Fraction(60))
        self.assertTrue({0,10,15,32,39,49}<=set(points))
        self.assertEqual(points,sorted(set(points)))
        tiny=preview_window({'in':1,'out':2,'at':1,'box':{}},self.clips,90,0)
        self.assertEqual(compare.sample_frames(tiny,Fraction(60)),[0])

    def test_paired_frames(self):
        tools=SimpleNamespace(ffmpeg='fake',ffprobe='fake')
        def read(cfg,media,stream,requests,**kw):
            for q in reversed(requests):
                img=Image.new('RGB',(32,18),'blue')
                yield FrameResult(q.id,q.t,q.t,img)
        with patch.object(compare,'read_many',read):
            data=compare.compare_pair(self.folder,self.w,tools)
        self.assertTrue(data['complete'])
        self.assertTrue((self.folder/'webcam.jpg').exists())
        self.assertFalse((self.folder/'comparison.mp4').exists())
        def missing(cfg,media,stream,requests,**kw):
            for q in requests:
                yield FrameResult(q.id,q.t,None,None,'missing')
        with patch.object(compare,'read_many',missing):
            self.assertFalse(compare.compare_pair(self.folder,self.w,tools)['complete'])

    def test_context_revision(self):
        key=compare.pair_key(self.w,'source',{'track':0})
        self.assertEqual(key,compare.pair_key(dict(self.w,title='new'),'source',{'track':0}))
        self.assertNotEqual(key,compare.pair_key(dict(self.w,original=[]),'source',{'track':0}))
        self.assertNotEqual(key,compare.pair_key(self.w,'source',{'track':1}))

    def test_webcam_original_uses_own_crop(self):
        self.w['target']['crop']=dict(left=0,top=0,width=4,height=4)
        def read(cfg,media,stream,requests,**kw):
            for q in requests:
                img=Image.new('RGB',(32,18),'blue')
                img.paste('red',(0,0,4,4))
                yield FrameResult(q.id,q.t,q.t,img)
        with patch.object(compare,'read_many',read):
            compare.compare_pair(self.folder,self.w,SimpleNamespace(ffmpeg='fake',ffprobe='fake'))
        with Image.open(self.folder/'webcam.jpg') as pic:
            self.assertEqual(pic.width,32)
            self.assertGreater(pic.getpixel((pic.width//4,8))[0],200)
            self.assertGreater(pic.getpixel((pic.width*3//4,8))[2],200)

    def test_balanced_pairs(self):
        points=list(range(7))
        def decode(cfg, path, stream, requests, **kwargs):
            for q in requests:
                yield FrameResult(q.id,q.t,q.t,Image.new('RGB',(960,540),'green'))
        with patch.object(compare,'read_many',decode), patch.object(compare,'sample_frames',return_value=points):
            data=compare.compare_pair(self.folder,self.w,SimpleNamespace(ffmpeg='fake',ffprobe='fake'))
        self.assertEqual([r['comparison'] for r in data['frames']],
                         ['comparison.jpg']*4 + ['comparison-02.jpg']*3)
        self.assertEqual(data['pair_key'], 'test')
        self.assertNotEqual(data['sheet_key'],compare.evidence_digest(['pages-2','test',self.w['first'],points]))

    def _render_edited(self, change):
        import json,stream_edit as edit
        from stream_core import write_json
        clips=[{'in':4*i+1,'out':4*i+3,'kind':'game',
                'zoom':dict(x=.5,y=.5,scale=1.5)} for i in range(7)]
        episode=dict(id='episode',keep=clips)
        args=SimpleNamespace(plan=self.store('map.json',dict(episodes=[episode])),source=self.src,
            episode='episode',run=None,audio_track=0,all=True,zoom=[],source_time=[],jobs=1,
            reuse_from=None,folder=self.root/'renders',context=0,hz=None,side_by_side=False)
        info=dict(fps='60',frames=3600,width=320,height=180,video_index=1)
        tools=SimpleNamespace(ffmpeg='fake',ffprobe='fake')
        calls=[]
        def render(stage,window,*a):
            calls.append(1)
            if len(calls)==1:
                change(episode)
                write_json(args.plan,dict(episodes=[episode]))
        stamps=[]
        def compare_stage(stage,window,*a,**kw):
            stamps.append(window['first'])
            return {'complete':True}
        with patch.object(edit,'preview_inputs',return_value=(self.src,info,{},json.loads(json.dumps(episode)))), \
             patch.object(compare,'render_pair',render),patch.object(compare,'compare_pair',compare_stage):
            try: edit.preview_zoom(args,tools)
            except ValueError:
                if not (args.folder/'zooms.json').exists():raise
        return json.loads((args.folder/'zooms.json').read_text(encoding="utf-8"))['items'],calls,stamps

    def test_edit_during_render(self):
        def change(ep):
            ep['title']='new'
            ep['keep'][-1]['zoom']['scale']=1.8
        rows,calls,_=self._render_edited(change)
        self.assertEqual([x['status'] for x in rows],['ready']*6+['blocked'])

    def test_title_only(self):
        rows,_,_=self._render_edited(lambda ep:ep.update(title='new'))
        self.assertEqual(sum(r['status']=='ready' for r in rows),7)

    def test_label_shift(self):
        rows,calls,stamps=self._render_edited(lambda ep:ep['keep'].insert(0,{'in':0,'out':1,'kind':'game'}))
        self.assertEqual(len(calls),7)
        self.assertEqual(stamps[:2],[0,60])
        self.assertEqual(sum(r['status']=='ready' for r in rows),7)

    def test_source_change(self):
        rows,_,_=self._render_edited(lambda ep:self.src.write_bytes(b'changed source'))
        self.assertTrue(all(r['status']=='blocked' for r in rows))

    def test_ambiguous_target(self):
        from zoom_preview import matching_zoom
        row=dict(start=5,end=15,target=self.camera)
        with self.assertRaises(ValueError):matching_zoom(row,[row,row])
