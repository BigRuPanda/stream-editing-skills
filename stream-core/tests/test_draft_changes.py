from media_fixture import CONFIG, K, MediaFixture
import sys, json
from types import SimpleNamespace
from unittest.mock import patch
from stream_core import read_json,write_json
from stream_core.run import initialize
from stream_core.roles import apply_changes
from stream_core.media_identity import file_identity
from stream_core.review import require_review,record_review
from stream_core.draft_changes import diff
sys.path.insert(0,str(K.parent/'stream-highlights-v2'/'scripts'))
import stream_edit as edit


class Revisions(MediaFixture):
    def test_insert_and_reorder(self):
        old={'run_id':'r','id':'a','edges':['start','A-B','B-C','end']}
        new=dict(old,edges=['start','A-X','X-B','B-C','end'])
        self.assertEqual(diff(old,new),dict(reuse={'0':0,'3':2,'4':3},pending=[1,2],removed=[1]))
        self.assertEqual(diff(old,dict(new,run_id='other'))['pending'],list(range(5)))
        self.assertFalse(diff({},new)['reuse'])
        for change in ['B-D','B-C/new track','B-C/fade','B-C/mute','B-C/speaker']:
            self.assertIn(2,diff(old,dict(old,edges=['start','A-B',change,'end']))['pending'])
        self.assertFalse(diff(old,dict(old,edges=['B-C','B-C']))['reuse'])

    def test_transition_identity(self):
        from stream_core.draft_changes import _edge_keys
        m=dict(source_id='v',fps='60',analysis_source='original',analysis_track=0)
        ep=dict(keep=[dict(kind='talk'),dict(kind='talk')], audio_transitions=[dict(source=3)])
        report=dict(cuts=[[0,2],[3,4]],checks=[{}, {}, {}],transition_result=[dict(source=180,status='applied')])
        def middle():return _edge_keys(m,report,[],[],{},ep,{})[1]
        baseline=middle()
        ep['keep'][0]['kind']='watch'
        self.assertNotEqual(baseline,middle())
        ep['keep'][0]['kind']='talk'
        report['transition_result'][0]['status']='skipped'
        self.assertNotEqual(baseline,middle())

    def test_audit_without_render(self):
        args,tools,scene=setup_review(self)
        with patch.object(edit,'render') as render:
            edit.audit_draft(args,tools)
            render.assert_not_called()
        report=read_json(next((args.run/'review/part/1').rglob('changes.json')))
        self.assertTrue(report['requires_full'])
        with self.assertRaises(ValueError):
            require_review(args.run,'part',[(0,8)],'draft',plan=args.plan)
        with self.assertRaisesRegex(ValueError,'full'):
            record_review(args.run,scene,'draft')


def setup_review(test):
    src=test.media()
    run=test.root/'run'
    m=initialize(run,src,CONFIG,'highlights','edit',0)
    cfg=read_json(CONFIG)
    asr=run/'asr.json'
    events=run/'events.json'
    spans=[{'in':0,'out':8}]
    write_json(asr,dict(source=str(src),audio_track=0,segments=[],ranges=spans,duration=8))
    write_json(events,dict(run_id=m['run_id'],source=str(src),audio_track=0,timeline=[]))
    write_json(run/'speaker-summary.json',dict(run_id=m['run_id'],asr=str(asr),asr_id=file_identity(asr)))
    scene=dict(id="part",version=1,spans=spans,decisions=['reviewed'])
    proposal={k:m[k] for k in ('run_id','source_id','audio_track')}
    apply_changes(run,dict(proposal,base_version=0,scene_ids=[],changes=[],scenes=[scene]),owner="lead")
    plan=run/'plan.json'
    write_json(plan,dict(episodes=[dict(id='part',keep=[dict(spans[0],kind='talk')])]))
    from stream_core import materials
    materials.assign(run,'part','lead','ed',spans=[[0,8]])
    ref=materials.register(run,dict(kind='plan',item='part',path=plan))
    materials.select(run,'part','work',ref,owner='lead',expected=None)
    args=SimpleNamespace(run=run,source=src,plan=plan,episode='part',asr=[asr],events=events,
                         audio_track=0,recheck_device='cpu',folder=test.root/'draft')
    return args,edit.MediaTools(cfg['ffmpeg'],cfg['ffprobe']),scene
