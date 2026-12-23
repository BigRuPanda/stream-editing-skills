from test_agent_context import ContextCase,write_json
from unittest.mock import patch

class Analysis(ContextCase):
    def test_progress_and_resume(self):
        from stream_core.analysis_steps import analyze
        from stream_core.materials import inputs
        calls=[]
        def save(args,source,session):
            calls.append(args.start)
            if args.start:
                self.assertTrue(inputs(self.folder)['paths']['asr_windows'])
            write_json(args.output,dict(source=str(source),offset=args.start,duration=args.duration,
                audio_track=0,segments=[],ranges=[{'in':args.start,'out':args.start+args.duration}]))
        with patch('stream_core.analysis_steps.save_transcript',save),patch('stream_core.analysis_steps.diarize',side_effect=RuntimeError('model')):
            a=analyze(self.folder,{'spans':[[0,20],[20,40],[40,60]]},lambda s:None)
            self.assertEqual((a['candidates'],a['diarization']),('ready','failed'))
            self.assertEqual(calls,[0,20,40])
            from stream_core.agent_context import extract
            self.assertTrue(extract(self.folder,[(0,40)],['candidates'],{})['complete'])
            self.store('agent-inputs.json',dict(run_id='current'))
            analyze(self.folder,{},lambda s:None)
            self.assertEqual(len(calls),3)
            self.assertEqual(len(inputs(self.folder)['paths']['asr_windows']),3)
            with self.assertRaises(ValueError):analyze(self.folder,{'audio_track':1},print)

    def test_primary_is_not_duplicated(self):
        from stream_core.build_steps import paths
        self.store('agent-inputs.json',dict(run_id='current',paths={'asr_windows':['w.json'],'asr_primary':'v.json'}))
        self.store('w.json',dict(ranges=[{'in':0,'out':30}]))
        self.store('v.json',dict(ranges=[{'in':0,'out':30}]))
        self.assertEqual(paths(self.folder,'asr'),[self.folder/'v.json'])

    def test_interrupted_coverage(self):
        from stream_core.analysis_steps import analyze
        from stream_core.materials import inputs
        events=[]
        def save(args,source,session):
            if args.start and len(events)==1:
                raise RuntimeError('interrupted')
            write_json(args.output,dict(source=str(source),offset=args.start,duration=args.duration,
                audio_track=0,segments=[],ranges=[{'in':args.start,'out':args.start+args.duration}]))
        with patch('stream_core.analysis_steps.save_transcript',save):
            with self.assertRaises(RuntimeError):
                analyze(self.folder,{'spans':[[0,30],[30,60]],'only':'asr'},events.append)
            self.assertEqual(inputs(self.folder)['materials']['analysis']['coverage'],'partial')
            events.append('resumed')
            analyze(self.folder,{'only':'asr'},events.append)
            self.assertEqual(len(events),3)
