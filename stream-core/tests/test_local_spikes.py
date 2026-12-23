from test_agent_context import ContextCase
from unittest.mock import patch
from stream_core import pauses,recheck

class Spikes(ContextCase):
    def setUp(self):
        super().setUp()
        self.cuts=[(0,10),(30,60)]
        self.doc=dict(source=str(self.src),audio_track=0,segments=[],ranges=[{'in':0,'out':60}])
    def test_inside_and_crossing(self):
        mid=dict(kind='audio_spike',start=19,end=20)
        with patch.object(recheck,'repeat',return_value=[]) as repeat:
            r=recheck.review_edges(self.folder,self.cuts,[],self.doc,[mid,dict(mid,kind='chat_burst')])
            self.assertEqual(r['checks'][1]['status'],'clear')
            self.assertNotIn('priority',r['pauses'][0])
            self.assertFalse(r['pauses'][0]['auto_cut'])
            self.assertFalse(repeat.called)
        t=5746.416667
        spike=dict(kind='audio_spike',start=5746.375,end=5746.5)
        self.assertEqual(pauses.crossing_edges([spike],[t,5746.5,5746.375]),{t,5746.375})
        points=[(0,5741.716667),(t,5800)]
        result=recheck.repeat_spans(points,[],[],[spike],5800)
        self.assertEqual(result,[(t-.5,t+.5)])
        shifted=self.store('word.json',dict(self.doc,segments=[dict(start=5746.397,end=5746.437,text='а')]))
        with patch.object(recheck,'open_run',return_value=dict(self.meta,duration=5800)),patch.object(recheck,'repeat',return_value=[shifted]):
            r=recheck.review_edges(self.folder,points,[],dict(self.doc,ranges=[{'in':0,'out':5800}]),[spike])
            self.assertIn('crosses-edge',r['checks'][1]['reasons'])

    def test_independent_reasons(self):
        for kind in ('pause','unrecognized_speech','profanity','truncated'):
            events=[dict(kind=kind,start=11,end=29,confirmed=True)]
            rows=pauses.assess(self.doc,[(10,30)],events,{})
            self.assertIn((10,30),recheck.repeat_spans(self.cuts,[],rows,events,60))
        spike=dict(kind='audio_spike',start=30,end=30.25)
        with patch.object(recheck,'repeat',return_value=[]) as repeat:
            recheck.review_audio(self.folder,self.doc,[(10,30)],[spike])
            self.assertEqual(repeat.call_args.args[1],[(29.5,30.5)])
        self.assertEqual(recheck.repeat_spans([(5,30)],[],[],[spike],60),[(29.5,30.5)])

    def test_fractional_cut_measured_peak(self):
        from stream_core.measure import audio_events
        t=625/60
        for index,want in [(19,set()),(20,{t})]:
            levels=[(t-2.5+i*.125,t-2.5+(i+1)*.125,-50,-3 if i==index else -50) for i in range(40)]
            self.assertEqual(pauses.crossing_edges(audio_events(levels),[t]),want)
