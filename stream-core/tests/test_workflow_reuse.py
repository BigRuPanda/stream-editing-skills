from test_agent_context import ContextCase

class Reuse(ContextCase):
    def test_decide(self):
        from stream_core.build_steps import plan_build
        keys=dict(picture='1',sound='2')
        def choose(old,**kwargs):
            return plan_build(previous=old,required=keys,available=set(keys),**kwargs)
        self.assertIn('picture',choose(None)['create'])
        self.assertIn('picture',choose(dict(picture='1'))['reuse'])
        self.assertEqual(choose({})['status'],'needs_full_render')
        self.assertIn('picture',choose(keys,force_full=True)['create'])

    def test_unknown_version_cannot_select(self):
        from stream_core.materials import register,select
        path=self.store('draft.json',dict(id='rat'))
        ref=register(self.folder,dict(item='rat',path=path,kind='plan'))
        with self.assertRaises(ValueError):select(self.folder,'rat','review',ref,owner='lead',expected=None)
