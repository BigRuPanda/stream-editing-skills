from test_agent_context import ContextCase
from stream_core import materials as m
from stream_core.acceptance import record_check,remaining_checks

class Visual(ContextCase):
    def test_audio_only_transfer(self):
        from stream_core.visual_checks import picture_proof,carry_visual
        for item in ('long','short'):
            def make(n,first=0,zone='left'):
                movie=self.folder/f'{item}{n}.mp4'
                movie.write_bytes(f'video AAC{n}'.encode())
                def probe(path):
                    return dict(stream_sha256='a'*64,clock=[[first,1],[1,1]],display={'width':1280})
                proof=picture_proof(movie,probe=probe,rules={'zone':zone})
                return m.register(self.folder,dict(item=item,path=movie,kind='technical',version=n,
                                 picture_proof=proof,sound_key=str(n)))
            before=make(1)
            for method in ('frames','detail','listen','audio_measurement','sync_measurement','project_structure'):
                record_check(self.folder,item,before,method=method,owner='qa',scope='all',result='done',required=True,evidence='review')
            self.assertFalse(carry_visual(self.folder,item,before,make(2,first=-1)))
            self.assertFalse(carry_visual(self.folder,item,before,make(3,zone='right')))
            after=make(4)
            rows=carry_visual(self.folder,item,before,after)
            self.assertEqual({q['method'] for q in rows},{'frames','detail'})
            self.assertTrue(all(q['origin']['ref']==before for q in rows))
            self.assertFalse(m.lookup(self.folder,item,'release'))
            record_check(self.folder,item,before,method='frames',owner='qa',scope='all',result='failed',required=True,evidence='changed')
            self.assertTrue(remaining_checks(self.folder,item,after))
            self.assertFalse(carry_visual(self.folder,item,before,make(5)))

    def test_packet_clock_and_mask(self):
        from stream_core.visual_checks import picture_proof,presentation
        from unittest.mock import patch
        from types import SimpleNamespace
        import json
        payload=dict(streams=[dict(width=1920,height=1080,time_base="1/60000")],
                     packets=[dict(pts=i,duration=1000) for i in [0,1000,2500]],format={'start_time':'0'})
        def fake(*args,**kw):
            return SimpleNamespace(stdout=json.dumps(payload))
        def probe(path):
            return presentation('fake',path,'c'*64)
        with patch('subprocess.run',side_effect=fake):
            a=picture_proof(self.src,probe=probe,rules={'privacy':[1,2]})
            payload['packets'][0]['pts'],payload['packets'][1]['pts']=1000,0
            self.assertNotEqual(a,picture_proof(self.src,probe=probe,rules={'privacy':[1,2]}))
            payload['packets'][0]['pts'],payload['packets'][1]['pts']=0,1000
            payload['packets'][-1]['pts']=2501
            self.assertNotEqual(a,picture_proof(self.src,probe=probe,rules={'privacy':[1,2]}))
            payload['packets'][-1]['pts']=2500
            self.assertNotEqual(a,picture_proof(self.src,probe=probe,rules={'privacy':[1,3]}))
