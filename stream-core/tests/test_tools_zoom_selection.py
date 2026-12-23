from fractions import Fraction
import sys
from test_agent_context import ContextCase, CORE
sys.path.append(str(CORE.parent/'stream-highlights-v2'/'scripts'))
from zoom_preview import select_zooms, preview_window, times_at


class Zooms(ContextCase):
    def setUp(self):
        super().setUp()
        self.clips=[{'in':0,'out':160,'at':0},{'in':240,'out':300,'at':160,'crop':{}}]
        self.cams=[{'in':50,'out':90,'at':50,'box':{},'motion':[(50,0),(60,1),(87,1),(89,0)]},
                   {'in':90,'out':130,'at':90,'box':{}}]

    def test_chronological_subset(self):
        def pick(**kw):
            return select_zooms(self.clips,self.cams,Fraction(60),**kw)
        all_items=pick(all_zooms=True)
        self.assertEqual(pick(numbers=[1]),[all_items[0]])
        self.assertEqual(pick(times=[1,1]),pick(numbers=[1]))
        self.assertEqual(pick(times=[1.5])[0]['number'],2)
        self.assertEqual(all_items[2]['target']['at'],160)
        with self.assertRaises(ValueError):
            pick(times=[3])

    def test_cross_cut(self):
        fps=Fraction(60000,1001)
        w=preview_window(self.clips[1],self.clips,220,10)
        self.assertEqual(times_at(w,9,fps),(159/fps,159/fps))
        self.assertEqual(times_at(w,10,fps),(240/fps,160/fps))
        self.assertEqual(w['last']-w['first'],70)
        self.assertNotIn('crop',w['original'][-1])
