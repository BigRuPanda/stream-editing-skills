from test_agent_context import ContextCase,CORE
from stream_core import materials as m
from stream_core.package import seal,bind_acceptance,require_selected
import sys
class Retention(ContextCase):
    def test_shared_lifetime(self):
        from stream_core.draft_changes import retained_paths
        sys.path.insert(0,str(CORE.parent/'stream-highlights-v2/scripts'))
        from finish_run import removable_files
        from shutil import rmtree
        root=self.folder/'scratch';root.mkdir()
        a=root/'draft.mp4';a.write_bytes(b'one')
        b=root/'mirror'/'draft.mp4';b.parent.mkdir()
        try:
            b.hardlink_to(a)
        except PermissionError:
            # The sandbox denies NTFS hard links. Emulate the directory entries.
            from unittest.mock import patch
            from types import SimpleNamespace
            import finish_run
            info=a.stat()
            props={k:getattr(info,k) for k in ('st_dev','st_ino','st_size','st_mtime_ns','st_ctime_ns')}
            entry=SimpleNamespace(st_nlink=2,**props)
            with patch.object(finish_run,'regular_files',return_value=[(a,entry),(b,entry)]):
                self.assertEqual(sum(f['size'] for f in removable_files(root,set(),True).values()),3)
        ref=m.register(self.folder,dict(item='a',kind='neutral',path=a))
        table=root/'cuts.tsv';table.write_text('review')
        draft=m.register(self.folder,dict(item='a',kind='draft',path=a,media_ref=ref,tables={'cuts.tsv':str(table)}))
        keep=retained_paths(self.folder,{draft})
        self.assertIn(a,keep)
        self.assertIn(table,keep)
        self.assertNotIn(str(a),removable_files(root,keep,True))
        self.assertEqual(sum(f['size'] for f in removable_files(root,set(),True).values()),9)
        movie=self.root/'rat.mp4';movie.write_bytes(b'ok')
        seal(self.root,'rat',dict(movie=movie))
        proof=dict(id='rat',version=1,run_id='current',decision='e'*64)
        from stream_core.package import package_stamp,receipt_path
        from stream_core import read_json
        bind_acceptance(self.root,'rat',proof,dict(proof,status='ok',approved=['final'],pending=[],
             package_stamp=package_stamp(read_json(receipt_path(self.root,'rat')))))
        before=m.file_hash(self.src)
        rmtree(root)
        self.assertEqual(require_selected(self.root,'rat')['version'],1)
        self.assertEqual(before,m.file_hash(self.src))
