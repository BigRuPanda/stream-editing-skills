import json
import subprocess
import sys
from test_agent_context import ContextCase, CORE
from stream_core.agent_context import extract


class Window(ContextCase):
    def setUp(self):
        super().setUp()
        self.source = dict(source=str(self.src), audio_track=0, run_id='current')
        self.asr = self.store('a.json', dict(self.source, ranges=[{'in':9,'out':14}], segments=[
            dict(start=9, end=13, text='do not expose', words=[
                dict(start=9.8,end=10.4,text='Hello'),dict(start=12,end=12.4,text='hidden')])]))
        row=dict(id='same',start=10,end=10,kind='reply')
        self.events=self.store('events.json',dict(self.source,timeline=[
            row,row,dict(row,id='another'),dict(row,id='end',start=12,end=12)]))
        self.refs = dict(asr=[self.asr],events=self.events)

    def test_half_open_and_isolated(self):
        a = extract(self.folder,[(10,12)],['speech'],self.refs)
        self.assertNotIn('events',a)
        self.assertTrue(a['complete'])
        self.assertEqual(a['speech'],[{'in':10,'out':10.4,'text':'Hello'}])
        b = extract(self.folder,[(10,12),(20,22)],['speech','events'],self.refs)
        self.assertFalse(b['complete'])
        self.assertEqual([x['id'] for x in b['events']],['same','another'])
        self.assertNotIn('hidden',json.dumps(b))

    def test_foreign_or_unregistered(self):
        for attr,value in [('run_id','other'),('audio_track',1)]:
            p=self.store('b.json',dict(self.source,segments=[],**{attr:value}))
            with self.assertRaises(ValueError):
                extract(self.folder,[(10,12)],['speech'],dict(asr=[p]))
        from stream_core import write_json
        p=self.root/'outside.json'
        write_json(p,{'source':str(self.src),'candidates':[{'in':11,'out':12,'word':'ABC','context':'hidden'}]})
        with self.assertRaises(ValueError):
            extract(self.folder,[(10,12)],['candidates'],dict(candidates=[p]))
        self.store('agent-inputs.json',dict(run_id='current',paths={'candidates':[str(p)]}))
        data=extract(self.folder,[(10,12)],['candidates'],dict(candidates=[p]))
        self.assertEqual(data['candidates'],[{'in':11,'out':12,'word':'ABC'}])

    def _review(self,stage):
        from stream_core import review, recheck, roles
        from stream_core.media_identity import file_identity
        from types import SimpleNamespace
        from unittest.mock import patch
        self.store('speaker-summary.json',dict(run_id='current',asr=str(self.asr),asr_id=file_identity(self.asr)))
        card=roles.load_card(self.folder,self.meta)
        scene=dict(id='a',version=3,spans=[{'in':10,'out':12}],
            decisions=[dict(edge=0,decision='use',evidence='visible'),dict(edge=1,decision='hidden')])
        card['scenes']['a']=scene
        self.store('roles.json',card)
        plan=self.store('plan.json',dict(run_id='current',episodes=[dict(id='a',keep=[{'in':10,'out':12,'kind':'talk'}]),
            dict(id='b',title='hidden')]))
        if stage=='draft':
            from stream_core import materials as m
            m.assign(self.folder,'a','lead','ed',spans=[[10,12]])
            ref=m.register(self.folder,dict(item='a',path=plan,kind='plan',version=3))
            m.select(self.folder,'a','work',ref,owner='lead',expected=None)
            args=SimpleNamespace(run=self.folder,source=self.src,audio_track=0,asr=[self.asr],
                events=self.events,plan=plan,recheck_device='mock')
            fake=dict(run_id='current',cuts=[(10,12)],handles=[],shifted=[],incomplete_handles=[],
                      checks=[dict(status='clear',reasons=[]) for _ in range(2)])
            from test_local_audio import muted
            with patch.object(recheck,'review_edges',return_value=fake),patch('stream_core.measure.run_tool',side_effect=muted):
                recheck.review_files(args,[(10,12)],[],'a')
        self.assertEqual(review.record_review(self.folder,scene,stage)['status'],'ok')
        return plan

    def test_decisions_scope(self):
        plan=self._review('selection')
        refs=dict(scene='a',version=2,plan=plan)
        with self.assertRaises(ValueError):
            extract(self.folder,[(10,11)],['decisions'],refs)
        refs['version']=3
        data=extract(self.folder,[(10,11)],['decisions'],refs)
        self.assertIn('use',json.dumps(data))
        self.assertNotIn('hidden',json.dumps(data))

    def test_cli_no_bulk_output(self):
        result=subprocess.check_output([sys.executable,'-B', CORE/'analysis.py','context','--run',self.folder,
            '--only','inputs','--fields','analysis_track','fps'])
        self.assertEqual(json.loads(result)['inputs'],dict(analysis_track=0,fps='60'))
        self.assertNotIn(b'large-private-table',result)

    def test_review_replaced_or_reopened(self):
        from stream_core.recheck import begin_review
        from stream_core import read_json
        plan=self._review('draft')
        refs=dict(scene='a',version=3,plan=plan)
        def decisions():
            return extract(self.folder,[(10,12)],['decisions'],refs)
        self.assertTrue(decisions()['complete'])
        original=read_json(plan)
        with self.subTest('changed keep'):
            self.store('plan.json',dict(run_id='current',episodes=[dict(id='a',keep=[{'in':11,'out':12}])]))
            data=decisions()
            self.assertFalse(data['complete'])
            self.assertEqual(data['decisions'],[])
        self.store('plan.json',original)
        from stream_core.materials import lookup
        begin_review(self.folder,'a',plan=plan,expected=lookup(self.folder,'a','work')['ref'])
        data=decisions()
        self.assertFalse(data['complete'])
        self.assertEqual(data['decisions'],[])

    def test_independent_signal_coverage(self):
        path=self.store('local.json',dict(self.source,ranges=[{'in':9,'out':11}],timeline=[]))
        self.assertTrue(extract(self.folder,[(10,11)],['events'],{'events':path})['complete'])
        self.assertFalse(extract(self.folder,[(10,12)],['events'],{'events':path})['complete'])

    def test_untagged_inside_run(self):
        path=self.store('unbound.json',dict(source=str(self.src),audio_track=0,segments=[]))
        with self.assertRaises(ValueError):
            extract(self.folder,[(10,12)],['speech'],dict(asr=[path]))
