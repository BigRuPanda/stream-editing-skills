from test_agent_context import ContextCase
from stream_core.package import seal
class Delivery(ContextCase):
    def test_selected(self):
        from stream_core.package import bind_acceptance,require_selected
        f=self.root
        movie=f/'rat.mp4'
        movie.write_bytes(b'movie')
        seal(f,'rat',dict(movie=movie))
        with self.assertRaises(ValueError):require_selected(f,'rat')
        bind_acceptance(f,'rat',dict(id='rat',version=5,run_id='current',decision='d'*64),
                        dict(status='ok',approved=['final'],version=5,id='rat',run_id='current',pending=[]))
        self.assertEqual(require_selected(f,'rat')['version'],5)
        with self.assertRaises(ValueError):require_selected(f,'rat',request=6)
        movie.write_bytes(b'changed')
        with self.assertRaises(ValueError):require_selected(f,'rat')

    def test_short_release_does_not_shadow_selection(self):
        import subprocess,sys
        from pathlib import Path
        scripts=Path(__file__).resolve().parents[2]/'stream-shorts-v2/scripts'
        cmd="""from pathlib import Path
from unittest.mock import patch
import editorial
with patch.object(editorial,'active',return_value={'clip':dict(id='clip',number=1,purpose='story')}):
    editorial.release(dict(frames=900),dict(clips=[dict(id='clip',status='skipped',reason='ok',evidence=[1,2])]),Path.cwd())
"""
        r=subprocess.run([sys.executable,'-B','-c',cmd],cwd=scripts,capture_output=True,text=True)
        self.assertEqual(r.returncode,0,r.stderr)

    def test_metadata_cannot_be_rebound(self):
        from stream_core.package import seal,receipt_path,require_selected
        from stream_core.acceptance import freeze_acceptance
        from stream_core.materials import register,select
        from stream_core import read_json,write_json
        f=self.root
        movie=f/'rat.mp4'; movie.write_bytes(b'v1')
        title=f/'title.txt';title.write_bytes(b'old')
        files=dict(movie=movie,title=title)
        seal(f,'rat',files)
        state=dict(id='rat',version=1,run_id='current',status='ok',approved=['final'],pending=[])
        d=freeze_acceptance(self.folder,'rat',state,dict(movie=movie))
        ref=register(self.folder,dict(item='rat',path=movie,kind='package',decision=d,version=1))
        select(self.folder,'rat','release',ref,owner='lead',expected=None)
        from stream_core.package import mark_checking
        mark_checking(f,'rat')
        with self.assertRaises(ValueError):require_selected(f,'rat')
        seal(f,'rat',files)
        self.assertEqual(require_selected(f,'rat')['version'],1)
        title.write_bytes(b'new')
        seal(f,'rat',files)
        with self.assertRaises(ValueError):select(self.folder,'rat','release',ref,owner='lead',expected=ref)
