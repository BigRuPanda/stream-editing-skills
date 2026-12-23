from test_agent_context import ContextCase,write_json
from stream_core import materials
from stream_core.acceptance import freeze_acceptance
from stream_core.build_steps import build_one
from stream_core.package import seal,require_selected
from stream_core.material_select import resolve
from pathlib import Path

class Handoff(ContextCase):
    def test_from_map_to_release(self):
        plan=self.store('draft.json',dict(episodes=[dict(id='rat',title='Крыса')]))
        state=dict(id='rat',run_id='current',version=5,approved=['draft'],status='ok',pending=[])
        def choose(stage,kind,file,role):
            d=freeze_acceptance(self.folder,'rat',state,{role:file})
            ref=materials.register(self.folder,dict(path=file,kind=kind,decision=d,item='rat',version=5))
            materials.select(self.folder,'rat',stage,ref,owner='lead',expected=None)
        choose('build','plan',plan,'plan')
        from stream_core import remarks
        folder=self.root/'output'
        def create(plan,previous,force):
            folder.mkdir()
            movie=folder/'rat.mp4'
            movie.write_bytes(b'movie')
            seal(folder,'rat',dict(movie=movie))
            return folder
        with self.assertRaisesRegex(ValueError,'remarks'):
            build_one(self.folder,'rat',create)
        self.assertFalse(folder.exists())
        remarks.finish(self.folder,'rat','reviewer',0,work_ref=materials.lookup(self.folder,'rat','build')['ref'])
        self.assertEqual(build_one(self.folder,'rat',create)['action'],'built')
        self.assertEqual(build_one(self.folder,'rat',create)['action'],'reused')
        with self.assertRaises(ValueError):require_selected(folder,'rat')
        state['approved'].append('final')
        choose('release','package',folder/'rat.mp4','movie')
        remarks.update(self.folder,'rat','reviewer',[dict(remark='Next edit')])
        self.assertEqual(resolve(self.folder,'rat','release','package')['version'],5)
        self.assertEqual(require_selected(folder,'rat')['version'],5)
        from stream_core.acceptance import revoke
        choice=materials.lookup(self.folder,'rat','release')
        from stream_core.acceptance import record_check
        from stream_core.build_steps import technical
        ref=technical(self.folder,'rat')['ref']
        record_check(self.folder,'rat',ref,owner='editor',method='listen',scope='all',result='failed',
                     evidence='wrong level',required=True)
        with self.assertRaises(ValueError):require_selected(folder,'rat')
        with self.assertRaises(ValueError):resolve(self.folder,'rat','release','package')
        revoke(self.folder,'rat',choice['decision'],reason='privacy')
        with self.assertRaises(ValueError):require_selected(folder,'rat')
