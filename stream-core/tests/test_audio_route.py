import sys
import subprocess
from unittest.mock import Mock
from fractions import Fraction
from media_fixture import MediaFixture, K, CFG
from stream_core.original import describe,audio_route,fit_audio


def metadata(offset=0):
    return {'streams':[dict(index=1,codec_type='video',width=1920,height=1080,
                duration='6462.733',r_frame_rate='60/1'),dict(index=0,codec_type='audio',
                codec_name='aac',channels=2,sample_rate='48000',time_base='1/48000',
                start_pts=offset,duration='6462.677')],'format':{'start_time':'0'}}


class Route(MediaFixture):
    def test_short_tail(self):
        info=describe(metadata())
        route=audio_route(info,[(0,6400*48000)])
        self.assertEqual(route['mode'],'embedded')
        self.assertEqual(route['available_end'],310208496)
        self.assertFalse(info['needs_audio_extract'])
        end=info['frames']*800
        clips=[{'in':6400*48000,'out':end,'at':0}]
        self.assertEqual(fit_audio(info,clips)[0]['out'],route['available_end'])

    def test_transition_and_offset(self):
        info=describe(metadata(96))
        a=audio_route(info,[(96,96000)])
        self.assertEqual((a['mode'],a['offset_samples']),('embedded',96))
        self.assertEqual(audio_route(info,[(96,96000),(a['available_end']-10,a['available_end']+1)])['mode'],'wav')
        self.assertEqual(audio_route(dict(info,needs_audio_extract=True),[(96,96000)])['mode'],'wav')

    def test_projects(self):
        src=self.root/'gap.mp4'
        subprocess.run([CFG['ffmpeg'],'-v','error','-f','lavfi','-i','color=s=160x90:r=60:d=2',
                        '-f','lavfi','-i','anullsrc=r=48000:cl=stereo:d=1.94','-c:v','libx264','-c:a','aac',src],check=True)
        for fmt in ('shorts','highlights'):
            subprocess.run([sys.executable,'-B','-c',CHECK,K.parent/f'stream-{fmt}-v2'/'scripts',src,fmt],check=True)


CHECK="""
import sys
from pathlib import Path
from unittest.mock import Mock
sys.path.insert(0,sys.argv[1])
import premiere_project as pp
from media_export import MediaTools
from stream_core import read_json
from stream_core.original import audio_route
src=Path(sys.argv[2])
config=Path(sys.argv[1])/'asr-local.json'
cfg=read_json(config)
tools=MediaTools(cfg['ffmpeg'],cfg['ffprobe'])
info=tools.source_info(src,0)
assert not info['needs_audio_extract']
ref=dict(channels=2,sample_rate=48000,route=audio_route(info,[(0,48000)]))
if sys.argv[3]=='shorts':
    from runtime import Runtime
    import rendering,shorts
    rt=Runtime(config)
    rt.tools.prepare_audio=Mock(side_effect=AssertionError('WAV was requested'))
    data=shorts.source_details(rt,src,0)
    m=shorts.normalize(dict(id='sample',title='test',description='test',
       cuts=[{'in':0,'out':1,'game':[0,0,80,80],'webcam':None}]),data)
    m.update(audio=list(rendering.full_audio_spans(m)),sfx=[],mix_gain_db=0)
    (src.parent/'media').mkdir()
    rendering.prepare_project_source(rt,src,m,src.parent,src.parent,local=True)
    rt.tools.prepare_audio.assert_not_called()
    assert m['project_source']['route']['mode']=='embedded'
    rendering.prepare_graphics(rt,m,src.parent)
    rendering.premiere(src.parent,m)
    rendering.verify_project(src.parent,m)
else:
    timeline=dict(fps='60',width=160,height=90,source_frames=120,audio=ref)
    ep=dict(title='test',frames=60,clips=[{'in':0,'out':60,'at':0}],chapters=[],overlays=[])
    out=src.with_suffix('.prproj')
    pp.build_project(out,src.parent,timeline,src,src,ep)
    pp.verify_project(out,src.parent,timeline,src,src,ep)
    ref['route']['available_end']=12
    try: pp.verify_project(out,src.parent,timeline,src,src,ep)
    except ValueError: pass
    else: raise AssertionError('Changed audio bounds accepted')
"""
