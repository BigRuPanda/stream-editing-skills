from test_agent_context import ContextCase, write_json
from stream_core import materials as m
from stream_core.source_review import coverage, record_seen, finish_pages


class Seen(ContextCase):
    def cover(self):
        return coverage(self.folder, spans=None, ids=None)

    def test_only_confirmed_cells_count(self):
        folder=self.folder/"pages"
        folder.mkdir()
        frames=[]
        for i in range(60):
            page=i//2+1
            (folder/f"page-{page:04}.jpg").write_bytes(b"fixture")
            frames.append(dict(page=page, requested=i, cover=[i,i+1], hz=1, panel=0,
                               status="missing" if i==8 else "ok"))
        finish_pages(self.folder,folder,self.meta,1,{},frames)
        self.assertEqual(self.cover()["unseen"],[[0,60]])
        for _ in range(2):
            record_seen(self.folder,item="@run",owner="ed",purpose="search",area="main",
                        evidence=dict(path=folder/"pages.json",pages="1-15"))
        self.assertEqual(self.cover()["unseen"],[[8,9],[30,60]])
        self.assertEqual(self.cover()["missing"],[8])
        (folder/"page-0001.jpg").write_bytes(b"changed")
        self.assertEqual(self.cover()["unseen"][0],[0,2])

    def test_source_page_preserves_failure_reason(self):
        from unittest.mock import patch
        from stream_core.frames import FrameResult
        from stream_core.sheets import render_pages
        plan=dict(windows=[{"in":0,"out":1,"hz":1}])
        def missing(run,media,stream,batch):
            for q in batch:
                yield FrameResult(q.id,q.t,None,None,"sample unavailable")
        with patch("stream_core.sheets.read_many",missing):
            rows=render_pages(self.folder,self.src,1,plan,self.folder/"lost")
        self.assertEqual(rows[0]["status"],"missing")
        self.assertEqual(rows[0]["reason"],"sample unavailable")
        self.assertEqual(rows[0]["page"],"page-0001.jpg")

    def test_roles_and_areas(self):
        m.assign(self.folder,"a","lead","ed",spans=[[10,20]])
        evidence=dict(manual=True,span=[[0,60]],hz=1,cell=[320,180])
        record_seen(self.folder,item="a",owner="ed",purpose="search",area="webcam",evidence=evidence)
        self.assertEqual(self.cover()["unseen"],[[0,60]])
        record_seen(self.folder,item="a",owner="ed",purpose="search",area="main",evidence=evidence)
        self.assertEqual(self.cover()["unseen"],[])
        with self.assertRaises(ValueError):
            record_seen(self.folder,item="a",owner="ed",purpose="independent",area="main",evidence=evidence)

    def test_camera_coverage_is_separate_and_advisory(self):
        from stream_core.source_review import webcam_coverage
        m.assign(self.folder,"a","lead","ed",spans=[[0,5],[10,12]])
        def report(name="left", spans=None):
            return webcam_coverage(self.folder,item="a",camera=name,spans=spans)
        def seen(owner, purpose, a, b):
            record_seen(self.folder,item="a",owner=owner,purpose=purpose,area="webcam",
                        evidence=dict(manual=True,camera="left",span=[[a,b]],hz=2,cell=[240,180]))
        seen("ed","search",1,3)
        seen("other","search",0,12)
        seen("ed","overview",0,12)
        self.assertEqual(report()["unseen"],[[0,1],[3,5],[10,12]])
        self.assertEqual(report()["seconds"],5)
        self.assertEqual(report(spans=[[0,5],[6,9]])["unseen"],[[0,1],[3,5]])
        self.assertEqual(report("right")["unseen"],[[0,5],[10,12]])
        self.assertEqual(self.cover()["unseen"],[[0,60]])
        with self.assertRaises(ValueError):
            report("../camera")

    def test_camera_pages_and_shorts(self):
        from stream_core.source_review import webcam_coverage
        self.meta["format"]="shorts"
        self.store("run.json",self.meta)
        from stream_core import read_json
        self.store("timebase.json",dict(read_json(self.folder/"timebase.json"),format="shorts"))
        folder=self.folder/"cam"
        folder.mkdir()
        target=folder/"page-0001.jpg"
        target.write_bytes(b"fixture")
        frames=[dict(page=1,requested=i,cover=[i,i+1],hz=1,panel=0,
                     status="missing" if i==1 else "ok") for i in range(3)]
        finish_pages(self.folder,folder,self.meta,1,{},frames)
        def report():
            return webcam_coverage(self.folder,item="@run",camera="host",spans=[[0,3]])
        self.assertEqual(report()["unseen"],[[0,3]])
        record_seen(self.folder,item="@run",owner="lead",purpose="shorts-1",area="webcam",
                    evidence=dict(camera="host",path=folder/"pages.json",pages="1"))
        self.assertEqual(report()["unseen"],[[1,2]])
        self.assertEqual(report()["missing"],[1])
        self.assertEqual(self.cover()["shorts-1"]["unseen"],[[0,60]])
        target.write_bytes(b"changed")
        self.assertEqual(report()["unseen"],[[0,3]])

    def test_camera_cli_reports_gaps_without_failure(self):
        from stream_core.materials import configure, command
        import argparse,json
        parser=argparse.ArgumentParser()
        configure(parser.add_subparsers())
        m.assign(self.folder,"a","lead","ed",spans=[[0,5]])
        args=parser.parse_args(["materials","coverage","--run",str(self.folder),"--id","a",
                                "--area","webcam","--camera","host","--json"])
        self.assertEqual(json.loads(command(args))["unseen"],[[0,5]])
        args.json=False
        self.assertIn("0–5",command(args))
