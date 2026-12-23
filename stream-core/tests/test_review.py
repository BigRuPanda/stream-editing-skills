import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

K = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(K))
S = K.parent / 'stream-shorts-v2' / 'scripts'
L = K.parent / 'stream-highlights-v2' / 'scripts'
CONFIG = S / 'asr-local.json'
CFG = json.loads(CONFIG.read_text(encoding='utf-8-sig'))


from media_fixture import MediaFixture


class ReviewTests(MediaFixture):
    def setUp(self):
        super().setUp()
        from stream_core.run import initialize
        from stream_core import write_json
        from stream_core.media_identity import file_identity
        self.run=self.root/"run"
        self.m=initialize(self.run,self.media(),CONFIG,"shorts","edit",0)
        self.owner="lead"
        self.base={k:self.m[k] for k in ('run_id','source_id','audio_track')}
        self.base.update(base_version=0,scene_ids=[],changes=[])
        a=self.run/'asr.json'
        data=dict(source=self.m['source'],audio_track=0,segments=[dict(words=[
            dict(start=i,end=i+.8,text="слово",speaker='voice',speaker_overlap=(i==3))
            for i in range(7)])])
        write_json(a,data)
        write_json(self.run/'speaker-summary.json',dict(run_id=self.m['run_id'],asr=str(a),asr_id=file_identity(a)))
        self.edit=dict(role='streamer_character',person_id='lead',word_ids=['w2'],
                       status='confirmed',evidence='повторяет за героем')

    def test_reopen_only_affected(self):
        from stream_core.review import check_review,record_review
        from stream_core.roles import apply_changes
        scenes=[dict(id=k,spans=[{'in':0,'out':3}]) for k in ('story','game')]
        scenes.append(dict(id='other',spans=[{'in':4,'out':6}]))
        apply_changes(self.run, dict(self.base,scenes=scenes),owner=self.owner)
        for s in scenes:
            state=record_review(self.run,dict(s,version=1,decisions=['reviewed']),'selection')
            self.assertEqual(state['status'],'ok')
        apply_changes(self.run,dict(self.base,base_version=1,changes=[self.edit]),owner=self.owner)
        pending={s['id'] for s in scenes if check_review(self.run,s['id'],[(x['in'],x['out']) for x in s['spans']],'selection')['pending']}
        self.assertEqual(pending,{'story','game'})
        self.assertTrue(check_review(self.run,'other',[(4,6.1)],'selection')['pending'])

    def test_no_delegation_or_auto_exemption(self):
        from stream_core.review import policy
        for role in ('player','unknown','participant'):
            rules=policy([dict(role=role,status='confirmed')])
            self.assertEqual(rules['speaker_owner'],'lead')
            self.assertEqual(rules['automatic_exemptions'],[])
            self.assertFalse(rules['credited_clip_request'])
        self.assertFalse(policy([dict(role="streamer",status="proposed")])['credited_clip_request'])

    def test_blind_draft(self):
        from stream_core.review import draft_payload
        first=draft_payload(dict(id='example',version=2,roles=['spoiler']),self.root/'draft.mp4',self.root/'cuts.tsv')
        self.assertEqual(set(first),{'id','version','draft','cuts'})
    def prepare_reviews(self):
        from types import SimpleNamespace
        from stream_core import write_json
        from stream_core.roles import apply_changes
        from stream_core.recheck import review_files, edge_directory
        from stream_core.review import record_review
        self.scene=dict(id='main',version=1,spans=[{'in':0,'out':3}],decisions=['ok'])
        other=dict(self.scene,id='other',spans=[{'in':5,'out':8}])
        apply_changes(self.run, dict(self.base,scenes=[self.scene,other]),owner=self.owner)
        self.args=SimpleNamespace(run=self.run,asr=[self.run/'window.json'],source=self.m['source'],
                                  audio_track=0,events=self.run/'timeline.json',recheck_device='cpu')
        self.inputs=dict(source=self.m['source'],audio_track=0,run_id=self.m['run_id'])
        write_json(self.args.events,dict(self.inputs,timeline=[]))
        write_json(self.args.asr[0],dict(self.inputs,ranges=[{'in':0,'out':8}],segments=[]))
        self.spans=[(0,3)]
        self.path=edge_directory(self.run,'main',self.spans,[])/'cuts-review.json'
        review_files(self.args,[(5,8)],[],'other')
        record_review(self.run,other,'draft')
        self.args.plan=self.run/'plan.json'
        write_json(self.args.plan,dict(id='main',cuts=[dict(self.scene['spans'][0],game=[0,0,500,500])]))
        review_files(self.args,self.spans,[],'main')
        record_review(self.run,self.scene,'draft')

    def test_replaced_edges(self):
        from stream_core import read_json,write_json
        from stream_core.review import check_review,record_review,require_review
        self.prepare_reviews()
        record_review(self.run,dict(self.scene,movie=self.m['source']),'final')
        data=read_json(self.path)
        data['checks'][1].update(status='review',reasons=['incomplete'])
        write_json(self.path,data)
        self.assertEqual(check_review(self.run,'main',self.spans,'draft')['status'],'incomplete')
        with self.assertRaises(ValueError):
            record_review(self.run,dict(self.scene,movie=self.m['source']),'final')
        with self.assertRaises(ValueError):
            require_review(self.run,'main',self.spans,'final')
        self.path.write_text('{',encoding='utf-8')
        self.assertEqual(check_review(self.run,'main',self.spans,'draft')['status'],'incomplete')

    def test_failed_refresh(self):
        from unittest.mock import patch
        from stream_core.recheck import review_files
        from stream_core.review import check_review,record_review
        self.prepare_reviews()
        with patch('stream_core.recheck.review_edges',side_effect=OSError('interrupted')):
            with self.assertRaises(OSError):
                review_files(self.args,self.spans,[],'main',force_cuts=True)
        self.assertEqual(check_review(self.run,'main',self.spans,'draft')['status'],'incomplete')
        self.assertEqual(check_review(self.run,'other',[(5,8)],'draft')['status'],'ok')
        with self.assertRaises(ValueError):
            record_review(self.run,self.scene,'draft')

    def test_current_inputs(self):
        from stream_core import read_json,write_json
        from stream_core.review import check_review
        from stream_core.roles import apply_changes
        self.prepare_reviews()
        for path,updates in [(self.args.asr[0],dict(audio_track=1)),
                             (self.args.asr[0],dict(segments=[dict(words=[dict(start=1,end=2,text='change')])])),
                             (self.args.events,dict(timeline=[dict(start=1,kind='reply')]))]:
            original=read_json(path)
            write_json(path,dict(original,**updates))
            self.assertEqual(check_review(self.run,'main',self.spans,'draft')['status'],'incomplete')
            self.assertEqual(check_review(self.run,'other',[(5,8)],'draft')['status'],
                             'incomplete' if 'audio_track' in updates else 'ok')
            write_json(path,original)
        apply_changes(self.run,dict(self.base,base_version=1,changes=[self.edit]),owner=self.owner)
        self.assertEqual(check_review(self.run,'main',self.spans,'draft')['status'],'incomplete')
        self.assertEqual(check_review(self.run,'other',[(5,8)],'draft')['status'],'ok')

    def test_geometry_only(self):
        from stream_core import read_json,write_json
        from stream_core.review import check_review,record_review
        self.prepare_reviews()
        plan=read_json(self.args.plan)
        plan['cuts'][0]['game'][0]=100
        write_json(self.args.plan,plan)
        state=check_review(self.run,'main',self.spans,'draft')
        self.assertEqual(set(state['pending']),{'visibility','pointers','masks','captions'})
        self.assertEqual(record_review(self.run,self.scene,'draft')['status'],'ok')

    def test_long_censors_are_local_to_retained_audio(self):
        from stream_core import write_json
        from stream_core.recheck import review_files
        from stream_core.review import check_review,record_review
        self.prepare_reviews()
        def word(start,end):
            return dict(id='w',word={'in':start,'out':end})
        main=dict(id='main',keep=self.scene['spans'])
        other=dict(self.scene,id='other',spans=[{'in':5,'out':8}])
        plan=dict(episodes=[main,dict(id='other',keep=other['spans'])],censors=[word(.5,1)])
        write_json(self.args.plan,plan)
        for scene,spans in [(self.scene,self.spans),(other,[(5,8)])]:
            review_files(self.args,spans,[],scene['id'])
            self.assertEqual(record_review(self.run,scene,'draft')['status'],'ok')
        for new in [word(.5,1.5),word(3,5),word(2.99,4)]:
            plan['censors']=[new]
            write_json(self.args.plan,plan)
            self.assertEqual(check_review(self.run,'main',self.spans,'draft')['status'],'incomplete')
            self.assertEqual(check_review(self.run,'other',[(5,8)],'draft')['status'],'ok')
        plan['censors']=[word(.5,1)]
        main['censors']=[word(.6,1)]
        write_json(self.args.plan,plan)
        with self.assertRaisesRegex(ValueError,'Stale'):
            record_review(self.run,self.scene,'draft')

    def test_short_final_rejects_package_after_crop_revision(self):
        from probes import command
        from stream_core import read_json,write_json
        from stream_core.review import record_review
        self.prepare_reviews()
        recipe=dict(id='main',title='Demo',title_variants=['One','Two'],description='Demo',
                    tags=['test'],hashtags=['#one','#two','#three'],
                    cuts=[{'in':0,'out':3,'webcam':None,'game':[0,0,72,72]}])
        write_json(self.args.plan,recipe)
        record_review(self.run,self.scene,'draft')
        out=self.root/'out'
        folder=out/'main/v001'
        selection=self.root/'selection.json'
        draft=self.root/'draft.json'
        write_json(draft,dict(clips=[dict(id='main',purpose='demo')]))
        cli=[sys.executable,'-B',S/'shorts.py']
        command(*cli,'freeze','--source',self.m['source'],'--draft',draft,'--selection',selection,
                '--channel','test_channel','--no-footer')
        # Render the real package. Supply an empty transcript for the silent source.
        command(sys.executable,'-B','-c',"""
import sys
sys.path.insert(0,sys.argv.pop(1))
import shorts
def speech(*args,run=None):
    shorts.write_json(args[-1]/'gigaam.json',dict(segments=[]))
    return [{'in':0,'out':144000,'at':0}],[]
shorts.check_speech=speech
shorts.main()
""",S,'render','--source',self.m['source'],'--plan',self.args.plan,'--selection',selection,
                '--out',out,'--run',self.run)
        final=dict(self.scene,movie=str(folder/'main.mp4'),decisions=['final notes'])
        record_review(self.run,final,'final')
        ready=self.root/'ready.json'
        write_json(ready,dict(clips=[dict(id='main',package=str(folder))]))
        release=[*cli,'release','--selection',selection,'--report',ready,'--out',out]
        command(*release,'--run',self.run)
        timeline=folder/'timeline.json'
        original=timeline.read_bytes()
        write_json(timeline,dict(read_json(timeline),draft_binding='0'*64))
        with self.assertRaisesRegex(RuntimeError,'draft'):
            command(*release,'--run',self.run)
        timeline.write_bytes(original)
        recipe['cuts'][0]['game'][0]=40
        write_json(self.args.plan,recipe)
        self.assertEqual(record_review(self.run,self.scene,'draft')['status'],'ok')
        with self.assertRaisesRegex(ValueError,'draft'):
            record_review(self.run,final,'final')
        command(*release)

    def test_cli_preflight_preserves_valid_inputs(self):
        from probes import command
        from stream_core import write_json
        from stream_core.review import check_review,record_review
        self.prepare_reviews()
        bad=self.run/'bad-asr.json'
        write_json(bad,dict(self.inputs,engine='gigaam',ranges=[{'in':0,'out':1}],segments=[]))
        flags=['--run',self.run,'--events',self.args.events,'--asr',bad]
        with self.assertRaisesRegex(RuntimeError,'gigaam:'):
            command(sys.executable,'-B',S/'shorts.py','audit','--only','cuts','--source',self.m['source'],
                    '--plan',self.args.plan,*flags)
        self.assertEqual(check_review(self.run,'main',self.spans,'draft')['status'],'ok')
        self.assertEqual(check_review(self.run,'other',[(5,8)],'draft')['status'],'ok')
        write_json(self.args.plan,dict(episodes=[]))
        with self.assertRaisesRegex(RuntimeError,'Expected one episode'):
            command(sys.executable,'-B',L/'stream_edit.py','--ffmpeg',CFG['ffmpeg'],'--ffprobe',CFG['ffprobe'],
                    'review-draft',self.m['source'],self.args.plan,self.root/'draft','--episode','other',*flags)
        self.assertEqual(check_review(self.run,'other',[(5,8)],'draft')['status'],'ok')
        self.assertEqual(check_review(self.run,'main',self.spans,'draft')['status'],'incomplete')

    def test_preflight_cannot_publish_after_newer_failure(self):
        from stream_core.recheck import begin_review,review_files
        from stream_core.review import check_review
        self.prepare_reviews()
        pending=begin_review(self.run,'main')
        begin_review(self.run,'main')
        with self.assertRaisesRegex(ValueError,'Superseded'):
            review_files(self.args,self.spans,[],'main',pending=pending)
        self.assertEqual(check_review(self.run,'main',self.spans,'draft')['status'],'incomplete')

    def test_no_editorial_details_on_decision(self):
        from stream_core.review import record_review
        self.prepare_reviews()
        with self.assertRaisesRegex(ValueError, "Unsupported"):
            record_review(self.run, dict(self.scene,required=[]), 'draft')

    def test_interrupted_publish(self):
        from unittest.mock import patch
        from stream_core import write_json
        from stream_core.recheck import review_files
        from stream_core.review import check_review,record_review
        self.prepare_reviews()
        def fail_report(path,data):
            if path==self.path:
                raise OSError('disk full')
            write_json(path,data)
        with patch('stream_core.recheck.write_json',side_effect=fail_report):
            with self.assertRaises(OSError):
                review_files(self.args,self.spans,[],'main')
        self.assertEqual(check_review(self.run,'main',self.spans,'draft')['status'],'incomplete')
        self.assertEqual(check_review(self.run,'other',[(5,8)],'draft')['status'],'ok')
        review_files(self.args,self.spans,[],'main')
        self.assertEqual(check_review(self.run,'main',self.spans,'draft')['status'],'incomplete')
        self.assertEqual(record_review(self.run,self.scene,'draft')['status'],'ok')

    def test_alternate_plan(self):
        from stream_core import read_json,write_json
        from stream_core.review import require_review,evidence_digest
        self.prepare_reviews()
        self.assertEqual(evidence_digest(dict(cuts=[(0,3.0000001)])),evidence_digest(dict(cuts=[[0.,3]])))
        other=self.run/'alternate.json'
        data=read_json(self.args.plan)
        write_json(other,dict(data,audio_transitions=[dict(type='J')]))
        with self.assertRaises(ValueError):
            require_review(self.run,'main',self.spans,'draft',plan=other)
        write_json(other,dict(data,masks=[dict(start=0)]))
        with self.assertRaisesRegex(ValueError,'visibility'):
            require_review(self.run,'main',self.spans,'draft',plan=other)

    def test_disputed_edge_on_final_and_read(self):
        from stream_core import read_json,write_json
        from stream_core.recheck import review_files
        from stream_core.review import check_review,record_review,require_review
        self.prepare_reviews()
        word=dict(start=2.7,end=2.98,text='да')
        write_json(self.args.asr[0],dict(self.inputs,ranges=[{'in':0,'out':8}],segments=[dict(words=[word])]))
        report=review_files(self.args,self.spans,[],'main')
        self.assertEqual(report['checks'][1]['status'],'review')
        self.assertNotIn('incomplete',report['checks'][1]['reasons'])
        scene=dict(self.scene,decisions=[dict(edge=1,decision='keep',evidence='word ends at 2.98')])
        self.assertEqual(record_review(self.run,scene,'draft')['status'],'ok')
        with self.assertRaisesRegex(ValueError,'edge 1'):
            record_review(self.run,dict(scene,movie=self.m['source'],decisions=['ok']),'final')
        self.assertEqual(record_review(self.run,dict(scene,movie=self.m['source']),'final')['status'],'ok')
        receipt=self.run/'review/main.json'
        data=read_json(receipt)
        for decisions in (['ok'],[dict(scene['decisions'][0],evidence='changed')]):
            write_json(receipt,dict(data,decisions=decisions))
            for stage in ('draft','final'):
                self.assertEqual(check_review(self.run,'main',self.spans,stage)['status'],'incomplete')
                with self.assertRaises(ValueError):
                    require_review(self.run,'main',self.spans,stage)
