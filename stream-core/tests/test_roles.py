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


class RoleFixture(MediaFixture):
    def setUp(self):
        super().setUp()
        from stream_core.run import initialize
        from stream_core import write_json
        from stream_core.media_identity import file_identity
        self.run=self.root/"run"
        self.m=initialize(self.run,self.media(),CONFIG,"shorts","search",0)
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

    def test_parody_and_return(self):
        from stream_core.roles import apply_changes,resolve
        default=dict(self.edit,word_ids=[],speaker='voice',role='streamer')
        overlap=[dict(self.edit,word_ids=['w4'],person_id=name,role='participant') for name in ('a','b')]
        card=apply_changes(self.run,dict(self.base,changes=[default,self.edit,*overlap]),owner=self.owner)
        first,second=resolve(card,'w2')[0],resolve(card,'w3')[0]
        self.assertEqual(first['person_id'],second['person_id'])
        self.assertEqual([first['role'],second['role']],['streamer_character','streamer'])
        self.assertEqual(len(resolve(card,'w4')),2)
        self.assertEqual(resolve(card,'w5')[0]['role'],'streamer')

    def test_shared_scene_conflict(self):
        from stream_core.roles import apply_changes
        scenes=[dict(id=k,spans=[{'in':0,'out':3}]) for k in ('story','game')]
        apply_changes(self.run,dict(self.base,scenes=scenes),owner=self.owner)
        patch=dict(self.base,base_version=1,scene_ids=['story'],changes=[self.edit])
        apply_changes(self.run,patch,owner=self.owner)
        other=dict(patch,changes=[dict(self.edit,role='streamer')])
        conflict=apply_changes(self.run,other,owner=self.owner)
        self.assertEqual(conflict['status'],'conflict')
        self.assertEqual(json.loads((self.run/'roles.json').read_text(encoding="utf-8"))['version'],2)
        decision=dict(other,base_version=2,reason='сверено')
        update=apply_changes(self.run,decision,owner=self.owner)
        self.assertEqual(set(update['affected']),{'story','game'})
        for proposal,actor in [(dict(decision,run_id='foreign'),self.owner),(decision,'editor')]:
            with self.assertRaises(ValueError):
                apply_changes(self.run,proposal,owner=actor)
