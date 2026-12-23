from test_agent_context import ContextCase,CORE
import sys
class Duration(ContextCase):
    def test_short_story_and_game_in_series(self):
        sys.path.insert(0,str(CORE.parent/'stream-highlights-v2/scripts'))
        import stream_edit as se
        ready=[]; clips=[]
        for i,(kind,seconds) in enumerate(zip(['story','story','game','game','watch','game'],[100,300,366,536,600,599])):
            e={'id':str(i),'type':kind,'keep':[{'in':0,'out':seconds,'kind':'game'}]}
            self.assertEqual(se.episode_kind(e),kind)
            rows,n=se.normalize_clips(e,60,dict(frames=40000))
            ready.append(n/60);clips.append(rows)
        self.assertEqual(ready,[100,300,366,536,600,599])
        self.assertEqual(se.episode_kind({}),'game')
        with self.assertRaises(ValueError):se.episode_kind({'type':'bogus'})
        with self.assertRaises(ValueError):se.normalize_clips({'id':'a','keep':[{'in':2,'out':2,'kind':'game'}]},60,dict(frames=40000))
        with self.assertRaises(ValueError):se.validate_shared_scenes([],[(0,6000,'a','game'),(0,6000,'b','game')],{'a','b'},60,40000)
        self.assertNotIn('short_stream', (CORE.parent/'stream-highlights-v2/scripts/stream_edit.py').read_text(encoding='utf8'))
