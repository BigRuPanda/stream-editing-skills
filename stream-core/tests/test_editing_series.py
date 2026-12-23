from test_agent_context import ContextCase
from stream_core import materials as m
from stream_core.package import seal,require_selected
from stream_core.acceptance import freeze_acceptance
from unittest.mock import patch
class Series(ContextCase):
    def test_selected_only(self):
        from stream_core.workflow import release_rows
        for key in ('a','b','c'):
            movie=self.root/key/f'{key}.mp4'
            movie.parent.mkdir()
            movie.write_bytes(b'v5')
            project=movie.with_suffix('.prproj');project.write_bytes(b'v5')
            seal(movie.parent,key,dict(movie=movie,project=project))
            state=dict(id=key,version=5,run_id='current',status='ok',approved=['final'],pending=[])
            d=freeze_acceptance(self.folder,key,state,dict(movie=movie))
            ref=m.register(self.folder,dict(item=key,path=movie,kind='package',decision=d,version=5))
            m.select(self.folder,key,'release',ref,owner='lead',expected=None)
        a=self.store('draft.json',dict(episodes=[dict(id='a')]))
        ref=m.register(self.folder,dict(item='a',path=a,kind='plan',version=6))
        m.select(self.folder,'a','work',ref,owner='lead',expected=None)
        def cover(run,item):
            if item=='b':raise ValueError('lost scene')
            return {'path':'proof.json'}
        with patch('stream_core.cover_checks.selected_cover',cover):
            result=release_rows(self.folder,['a','b','c'],require_cover=True)
        self.assertEqual(list(result['items']),['a','b','c'])
        self.assertEqual(result['ready'],['a','c'])
        self.assertEqual(result['items']['a']['version'],5)
        (self.root/'a/a.prproj').write_bytes(b'v6')
        self.assertEqual(release_rows(self.folder,['a','c'],require_cover=False)['ready'],['c'])
        self.assertEqual(require_selected(self.root/'c','c')['version'],5)
