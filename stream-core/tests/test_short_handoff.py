from test_agent_context import ContextCase, CORE
from stream_core import read_json
from stream_core.media_identity import file_identity
from stream_core.roles import load_card
from types import SimpleNamespace
from unittest.mock import patch, Mock
import sys
sys.path.insert(0,str(CORE.parent/'stream-shorts-v2'/'scripts'))
import review_context as rc


class ShortHandoff(ContextCase):
    def setUp(self):
        super().setUp()
        self.base=dict(source=str(self.src),audio_track=0,engine='gigaam',run_id='current')
        self.rows=[
            dict(start=10,end=11,text='Вопрос',speaker='A'),
            dict(start=11,end=12,text='Перебивка',speaker=None,speaker_overlap=True),
            dict(start=12,end=13,text='Ответ',speaker='B'),
            dict(start=13,end=14,text='Конец',speaker=None)]
        self.parts=[self.store(f'p{i}.json',dict(self.base,ranges=[{'in':10+i,'out':11+i}],
                    segments=[dict(row,words=[row])])) for i,row in enumerate(self.rows)]

    def test_overlap_and_unknown(self):
        full=self.store('all.json',dict(self.base,ranges=[{'in':10,'out':14}],
            speaker_turns=[dict(start=10,end=12,speaker='A'),dict(start=11.2,end=13,speaker='B')],
            segments=[dict(start=10,end=14,words=self.rows)]))
        self.store('speaker-summary.json',dict(run_id='current',asr=str(full),asr_id=file_identity(full)))
        card=load_card(self.folder,self.meta)
        card['defaults']={'A':[dict(role='streamer',person_id='main',status='confirmed')],
                          'B':[dict(role='participant',person_id='other',status='confirmed')]}
        self.store('roles.json',card)
        args=SimpleNamespace(run=self.folder,start=10,end=14,source=self.src,audio_track=0,
            asr=self.parts,cut=[(10,11),(12,14)],out=self.root/'context',trial=True)
        with patch.object(rc,'source_details',return_value={'frames':3600,'video_index':1,'audio_track':0}), \
             patch.object(rc,'contact_sheet',return_value=[]),patch.object(rc,'trial_preview',return_value={'cuts':[1]}):
            rc.collect(args,Mock())
        context=read_json(args.out/'context.json')
        self.assertEqual(context['trial']['cuts'],[1])
        rows=read_json(args.out/context['speakers_file'])['speakers']
        self.assertEqual([x['in'] for x in rows],[10,11,12,13])
        self.assertTrue(rows[1]['overlap'])
        self.assertEqual(rows[1]['speaker_ids'],['A','B'])
        self.assertEqual(rows[0]['roles'][0]['role'],'streamer')
        self.assertEqual(rows[2]['roles'][0]['role'],'participant')
        self.assertEqual(rows[3]['status'],'unknown')

    def test_without_roles(self):
        for run in (self.folder,None):
            result=rc.speaker_excerpt(run,10,14,self.parts)
            self.assertEqual([r['status'] for r in result['speakers']],['unknown']*4)
            self.assertEqual(result['speakers'][2]['speaker_ids'],['B'])

    def test_local_turns(self):
        self.store('p1.json',dict(read_json(self.parts[1]),speaker_turns=[
            dict(start=11,end=12,speaker=key) for key in ('A','B')]))
        row=rc.speaker_excerpt(self.folder,11,12,self.parts)['speakers'][0]
        self.assertEqual(row['speaker_ids'],['A','B'])
        self.assertEqual(row['status'],'unknown')
