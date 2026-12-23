from test_agent_context import ContextCase
from stream_core import materials as m
from stream_core.source_review import subtract


class Assignments(ContextCase):
    def test_disjoint_scope(self):
        self.assertEqual(subtract([[0,100]], [[10,20],[90,95]]), [[0,10],[20,90],[95,100]])
        for spans in ([[0,61]], [[4,3]], [[0,float("nan")]]):
            with self.assertRaises(ValueError):
                m.assign(self.folder,"a","lead","ed",spans=spans)

    def test_overlap_is_not_ownership(self):
        m.assign(self.folder,"a","lead","ed",spans=[[10,20],[50,55]])
        m.assign(self.folder,"b","lead","ed-b",spans=[[15,30]])
        m.assign(self.folder,"a","lead","ed")
        with self.assertRaises(ValueError):
            m.assign(self.folder,"a","ed","other",spans=[[0,1]])
        j=m.inputs(self.folder)["materials"]
        self.assertEqual(j["visual"]["assignments"], {"a":[[10,20],[50,55]],"b":[[15,30]]})
        self.assertEqual(j["editors"]["a"],"ed")
