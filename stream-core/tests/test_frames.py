import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

K = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(K))
S = K.parent / 'stream-shorts-v2' / 'scripts'
L = K.parent / 'stream-highlights-v2' / 'scripts'
CONFIG = S / 'asr-local.json'
CFG = json.loads(CONFIG.read_text(encoding='utf-8-sig'))


from media_fixture import MediaFixture


class Frames(MediaFixture):
    def test_nearest_within_span_and_exclusive_out(self):
        from stream_core.frames import FrameRequest,read_many
        path=self.media(variable=True)
        requests=[
            FrameRequest("tie",40/30,(0,8),"near"),
            FrameRequest("later",40.2/30,(0,8),"near"),
            FrameRequest("first",40/30,(40/30,8),"near"),
            FrameRequest("end",41/30,(0,41/30),"near"),
            FrameRequest("empty",40/30,(40/30,41/30),"near"),
            FrameRequest("exact",40/30,(0,8),"exact",required=True),
            FrameRequest("tail",8,(0,8),"near"),
        ]
        hits={hit.id:hit for hit in read_many(CONFIG,path,0,requests)}
        self.assertEqual(len(hits),len(requests))
        for key,tick in [('tie',39),('later',41),('first',41),('end',39),('tail',239)]:
            self.assertAlmostEqual(hits[key].actual,tick/30)
        for key in ('empty','exact'):
            self.assertIsNone(hits[key].image)
            self.assertIsNone(hits[key].actual)

    def test_missing_packet_times_use_decoded_frames_with_origin(self):
        from stream_core.frames import FrameRequest,read_many
        video=self.root/'offset.mkv'
        subprocess.run([CFG['ffmpeg'],'-v','error','-i',self.media(variable=True),
                        '-map','0:v','-c','copy','-output_ts_offset','3.1',video],check=True)
        real_run=subprocess.run
        def partial(cmd,*args,**kwargs):
            if '-read_intervals' in cmd:
                return subprocess.CompletedProcess(cmd,1,stdout=b'4400\nN/A\n')
            return real_run(cmd,*args,**kwargs)
        requests=[FrameRequest('before',1.31,(1.2,1.4),'near',crop=(0,0,32,32)),
                  FrameRequest('after',1.354,(1.2,1.4),'near'),
                  FrameRequest('exact',1.367,(1.2,1.4),'exact'),
                  FrameRequest('gap',1.333,(1.2,1.4),'exact'),
                  FrameRequest('first',0,(0,.1),'near'),
                  FrameRequest('last',7.99,(7.9,8),'last')]
        with patch('stream_core.frames.subprocess.run',side_effect=partial):
            hits={hit.id:hit for hit in read_many(CONFIG,video,0,requests)}
        self.assertEqual(hits['before'].image.size,(32,32))
        for key,t in [('before',1.3),('after',1.367),('exact',1.367),('first',0),('last',7.967)]:
            self.assertAlmostEqual(hits[key].actual,t)
        self.assertIsNone(hits['gap'].image)

    def test_nearest_across_long_gaps_and_at_bounds(self):
        from stream_core.frames import FrameRequest,read_many
        path=self.root/'gap.mp4'
        subprocess.run([CFG['ffmpeg'],'-v','error','-i',self.media(),'-vf',
                        "select='eq(n,30)+eq(n,210)'",'-fps_mode','passthrough',
                        '-c:v','libx264','-c:a','copy',path],check=True)
        queries=[FrameRequest(str(i),t,(a,b),'near') for i,(a,t,b) in enumerate(
            [(0,0,8),(0,3.8,8),(0,4.2,8),(1.1,3.8,8),(0,8,8)])]
        hits={int(hit.id):hit.actual for hit in read_many(CONFIG,path,0,queries)}
        self.assertEqual(hits,{0:1,1:1,2:7,3:7,4:7})

    def test_review_sheet_uses_near_without_weakening_exact_or_required_at(self):
        from stream_core.frames import FrameRequest
        from stream_core.sheets import make_sheet
        requests=[FrameRequest(str(i),40/30,(0,8),mode,required=required)
                  for i,(mode,required) in enumerate([('at',False),('exact',True),('at',True)])]
        overview,exact,at=make_sheet(CONFIG,self.media(variable=True),0,requests,self.root/'frames.jpg')
        self.assertAlmostEqual(overview['actual'],39/30)
        self.assertEqual(exact['status'],'incomplete')
        self.assertAlmostEqual(at['actual'],41/30)

    def test_last_frame(self):
        from stream_core.frames import FrameRequest,read_many
        for fps in (30,60):
            q=FrameRequest("last",479/60,(0,8),"last")
            [result]=read_many(CONFIG,self.media(fps),0,[q])
            self.assertAlmostEqual(result.actual,(8*fps-1)/fps,places=6)

    def test_end_is_exclusive(self):
        from stream_core.frames import FrameRequest,read_many
        [miss]=read_many(CONFIG,self.media(variable=True),0,[FrameRequest('v',40/30,(40/30,41/30),'exact')])
        self.assertIsNone(miss.image)
        self.assertTrue(miss.reason)

    def test_damaged_tail(self):
        from stream_core.frames import FrameRequest,read_many
        video=self.media()
        video.write_bytes(video.read_bytes()[:video.stat().st_size//2])
        [miss]=read_many(CONFIG,video,0,[FrameRequest('tail',7.99,(7.8,8),'last',required=True)])
        self.assertIsNone(miss.image)
        self.assertTrue(miss.reason)

    def test_same_path_new_content(self):
        from stream_core.frames import FrameRequest,read_many
        requests=[FrameRequest('a',1,(0,2),'at'),FrameRequest('b',1,(0,2),'at',(0,0,50,50))]
        video=self.media(color='red')
        alt=self.media(fps=31,color='blue')
        a,b=video.read_bytes(),alt.read_bytes()
        size=max(len(a),len(b))
        colors=[]
        for raw in (a,b):
            video.write_bytes(raw.ljust(size,bytes(1)))
            x,y=read_many(CONFIG,video,0,requests)
            self.assertNotEqual(x.image.size,y.image.size)
            self.assertEqual(x.actual,y.actual)
            colors.append(x.image.getpixel((0,0)))
        self.assertNotEqual(*colors)
