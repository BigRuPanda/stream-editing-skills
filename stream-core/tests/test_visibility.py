"""The absence of editorial locks must not bypass geometry or privacy checks."""
import sys
import unittest
from test_agent_context import CORE
sys.path.insert(0,str(CORE.parent/'stream-shorts-v2/scripts'))
from shorts import normalize


class VisibilityTests(unittest.TestCase):
    def setUp(self):
        self.info = dict(width=1920,height=1080,frames=120)
        self.cut = {'in':.2,'out':1,'game':[420,0,1080,1080],'webcam':None}
        self.recipe = dict(id='one',title='one',description='one',cuts=[self.cut])

    def test_normalize_without_mandatory_moments(self):
        self.assertEqual(normalize(self.recipe,self.info)['frames'],48)
        with self.assertRaises(ValueError):
            normalize(dict(self.recipe,required=[]),self.info)

    def test_invalid_cut_still_fails(self):
        with self.assertRaises(ValueError):
            normalize(dict(self.recipe,cuts=[dict(self.cut,game=[1500,0,1080,1080])]),self.info)
        with self.assertRaises(ValueError):
            normalize(dict(self.recipe,privacy=[dict(rect=[-1,20,45,46],out=.4,**{'in':.1})]),self.info)
