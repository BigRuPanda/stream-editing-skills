from test_agent_context import ContextCase
from math import log10
class Mix(ContextCase):
    def test_only_additions(self):
        from stream_core.gain import mix_adjustments
        def peak(src,rows):
            return 20*log10(src+sum(x['value']*10**(x['gain_db']/20) for x in rows))
        x=mix_adjustments(.8,[dict(gain_db=0,value=.2),dict(gain_db=0,value=0)],target_db=-1,measure=peak)
        self.assertEqual(x['source_delta_db'],0)
        self.assertLess(x['additions'][0]['gain_db'],0)
        self.assertEqual(x['additions'][1]['gain_db'],0)
        from stream_core.export_common import fade_keys
        self.assertEqual(fade_keys({'in':20,'out':40,'gain_keys':[[0,.5],[20,1]]},1),{20:.5,40:1})

    def test_reference_before_mute(self):
        from pathlib import Path
        import sys
        sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'stream-highlights-v2/scripts'))
        from verify_mute_audio import unmuted_spans
        rows=unmuted_spans(dict(clips=[{'in':0,'out':60,'at':0}],source_gain_db=-12),60)
        self.assertEqual(rows[0]['gain_db'],-12)

    def test_affected_intervals(self):
        from stream_core.gain import cue_groups
        cues=[{'at':2,'in':0,'out':2},{'at':3,'in':0,'out':3},{'at':9,'in':0,'out':1}]
        self.assertEqual([(a,b) for a,b,g in cue_groups(cues)],[(2,6),(9,10)])
