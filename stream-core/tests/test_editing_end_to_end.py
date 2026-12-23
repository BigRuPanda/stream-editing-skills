from test_agent_context import ContextCase,CORE,write_json
from test_local_audio import muted
from unittest.mock import patch
from contextlib import redirect_stdout,redirect_stderr
from pathlib import Path
import sys,json,hashlib,io
from stream_core import read_json,materials as m
from stream_core.package import seal,require_selected
from stream_core.review import draft_binding
from stream_core.workflow import release_rows


class EndToEnd(ContextCase):
    def test_fort_and_delayed_revision(self):
        sys.path.insert(0,str(CORE.parent/'stream-highlights-v2/scripts'))
        import stream_edit as edit
        import analysis
        cfg=self.store('cfg.json',dict(ffmpeg='fake',ffprobe='fake'))
        self.meta.update(config=str(cfg),config_hash=m.file_hash(cfg),duration=650,source_frames=39000)
        self.store('run.json',self.meta)
        self.store('timebase.json',dict(self.meta,units='original_seconds',audio_rate=48000,offset_to_original=0))
        asr=self.store('asr.json',dict(run_id='current',source=str(self.src),audio_track=0,engine='gigaam',duration=650,offset=0,
                                         segments=[],ranges=[{'in':0,'out':650}]))
        m.register(self.folder,dict(path=asr,kind='asr_windows'))
        def cli(fn,*args):
            with patch.object(sys,'argv',['cli',*map(str,args)]),redirect_stdout(io.StringIO()) as out,redirect_stderr(io.StringIO()):
                value=fn()
            return value or json.loads(out.getvalue().strip().splitlines()[-1])
        def core(*args):
            return cli(analysis.main,*args,'--run',self.folder)
        core('speakers','--asr',asr)
        def ep(key,a,b):
            return dict(id=key,type='game',keep=[{'in':a,'out':b,'kind':'game'}])
        plan=self.store('plan.json',dict(watch=[],episodes=[ep('fort',1,367),ep('friend',400,470),ep('mod',500,600)]))
        m.assign(self.folder,'fort','lead','editor',spans=[[1,367]])
        with patch.object(edit.MediaTools,'source_info',return_value=dict(fps='60',width=1920,height=1080,video_index=1,frames=39000)),patch.object(edit,'render',side_effect=AssertionError('unexpected render')),patch('stream_core.measure.run_tool',side_effect=muted):
            review=cli(edit.main,'review-draft','--run',self.folder,'--submit',plan,'--owner','lead','--episode','fort','--json')
        self.assertTrue(review['selected'])
        blind=json.loads(core('materials','--view','blind','--id','fort','--ref',review['draft_ref']))[0]
        self.assertEqual(Path(blind['draft']).name,'draft.json')
        manifest=read_json(Path(blind['draft']))
        self.assertEqual(set(manifest),{'kind','width','height','fps','frames'})
        self.assertEqual((manifest['kind'],manifest['frames']),('virtual',21960))
        self.assertNotIn('work_ref',blind)
        self.assertNotIn('source_',Path(blind['cuts']).read_text())
        self.assertIsNone(m.lookup(self.folder,'fort','release'))
        check=dict(method='frames',owner='review_01',scope={'pass':'independent','frames':[[0,21960]]},
                   evidence='observations',required=True,result='done')
        core('review','--stage','check','--scene',self.store('passed.json',dict(check,id='fort',ref=review['draft_ref'])))
        core('remarks','finish','--id','fort','--owner','review_01','--revision',0,'--work-ref',review['work_ref'])
        decision=dict(id='fort',version=review['version'],work_ref=review['work_ref'],attempt=review['attempt'],
                      draft_ref=review['draft_ref'],decisions=['sound checked'])
        def prepare(opts,tools):
            opts.bundle.mkdir()
            state=read_json(self.folder/'review/fort.json')
            write_json(opts.bundle/'timeline.json',dict(episodes=[dict(id='fort',draft_binding=draft_binding(state))]))
        def delivery(tools,folder,*args,**kwargs):
            movie=folder/'fort.mp4';movie.write_bytes(b'checked')
            seal(folder,'fort',dict(movie=movie,timeline=folder/'timeline.json'))
            core('remarks','update','--id','fort','--owner','review_01','--data','{"remark":"Late note"}')
        def package(folder,*_,**kwargs):
            return read_json(folder/'timeline.json'),self.src,self.src
        with patch.object(edit,'prepare',prepare),patch.object(edit,'package_files',package),patch.object(edit,'check_episode_assets'),patch.object(edit,'deliver_episode',delivery):
            output=cli(edit.main,'build','--run',self.folder,'--episode','fort','--owner','lead','--decision',self.store('decision.json',decision))
        technical=output['items']['fort']
        self.assertTrue(technical['technical_verified'])
        self.assertFalse(technical['final'])
        legacy=self.store('legacy.json',dict(decision,movie=technical['path'],spans=[{'in':1,'out':367}],handles=[]))
        final=self.store('final.json',dict(decision,technical_ref=technical['ref'],checks=[dict(check,scope='all')]))
        for request in (legacy,final):
            with self.assertRaisesRegex(ValueError,'Late note'):
                core('review','--stage','final','--scene',request,'--select','--owner','lead')
        self.assertIsNone(m.lookup(self.folder,'fort','release'))
        result=json.loads(core('remarks','update','--id','fort','--owner','review_01','--data',
                            '{"id":1,"rev":1,"status":"verified","decision":"Checked in MP4"}'))
        core('remarks','finish','--id','fort','--owner','review_01','--revision',result['revision'])
        with self.assertRaisesRegex(ValueError,'visual'):
            core('review','--stage','final','--scene',legacy,'--select','--owner','lead')
        self.assertIsNone(m.lookup(self.folder,'fort','release'))
        core('review','--stage','final','--scene',final,'--select','--owner','lead')
        self.assertEqual(require_selected(Path(technical['path']).parent,'fort')['id'],'fort')
        result=release_rows(self.folder,[],require_cover=False)
        self.assertEqual(result['ready'],['fort'])
        self.assertEqual(list(result['blocked']),['friend','mod'])
