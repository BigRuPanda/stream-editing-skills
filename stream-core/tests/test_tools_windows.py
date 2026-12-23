import sys
from test_agent_context import ContextCase,CORE
sys.path.insert(0,str(CORE.parent/'stream-shorts-v2'/'scripts'))
from stream_core import read_json
import review_context as rc
from types import SimpleNamespace
from unittest.mock import patch


class Windows(ContextCase):
    def test_independent_windows(self):
        src=self.store('word.json',dict(run_id='current',source=str(self.src),engine='gigaam',audio_track=0,
            ranges=[{'in':0,'out':30}],speaker_turns=[dict(start=12,end=13,speaker=s) for s in 'AB'],
            segments=[dict(start=12,end=13,text='voice',speaker_overlap=True)]))
        out=self.root/'views'
        windows=[dict(id='a-1',start=10,end=15,cut=[[10,11],[14,15]],trial=True),
                 dict(id='bad',start=10,end=7),dict(id='a-2',start=12,end=14)]
        args=SimpleNamespace(run=self.folder,start=None,end=None,source=self.src,audio_track=0,
            asr=[src],cut=None,out=out,trial=False,jobs=3,ids=None)
        class Tools:
            def encode(self,*items):
                items[-1].write_bytes(b'fake')
        with patch.object(rc,'source_details',return_value={'frames':3600,'video_index':1,'audio_track':0}), \
             patch.object(rc,'contact_sheet',return_value=[]),patch.object(rc,'trial_preview',return_value={'built':True}):
            summary=rc.collect_windows(args,SimpleNamespace(tools=Tools()),windows)
        self.assertEqual(list(summary['ready']),['a-1','a-2'])
        self.assertIn('bad',summary['blocked'])
        self.assertEqual(read_json(out/'a-1/speakers.json')['speakers'][0]['speaker_ids'],['A','B'])
        self.assertIn('trial',read_json(out/'a-1/context.json'))
        self.assertNotIn('trial',read_json(out/'a-2/context.json'))

    def test_null_row_isolated(self):
        path=self.store('items.json',dict(windows=[None,{'id':'../oops'},{'id':'ok','start':0,'end':1}]))
        out=self.root/'views'
        args=SimpleNamespace(windows=[path],folder=None,ids=None,run=None,source=self.src,out=out,
            jobs=2,start=None,end=None,cut=None,trial=False,verbose=False,asr=[])
        def mock_collect(opts,runtime):
            from stream_core import write_json
            write_json(opts.out/'context.json',{})
            return opts.out/'context.json'
        with patch.object(rc,'collect',mock_collect),self.assertRaises(ValueError):
            rc.context_command(args,None)
        self.assertTrue((out/'ok/context.json').is_file())
        self.assertEqual(len(read_json(out/'index.json')['blocked']),2)
