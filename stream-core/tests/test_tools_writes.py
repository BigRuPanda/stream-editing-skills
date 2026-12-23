from test_agent_context import ContextCase, CORE
from stream_core import write_guard, roles, recheck, read_json
from stream_core.media_identity import file_identity
import sys
import subprocess


class Writes(ContextCase):
    def test_two_writers(self):
        src=self.store('input.json',dict(source=str(self.src),audio_track=0,segments=[]))
        self.store('speaker-summary.json',dict(run_id='current',asr=str(src),asr_id=file_identity(src)))
        proposal=dict(self.meta,changes=[],base_version=0,scene_ids=[],scenes=[{'id':'one','spans':[{'in':0,'out':2}]}])
        self.store('request.json',proposal)
        code="""from pathlib import Path
import sys
from stream_core import read_json,roles
r=Path(sys.argv[1])
print('start',flush=True)
print(roles.apply_changes(r,read_json(r/'request.json'),owner='lead')['status'])"""
        with roles.locked(self.folder):
            child=subprocess.Popen([sys.executable,'-B','-c',code,str(self.folder)],cwd=CORE,stdout=subprocess.PIPE,text=True)
            self.assertEqual(child.stdout.readline().strip(),'start')
            card=roles.load_card(self.folder,self.meta)
            card['version']=1
            self.store('roles.json',card)
        out,_=child.communicate(timeout=6)
        self.assertEqual(out.strip(),'conflict')
        self.assertEqual(read_json(self.folder/'roles.json')['version'],1)

    def test_busy_and_superseded(self):
        with roles.locked(self.folder):
            with write_guard.policy(wait=False), self.assertRaises(FileExistsError):
                recheck.begin_review(self.folder,'a')
            self.assertTrue((self.folder/'roles.lock').exists())
        first=recheck.begin_review(self.folder,'a')
        second=recheck.begin_review(self.folder,'a')
        self.assertNotEqual(first,second)
        self.assertEqual(read_json(recheck.current_review(self.folder,'a')),second)
