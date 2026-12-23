from test_agent_context import ContextCase
from stream_core.source_review import finish_pages
from stream_core.sheet_reuse import merge_requests, resolve_pages
from stream_core.sheet_views import expand_view


class Reuse(ContextCase):
    def rows(self,hz=1,offset=0):
        return expand_view(dict(windows=[{"in":10,"out":12,"hz":hz,"offset":offset}]),
                           self.meta,allowed=True)

    def prior(self,late=False):
        folder=self.folder/"prior"
        folder.mkdir()
        (folder/"page-0001.jpg").write_bytes(b"fixture")
        rows=self.rows()
        for row in rows:
            row.update(page=1,actual_q=row["requested_q"],status="ok",requested=row["t"],actual=row["t"])
        if late:
            rows[0]["actual_q"]="900001/90000"
        finish_pages(self.folder,folder,self.meta,1,{},rows)

    def test_tick_mismatch(self):
        self.prior(True)
        self.assertFalse(resolve_pages(self.folder,dict(plan={},rows=self.rows()),mode="exact")["matched_pages"])

    def test_exact_subset(self):
        self.prior()
        def find(rows):
            return resolve_pages(self.folder,dict(plan={},rows=rows),mode="supplement")
        self.assertEqual([r["t"] for r in find(self.rows(2))["missing_requests"]],[10.5,11.5])
        self.assertFalse(find(self.rows(1,.5))["matched_pages"])
        self.assertEqual(find(self.rows())["missing_requests"],[])

    def test_supplement_does_not_double_count_pages(self):
        from stream_core.sheet_reuse import compose
        self.prior()
        rows=self.rows(2)
        reuse=resolve_pages(self.folder,dict(plan={},rows=rows),mode="supplement")
        new=[dict(page=2,actual=t) for t in (10.5,11.5)]
        self.assertEqual([r["page"] for r in compose(rows,new,reuse,False)],[1,2,1,2])

    def test_overlap_preserves_origins(self):
        windows=[{"in":a,"out":b,"hz":1,"gap_id":k} for a,b,k in [(65,80,"a"),(73,90,"b"),(84,100,"c")]]
        rows=merge_requests(expand_view(dict(windows=windows),self.meta,allowed=True))
        self.assertEqual([r["t"] for r in rows],list(range(65,100)))
        self.assertEqual(set(rows[9]["origins"]),{"a","b"})

    def test_geometry_does_not_reuse_fixed_as_adaptive(self):
        self.prior()
        for plan in (dict(adaptive=False),dict(upscale=True),dict(preset='overview')):
            hit=resolve_pages(self.folder,dict(plan=plan,rows=self.rows()),mode='exact')
            self.assertFalse(hit['matched_pages'])

    def test_merge_whole_panels(self):
        plan = dict(panels=[{},dict(crop=[0,0,240,180])],
                    windows=[{'in':0,'out':1,'hz':1,'crop':c,'gap_id':str(i)}
                             for i,c in enumerate(([0,0,640,360],[5,4,640,360],[0,0,640,360]))])
        frames=merge_requests(expand_view(plan,self.meta,allowed=True))
        self.assertEqual([f['panel'] for f in frames],[0,1,0,1])
        self.assertEqual([f['origins'] for f in frames],[['0','2'],['0','2'],['1'],['1']])
