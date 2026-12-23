from types import SimpleNamespace
from unittest.mock import patch
from test_agent_context import ContextCase
from stream_core import recheck, review, read_json
from stream_core.media_identity import file_identity
from stream_core.roles import load_card


class EvidenceFixture(ContextCase):
    def setUp(self):
        super().setUp()
        from test_local_audio import muted
        audio=patch('stream_core.measure.run_tool',side_effect=muted)
        audio.start()
        self.addCleanup(audio.stop)
        self.spans=[(1,3)]
        self.plan=self.store('plan.json',{'id':'one','cuts':[{'in':1,'out':3}],'captions':[[1,2,'a']]})
        base=dict(run_id='current',source=str(self.src),audio_track=0)
        a=self.store('a.json',dict(base,engine='gigaam',ranges=[{'in':0,'out':10}],segments=[]))
        e=self.store('events.json',dict(base,timeline=[]))
        self.args=SimpleNamespace(run=self.folder,plan=self.plan,source=self.src,audio_track=0,
                                  events=e,asr=[a],recheck_device='cpu')
        self.store('speaker-summary.json',dict(run_id='current',asr=str(a),asr_id=file_identity(a)))
        self.scene=dict(id='one',version=1,spans=[{'in':1,'out':3}],decisions=['ok'])
        card=load_card(self.folder,self.meta)
        card['scenes']['one']=self.scene
        self.store('roles.json',card)

    def register_work(self):
        from stream_core import materials as m
        m.assign(self.folder, 'one', 'lead', 'ed', spans=[[1,3]])
        old = m.inputs(self.folder)['materials']['selected'].get('one',{}).get('work')
        ref = m.register(self.folder,dict(kind='plan',item='one',path=self.args.plan,parent_ref=old))
        m.select(self.folder,'one','work',ref,owner='lead',expected=old)

    def use_shorts(self):
        self.meta['format']='shorts'
        self.store('run.json',self.meta)
        self.store('timebase.json',dict(read_json(self.folder/'timebase.json'),format='shorts'))

    def check(self,**kw):
        return recheck.review_files(self.args,self.spans,[],'one',**kw)

class Evidence(EvidenceFixture):
    def test_bad_input_vs_started_failure(self):
        self.check()
        marker=recheck.current_review(self.folder,'one')
        old=read_json(marker)
        with patch.object(self.args,'events',self.folder/'missing'):
            with self.assertRaises(OSError):
                self.check()
        self.assertEqual(read_json(marker),old)
        with patch.object(recheck,'review_edges',side_effect=RuntimeError('failed')):
            with self.assertRaises(RuntimeError):
                self.check(force_cuts=True)
        self.assertEqual(read_json(marker)['status'],'incomplete')

    def test_reuse_and_force(self):
        with patch.object(recheck,'review_edges',wraps=recheck.review_edges) as work:
            for should_force,expected in [(False,1),(False,1),(True,2)]:
                self.check(force_cuts=should_force)
                self.assertEqual(work.call_count,expected)
            self.store('events.json',dict(read_json(self.args.events),timeline=[dict(start=2,end=2,kind='reply')]))
            self.check()
            self.assertEqual(work.call_count,3)

    def test_caption_only(self):
        self.use_shorts()
        self.check()
        review.record_review(self.folder,self.scene,'draft')
        self.store('plan.json',dict(read_json(self.plan),captions=[[1,2,'b']]))
        state=review.check_review(self.folder,'one',self.spans,'draft')
        self.assertEqual(state['pending'],['captions'])
        with self.assertRaises(ValueError):
            review.require_review(self.folder,'one',[(1,4)],'draft')

    def test_mask_and_caption_clocks(self):
        for cuts in [[{'in':100,'out':110}], [{'in':20,'out':21},{'in':101,'out':110}]]:
            def parts(text, start):
                return review.check_parts(dict(id='one',cuts=cuts,privacy=[{'in':start,'out':start+1}],
                    markers=[{'in':101,'out':102}],captions=[[101,102,text]]),'one')
            self.assertEqual(review.changed_checks(parts('a',1),parts('b',1)),{'captions','masks','pointers'})
            self.assertEqual(review.changed_checks(parts('a',5),parts('b',5)),{'captions','pointers'})
            self.assertIn('captions',review.changed_checks(parts('a',5),parts('a',1)))

    def test_long_audit_does_not_reopen_identical_attempt(self):
        plan={'episodes':[{'id':'one','keep':[{'in':1,'out':3,'kind':'talk'}]}]}
        self.store('plan.json',plan)
        one=self.check(draft_mode='audit')
        two=self.check(draft_mode='audit')
        self.assertEqual(one['attempt'],two['attempt'])

    def test_input_changes_during_preparation(self):
        ready=recheck.preflight(self.args,self.spans,[],'one')
        self.store('plan.json',dict(id='one',cuts=[{'in':1,'out':4}]))
        with self.assertRaises(ValueError):
            self.check(prepared=ready)
        self.assertFalse(recheck.current_review(self.folder,'one').exists())
