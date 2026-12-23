from test_agent_context import ContextCase,CORE
from stream_core import roles
from stream_core.media_identity import file_identity
from stream_core.agent_context import extract
import sys,json,subprocess
class Transcript(ContextCase):
    def setUp(self):
        super().setUp()
        def save(name,t):
            return self.store(name,dict(source=str(self.src),audio_track=0,segments=[
                dict(start=t,end=47.8,words=[dict(start=t,end=47.16,text='время',speaker='S1'),
                   dict(start=47.3,end=47.8,text='пришло',speaker='S1')])],ranges=[{'in':42,'out':50}]))
        self.a=save('main.json',47)
        self.b=save('local.json',47.04)
        self.store('speaker-summary.json',dict(run_id='current',asr=str(self.a),asr_id=file_identity(self.a)))
        self.store('agent-inputs.json',dict(run_id='current',paths={'asr':[str(self.a),str(self.b)]}))
        card=roles.load_card(self.folder,self.meta)
        card['defaults']['S1']=[dict(role='streamer',status='confirmed',person_id='StreamerFixture')]
        self.store('roles.json',card)

    def cli(self,*args):
        return subprocess.check_output([sys.executable,'-B',CORE/'analysis.py','context','--run',self.folder,*args],encoding='utf-8')
    def test_primary_only(self):
        rows=extract(self.folder,[(46,49)],['speech','speakers'],{})['speech']
        self.assertEqual([r['text'] for r in rows],['время','пришло'])
        self.assertEqual(rows[0]['status'],'confirmed')
        full=self.cli('--span','46','49','--only','speech','speakers')
        self.assertEqual(json.loads(full)['speech'],rows)
        text=self.cli('--span','46','49')
        self.assertIn('время пришло',text)
        self.assertIn('StreamerFixture',text)
        self.assertLess(len(text),len(full))
        comp=json.loads(self.cli('--span','46','49','--compare-asr',self.b,'--format','json'))['comparison']
        self.assertEqual(len(comp),2)
        self.assertNotEqual(comp[0]['source'],comp[1]['source'])
        self.assertIn('missing',self.cli('--span','41','50'))

    def test_phrases(self):
        from stream_core.context_text import phrase_rows
        row={'in':1,'out':2,'text':'да','speaker_ids':['S1'],'status':'unknown'}
        rows=[row,dict(row,**{'in':2,'out':3}),dict(row,**{'in':3,'out':4,'speaker_ids':['S2']}),
              dict(row,**{'in':4,'out':5,'overlap':True}),dict(row,**{'in':6,'out':7,'missing':True})]
        self.assertEqual([r['text'] for r in phrase_rows(rows)],['да да','да','да','да'])
        self.assertEqual(phrase_rows([]),[])
