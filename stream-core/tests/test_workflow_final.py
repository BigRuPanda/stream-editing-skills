from test_agent_context import ContextCase
class Checks(ContextCase):
    def test_scoped(self):
        from stream_core.materials import register
        from stream_core.acceptance import record_check,remaining_checks
        movie=self.folder/'test.mp4'
        movie.write_bytes(b'checked')
        ref=register(self.folder,dict(kind='technical',item='rat',version=2,path=movie))
        def mark(method,result):
            record_check(self.folder,'rat',ref,owner='editor',method=method,scope='all',result=result,evidence='audio1',required=True)
        mark('listen','pending');mark('audio_measurement','done')
        self.assertEqual([x['method'] for x in remaining_checks(self.folder,'rat',ref)],['listen'])
        mark('listen','done')
        self.assertEqual(remaining_checks(self.folder,'rat',ref),[])
        movie.write_bytes(b'changed')
        with self.assertRaises(ValueError):mark('listen','done')
