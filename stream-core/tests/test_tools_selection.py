import sys
from test_agent_context import ContextCase,CORE
sys.path.insert(0,str(CORE.parent/'stream-shorts-v2'/'scripts'))
from stream_core import review,read_json
from stream_core.roles import load_card
from stream_core.media_identity import file_identity
from editorial import active,freeze,selection_status


class Selection(ContextCase):
    def test_partial_selection(self):
        src=self.store('input.json',dict(run_id='current',source=str(self.src),audio_track=0,segments=[]))
        self.store('speaker-summary.json',dict(run_id='current',asr=str(src),asr_id=file_identity(src)))
        card=load_card(self.folder,self.meta)
        card['scenes']={k:dict(id=k,version=1,spans=[{'in':0,'out':2}],decisions=['ok']) for k in 'abc'}
        self.store('roles.json',card)
        for k in 'ac':
            review.record_review(self.folder,card['scenes'][k],'selection')
        draft=dict(clips=[dict(id=k,purpose='story') for k in 'abc'])
        path=self.root/'selection.json'
        freeze(draft,path,dict(frames=120,path=str(self.src),audio_track=0),'channel','',run=self.folder)
        data=read_json(path)
        self.assertEqual(list(active(data)),list('abc'))
        ready=lambda:[k for k in active(data) if selection_status(self.folder,data,k)=='ready']
        self.assertEqual(ready(),['a','c'])
        review.record_review(self.folder,card['scenes']['b'],'selection')
        self.assertEqual(ready(),list('abc'))
        self.assertEqual(read_json(path),data)
        with self.assertRaises(ValueError):
            selection_status(None,data,'a')
        draft_bad=read_json(path)
        draft_bad['clips'][0]['required']=[]
        with self.assertRaises(ValueError):
            selection_status(self.folder,draft_bad,'a')

    def test_revision_and_receipt(self):
        from editorial import receipt, revise
        path=self.folder/'selection.json'
        src=dict(frames=120,path=str(self.src),audio_track=0)
        draft=dict(clips=[dict(id='scene',purpose='setup')])
        freeze(draft,path,src,'channel','')
        data=read_json(path)
        self.assertEqual(data['version'],2)
        self.assertEqual(active(data)['scene'],dict(number=1,id='scene',purpose='setup'))
        revise(path,dict(id='scene',purpose='payoff'),'later action',.5,1.5)
        revised=read_json(path)
        manifest=dict(id='scene',source=src,channel='channel',description_footer='')
        clip=receipt(revised,manifest)['clip']
        self.assertEqual(clip,dict(number=2,id='scene',purpose='payoff'))
        with self.assertRaises(ValueError):
            receipt(revised,dict(manifest,channel='wrong'))
        with self.assertRaises(ValueError):
            active(dict(data,version=1))

    def test_retired_inputs_are_not_accepted(self):
        source=dict(frames=120,path=str(self.src),audio_track=0)
        for i,old in enumerate([{'required':[]},{'required_decisions':[]},{'locked':True}]):
            path=self.folder/f'bad{i}.json'
            with self.subTest(field=old), self.assertRaises(ValueError):
                freeze(dict(clips=[dict(id="scene",purpose="story",**old)]),path,source,'channel','')
            self.assertFalse(path.exists())
