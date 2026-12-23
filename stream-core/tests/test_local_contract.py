from test_agent_context import ContextCase,CORE
from stream_core.agent_context import SECTIONS
import subprocess,sys

class Contract(ContextCase):
    def test_removed_paths_and_routes(self):
        for p in (CORE/'analysis.py',CORE.parent/'stream-shorts-v2/scripts/shorts.py'):
            help_text=subprocess.check_output([sys.executable,'-B',p,'--help'],text=True,encoding='utf-8')
            self.assertNotIn('scan-hud',help_text)
            self.assertNotIn('watch',help_text.split('}')[0])
        self.assertEqual(set(SECTIONS),{'inputs','speech','speakers','events','candidates','decisions'})
        for name in ('hud','ocr','watch'):
            self.assertFalse((CORE/'stream_core'/(name+'.py')).exists())
    def test_editorial_survives(self):
        sys.path.insert(0,str(CORE.parent/'stream-highlights-v2/scripts'))
        import stream_edit as edit
        from media_export import animated_crop_filter
        with self.assertRaises((ValueError,KeyError)):
            edit.protect_watches([{'in':1,'out':5}],[],60,600)
        self.assertIn('perspective=',animated_crop_filter({'crop':dict(left=10,top=10,width=80,height=80),'motion':[(0,0),(3,1)],'in':0},(100,100)))


    def test_only_supported_observations_can_request_review(self):
        from stream_core.events import _additional
        from stream_core.agent_context import extract
        from stream_core.recheck import review_edges
        from stream_core.pauses import assess
        src=dict(run_id='current',source=str(self.src),audio_track=0)
        old=dict(kind='retired_detector',start=10.4,end=10.9,kinds=['old_signal'])
        reply=dict(kind='reply',start=14,end=15)
        manual=dict(kind='local_note',start=20,end=21,confirmed=True)
        path=self.store('observations.json',dict(src,ranges=[{'in':0,'out':60}],timeline=[old,reply,manual]))
        asr=dict(src,segments=[],ranges=[{'in':0,'out':60}])
        with self.subTest('gaps'):
            rows=assess(asr,[(10,11),(13,16),(19,22)],[old,reply,manual],{})
            self.assertEqual(rows[0]['reasons'],['no_evidence'])
            self.assertIn('reply',rows[1]['reasons'])
            self.assertIn('local_note',rows[2]['reasons'])
        with self.subTest('approval'):
            checks=review_edges(self.folder,[(0,10),(11,60)],[],asr,[old])['checks']
            self.assertEqual(checks[1]['status'],'clear')
        with self.subTest('import'):
            selected,_=_additional(path,self.meta)
            self.assertEqual(selected,[reply,manual])
        with self.subTest('context'):
            ctx=extract(self.folder,[(0,25)],['events'],{'events':path})
            self.assertEqual([q['kind'] for q in ctx['events']],['reply','local_note'])
