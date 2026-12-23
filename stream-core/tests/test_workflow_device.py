from test_agent_context import ContextCase

class Device(ContextCase):
    def test_second_window(self):
        from stream_core.device_fallback import run_speech_step,device_state
        calls=[]; alerts=[]
        for i in [1,2,3]:
            def invoke(d):
                calls.append((i,d))
                if i==2 and d=='cuda':raise RuntimeError('No CUDA provider')
            run_speech_step(self.folder,'asr',i,'cuda',invoke,notify=alerts.append)
        self.assertEqual(calls,[(1,'cuda'),(2,'cuda'),(2,'cpu'),(3,'cpu')])
        self.assertEqual(len(alerts),1)
        self.assertEqual(device_state(self.folder)['unit'],2)
        for error in [ValueError('bad json (cuda)'),FileNotFoundError('cuda')]:
            with self.assertRaises(type(error)):
                run_speech_step(None,'asr',2,'cuda',lambda d: (_ for _ in ()).throw(error))
