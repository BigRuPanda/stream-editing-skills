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
from unittest.mock import patch
from types import SimpleNamespace
from stream_core import write_json,read_json
from stream_core.run import initialize
from stream_core.roles import apply_changes
from stream_core.review import record_review
from stream_core.recheck import review_files


class ReviewRegressions(MediaFixture):
    def setUp(self):
        super().setUp()
        self.source=self.media()
        self.run=self.root/"run"
        self.m=initialize(self.run,self.source,CONFIG,"shorts","search",0)
        self.asr=self.run/'asr.json'
        self.events=self.run/'events.json'
        self.doc=dict(source=str(self.source),audio_track=0,segments=[
            dict(start=1,end=2,text='test',words=[dict(start=1,end=2,text='test',speaker='v')])],
            ranges=[{'in':0,'out':8}],duration=8)
        write_json(self.asr,self.doc)
        write_json(self.events,dict(run_id=self.m['run_id'],source=str(self.source),audio_track=0,timeline=[]))
        from stream_core.media_identity import file_identity
        write_json(self.run/'speaker-summary.json',dict(run_id=self.m['run_id'],asr=str(self.asr),asr_id=file_identity(self.asr)))
        self.scene=dict(id="id",spans=[{'in':0,'out':8}],version=1,decisions=['reviewed'])
        self.base={k:self.m[k] for k in ('run_id','source_id','audio_track')}
        self.base.update(base_version=0,scene_ids=[],changes=[],scenes=[self.scene])
        apply_changes(self.run,self.base,owner="lead")
        self.args=SimpleNamespace(run=self.run,asr=[self.asr],source=self.source,events=self.events,
                                  audio_track=0,recheck_device="cpu")

    def test_integer_handle_key(self):
        from stream_core.recheck import edge_directory
        left=edge_directory(self.run,'id',[(0,1.12345671)],[(84.7,85)])
        right=edge_directory(self.run,'id',[(0.,1.12345670)],[(84.7,85.)])
        self.assertEqual(left,right)

    def test_window_words_are_not_global_ordinals(self):
        from stream_core.pauses import assess
        change=dict(role="participant",person_id="friend",word_ids=["w1"],evidence="ambiguous",status="proposed")
        card=apply_changes(self.run,dict(self.base,base_version=1,changes=[change]),owner='lead')
        late=dict(segments=[dict(words=[dict(start=5,end=6,text='later')])])
        [row]=assess(late,[(6,7)],[],card)
        self.assertNotIn("uncertain_voice",row['reasons'])
        [row]=assess(self.doc,[(2,3)],[],card)
        self.assertIn("uncertain_voice",row['reasons'])

    def test_role_change_requires_new_edge_review(self):
        review_files(self.args,[(0.,8.)],[],'id')
        record_review(self.run,self.scene,'draft')
        change=dict(role='participant',person_id='person',word_ids=['w1'],evidence='test',status='confirmed')
        apply_changes(self.run,dict(self.base,base_version=1,changes=[change]),owner='lead')
        scene=dict(self.scene,version=2)
        with self.assertRaisesRegex(ValueError,'[Ss]tale'):
            record_review(self.run,scene,'draft')
        review_files(self.args,[(0.,8.)],[],'id')
        self.assertEqual(record_review(self.run,scene,'draft')['status'],'ok')

    def test_transcript_from_other_track(self):
        from stream_core.run import check_input,open_run
        with self.assertRaisesRegex(ValueError,"track"):
            check_input(open_run(self.run),self.doc['source'],1)

    def test_desktop_switch(self):
        layout=self.root/'layout.json'
        window=dict(screen='game',confirmed=True,mode='none')
        write_json(layout,[dict(window,**{'in':0,'out':2}),dict(window,**{'in':2,'out':8,'screen':'desktop'})])
        from stream_core.layout import regions
        rows=json.loads(layout.read_text(encoding='utf-8'))
        self.assertEqual(regions(rows,4)['screen'],'desktop')
        self.assertEqual(regions(rows,1)['screen'],'game')

    def test_portable_copy_matches_by_content_only(self):
        from stream_core.review import require_review
        record_review(self.run,self.scene,'selection')
        copy=self.root/'portable.mp4'
        copy.write_bytes(self.source.read_bytes())
        state=require_review(self.run,"id",[(0,8)],'selection',source=copy,track=0,portable=True)
        self.assertEqual(state["version"],1)
        copy.write_bytes(copy.read_bytes()[:-1]+bytes([copy.read_bytes()[-1]^1]))
        with self.assertRaises(ValueError):
            require_review(self.run,"id",[(0,8)],'selection',source=copy,track=0,portable=True)
