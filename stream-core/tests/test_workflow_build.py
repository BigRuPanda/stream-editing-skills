from test_agent_context import ContextCase
from unittest.mock import patch
class Build(ContextCase):
    def test_isolation(self):
        from stream_core.build_steps import build_series
        def adapter(item,**opts):
            if item=='b':raise ValueError('conflict')
            return {'action':'built' if item=='a' else 'reused','path':item}
        t=build_series(self.folder,['a','b','c'],adapter=adapter,jobs=2)
        self.assertEqual(t['ready'],['a','c'])
        self.assertEqual(list(t['items']),['a','b','c'])
        self.assertTrue(t['items']['a']['technical_verified'])
        self.assertFalse(t['items']['c']['final'])

    def test_build_inputs(self):
        from stream_core.build_steps import build_inputs
        lib=self.root/'library'
        lib.mkdir()
        (lib/'a.wav').write_bytes(b'a')
        p=self.store('draft.json',{'episodes':[dict(id='rat',overlays=[dict(file='a.wav')])]})
        def key():return build_inputs(self.folder,p,'rat',lib)
        a=key()
        (lib/'a.wav').write_bytes(b'b')
        self.assertNotEqual(a,key())
        b=key()
        self.store('agent-inputs.json',dict(run_id='current',paths={'candidates':['c.json']}))
        self.store('c.json',dict(candidates=[{'in':1,'out':2}]))
        self.assertNotEqual(b,key())

    def test_prepared_folder_and_audio_track(self):
        from stream_core.materials import register
        from stream_core.build_steps import shorten
        self.store('bundle/timeline.json',dict(episodes=[dict(id='rat')]))
        register(self.folder,dict(kind='bundle',item='rat',path=self.folder/'bundle'))
        args=shorten(['deliver','--run',str(self.folder),'--episode','rat'],'highlights')
        self.assertEqual(args[1],str(self.folder/'bundle'))
