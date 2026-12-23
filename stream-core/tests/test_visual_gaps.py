from test_agent_context import ContextCase
from stream_core import materials as m
from stream_core.source_review import coverage,record_seen
from stream_core.gap_windows import find_gaps,select_gaps


class Gaps(ContextCase):
    def plan(self,key,keep):
        ref=m.inputs(self.folder)["materials"].get("selected",{}).get(key,{}).get("work")
        p=self.store(key+str(keep[0][1])+".json",dict(id=key,cuts=[{"in":a,"out":b} for a,b in keep]))
        new=m.register(self.folder,dict(item=key,path=p,kind="plan",parent_ref=ref))
        m.select(self.folder,key,"work",new,owner="lead",expected=ref)
        return new

    def test_head_tail_and_split_scope(self):
        rows=find_gaps([[0,20],[90,100]],[[3,9],[10,19],[92,96]])
        self.assertEqual([[r["in"],r["out"]] for r in rows],[[0,3],[9,10],[19,20],[90,92],[96,100]])

    def test_newly_dropped_elsewhere(self):
        m.assign(self.folder,"a","lead","ed",spans=[[0,20]])
        self.plan("a",[[0,11],[13,20]])
        self.plan("b",[[10,14]])
        record_seen(self.folder,item="a",owner="lead",purpose="other-visible",area="main",
                    evidence={"span":[[11,13]],"other_id":"b"})
        from stream_core.source_review import require_gap_review
        active=m.inputs(self.folder)['materials']['selected']['a']['work']
        require_gap_review(self.folder, 'a', active)
        def missing():
            return coverage(self.folder)["items"]["a"]["pending"]
        self.assertEqual(missing(),[])
        self.plan("b",[[10,13]])
        self.assertEqual(missing(),[])
        self.plan("b",[[10,12]])
        self.assertEqual(missing(),[[12,13]])
        with self.assertRaisesRegex(ValueError,'12.*13'):
            require_gap_review(self.folder, 'a', active)
        self.plan("b",[[10,11]])
        self.assertEqual(missing(),[[11,13]])

    def test_confirmations_only_cover_excluded_material_at_review_time(self):
        m.assign(self.folder,"a","lead","ed",spans=[[0,20]])
        evidence=dict(manual=True,span=[[0,20]],hz=1,cell=[320,180])
        def confirm():
            record_seen(self.folder,item="a",owner="reviewer",area="main",
                        purpose="independent",evidence=evidence)
        with self.assertRaises(ValueError):
            confirm()
        self.plan("a",[[0,11],[13,20]])
        confirm()
        self.plan("a",[[0,10],[13,20]])
        self.assertEqual(coverage(self.folder)["items"]["a"]["pending"],[[10,11]])
        m.assign(self.folder,"b","lead","ed-b")
        self.assertIsNone(coverage(self.folder)["items"]["b"]["spans"])

    def test_revoked_sibling_reopens_gap(self):
        m.assign(self.folder,"a","lead","ed",spans=[[0,20]])
        self.plan("a",[[0,11],[13,20]])
        self.plan("b",[[10,14]])
        m.update(self.folder, lambda data,j:j.setdefault("technical",{}).update(b="movie"))
        record_seen(self.folder,item="a",owner="lead",purpose="other-visible",area="main",
                    evidence={"span":[[11,13]],"other_id":"b"})
        m.update(self.folder, lambda data,j:j.setdefault("withdrawn",{}).update(movie="withdrawn"))
        self.assertEqual(coverage(self.folder)["items"]["a"]["pending"],[[11,13]])

    def test_subsecond_gap_has_its_own_sample(self):
        from stream_core.sheet_views import expand_view
        m.assign(self.folder,"a","lead","ed",spans=[[0,20]])
        self.plan("a",[[0,11],[11.1,20]])
        gap,=select_gaps(self.folder,dict(item="a",hz=1,offset=.5),self.meta)
        rows=expand_view({"windows":gap["windows"]},self.meta,allowed=True)
        self.assertTrue(any(11<=r["t"]<11.1 and r["span"]==[11,11.1] for r in rows))

    def test_local_change(self):
        m.assign(self.folder,"a","lead","ed",spans=[[0,20]])
        self.plan("a",[[3,9],[10,19]])
        def select(**kw):
            return select_gaps(self.folder,dict(item="a",hz=1,**kw),self.meta)
        rows=select()
        self.assertEqual(rows[0]["windows"][-1]["out"],8)
        self.assertEqual(len(select(ids=[rows[0]["id"],rows[2]["id"]])),2)
        self.plan("a",[[3,8],[10,19]])
        changed=select(filter="changed")
        self.assertEqual(changed[0]["new"],[[8,9]])
        self.assertEqual(len(changed),1)

    def test_gap_gate(self):
        from stream_core.source_review import require_gap_review
        m.assign(self.folder, "a", "lead", "ed", spans=[[0, 20]])
        with self.assertRaises(ValueError):
            require_gap_review(self.folder, "a", None)
        ref = self.plan("a", [[0, 11], [13, 20]])
        with self.assertRaisesRegex(ValueError, "11.*13"):
            require_gap_review(self.folder, "a", ref)
        record_seen(self.folder, item="a", owner="reviewer", purpose="independent",
                    area="main", evidence=dict(manual=True, span=[[11, 13]], hz=1, cell=[230, 129]))
        self.assertIsNone(require_gap_review(self.folder, "a", ref))
        new = self.plan("a", [[0, 10], [13, 20]])
        with self.assertRaisesRegex(ValueError, "10.*11"):
            require_gap_review(self.folder, "a", new)
        with self.assertRaises(ValueError):
            require_gap_review(self.folder, "a", ref)
        other = self.plan("b", [[0, 20]])
        with self.assertRaises(ValueError):
            require_gap_review(self.folder, "b", other)
        m.assign(self.folder, "b", "lead", "ed2", spans=[[0, 20]])
        require_gap_review(self.folder, "b", other)

    def test_lost_review_page(self):
        from stream_core.source_review import finish_pages, require_gap_review
        m.assign(self.folder, 'a', 'lead', 'ed', spans=[[0, 3]])
        ref = self.plan('a', [[0, 1], [2, 3]])
        folder = self.folder/'proof'
        folder.mkdir()
        target = folder/'page-0001.jpg'
        target.write_bytes(b'page')
        frames = [dict(page=1,requested=1,cover=[1,2],hz=1,panel=0,status="ok")]
        finish_pages(self.folder,folder,self.meta,1,{},frames)
        record_seen(self.folder,item="a",owner="reviewer",area="main",purpose="independent",
                    evidence=dict(path=folder/'pages.json',pages='1'))
        require_gap_review(self.folder, 'a', ref)
        target.write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError,'1.*2'):
            require_gap_review(self.folder, 'a', ref)
