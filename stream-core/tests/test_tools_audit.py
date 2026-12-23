import json, sys, subprocess
from test_agent_context import ContextCase, CORE
from stream_core import read_json

CLI=CORE.parent/'stream-shorts-v2/scripts/shorts.py'


class Audit(ContextCase):
    def setUp(self):
        super().setUp()
        self.a=self.store('a.json',dict(run_id='current',source=str(self.src),engine='gigaam',audio_track=0,
            ranges=[{'in':0,'out':10}],segments=[dict(start=1,end=2,words=[dict(start=1,end=2,text='hi')])]))
        self.card=dict(id='a',cuts=[{'in':0,'out':3}])

    def invoke(self,*args):
        return json.loads(subprocess.check_output([sys.executable,'-B',CLI,'audit','--source',self.src,
            '--asr',self.a,*args],encoding='utf-8'))

    def test_audit_subsets(self):
        p=self.store('plan.json',dict(self.card,captions=[]))
        result=self.invoke('--plan',p,'--only','captions','--run',self.folder,'--verbose')
        self.assertEqual(list(result['a']),['captions'])
        self.assertFalse((self.folder/'edges').exists())

    def test_absent_vs_empty(self):
        p=self.store('plan.json',self.card)
        b=self.store('plan2.json',dict(self.card,id='b',captions=[]))
        result=self.invoke('--plan',p,'--plan',b,'--only','captions')
        self.assertEqual(result['a']['captions']['status'],'missing')
        self.assertEqual(result['b']['captions']['count'],1)

    def test_cli_migration(self):
        help_text=subprocess.check_output([sys.executable,'-B',CLI,'--help'],encoding='utf-8')
        for old in ('cuts','pauses','captions'):
            self.assertNotIn('audit-'+old,help_text)
        self.assertIn('audit',help_text)
