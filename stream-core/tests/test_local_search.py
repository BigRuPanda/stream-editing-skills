from test_agent_context import ContextCase,CORE
from stream_core import context_text as ct,review
import json,sys,subprocess

class Search(ContextCase):
    def test_queries(self):
        rows=[{'in':1,'out':2,'speaker_ids':['S1'],'text':'Где'},
              {'in':2,'out':3,'speaker_ids':['S1'],'text':'ведро?'},
              {'in':4,'out':5,'speaker_ids':['S2'],'text':'Ведро?'},
              {'in':6,'out':7,'speaker_ids':['S1'],'text':'Робот'}]
        results=ct.search_rows(rows,texts=['где ведро?','не было'],patterns=['Роб.т'],speakers=['S1'],before=.5,after=.5)
        self.assertEqual([(h['in'],h['out']) for h in results],[(.5,3.5),(5.5,7.5)])
        self.assertEqual([h['matches'][0]['text'] for h in results],['Где ведро?','Робот'])
        with self.assertRaises(ValueError):
            ct.search_rows(rows,texts=[],patterns=['['],speakers=[],before=0,after=0)
        self.store('asr.json',dict(run_id='current',source=str(self.src),audio_track=0,segments=[],ranges=[{'in':0,'out':4}]))
        def lookup(*args):
            return json.loads(subprocess.check_output([sys.executable,'-B',CORE/'analysis.py','context','--run',self.folder,
                '--asr','asr.json','--find','нет','--format','json',*args]))
        self.assertEqual(lookup()['matches'],[])
        self.assertFalse(lookup()['complete'])
        self.assertTrue(lookup('--span','1','3')['complete'])

    def test_two_maps(self):
        cuts=[{'in':1,'out':8},{'in':40,'out':47}]
        scene=dict(id='item',version=2,spans=cuts)
        for plan in [dict(episodes=[dict(id='item',keep=cuts)]),dict(id='item',cuts=cuts)]:
            spans=ct.edge_spans(plan,scene,[1],1,2,self.meta)
            self.assertEqual([(s['in'],s['out']) for s in spans],[(7,10),(39,42)])
            self.assertEqual([(s['edge'],s['side']) for s in spans],[(1,'out'),(1,'in')])
            self.assertEqual(len(ct.edge_spans(plan,scene,None,1,2,self.meta)),4)
            self.assertEqual(len(ct.edge_spans(plan,scene,[0,2],1,2,self.meta)),2)
            with self.assertRaises(ValueError):ct.edge_spans(plan,scene,[3],1,2,self.meta)
        with self.assertRaises(ValueError):ct.edge_spans(dict(plan,version=1),scene,[1],1,2,self.meta)
    def test_blind(self):
        payload=review.draft_payload(dict(id='scene',version=1,plan='secret',decisions=['hidden']),'draft','cuts')
        self.assertEqual(set(payload),{'id','version','draft','cuts'})
