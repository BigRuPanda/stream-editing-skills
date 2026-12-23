from test_agent_context import ContextCase
from stream_core import materials as m
from stream_core.source_review import coverage,record_seen
from stream_core.material_select import describe
from stream_core.gap_windows import select_gaps
from stream_core.draft_changes import folder


class VisualRoute(ContextCase):
    def test_blind_payload_stays_neutral(self):
        files={}
        for name in ("draft.mp4","cuts.tsv","speech.tsv"):
            p=self.store("neutral/"+name,{"id":"a"})
            files[name]=m.file_hash(p)
        root=folder(self.folder,"a")/"1"/"ready"
        root.mkdir(exist_ok=True,parents=True)
        mapping=root/"source-cuts.tsv"
        mapping.write_text("fps\tdraft_in_frame\tdraft_out_frame\tsource_in_frame\tsource_out_frame\n60\t0\t30\t50\t80\n")
        ref=m.register(self.folder,dict(kind="draft",item="a",path=self.folder/"neutral/draft.mp4",version=1,
            files=files,profile=dict(fps=60),attempt="ready",mapping_hash=m.file_hash(mapping)))
        self.store(root/"proof.json",dict(proofs=[dict(ref=ref)]))
        m.select(self.folder,"a","review",ref,owner="lead",expected=None)
        m.assign(self.folder,"a","lead","ed",spans=[[10,20]])
        blind,=describe(self.folder,["a"],view="blind",ref=ref)
        self.assertEqual(set(blind),{"id","version","draft_ref","draft","cuts","speech"})

    def test_series_route(self):
        for key in ("a","b"):
            m.assign(self.folder,key,"lead","ed-"+key,spans=[[0,30]])
            p=self.store(key+".json",dict(id=key,keep=[{"in":0,"out":10},{"in":20,"out":30}],
                                          editor_reasons=["private"]))
            ref=m.register(self.folder,dict(kind="plan",item=key,path=p))
            m.select(self.folder,key,"work",ref,owner="lead",expected=None)
        gap,=select_gaps(self.folder,dict(item="b",hz=1),self.meta)
        self.assertFalse(set(gap)&{"editor_reasons","other_findings","required_decisions"})
        for key,purpose,spans in [("a","independent",[[10,20]]),("@run","shorts-1",[[0,60]]),
                                  ("@run","shorts-2",[[0,10],[20,60]])]:
            record_seen(self.folder,item=key,owner="reviewer",purpose=purpose,area="main",
                        evidence=dict(manual=True,span=spans,hz=1,cell=[320,180]))
        result=coverage(self.folder)
        self.assertEqual(result["items"]["a"]["pending"],[])
        self.assertEqual(result["items"]["b"]["pending"],[[10,20]])
        self.assertEqual(result["shorts-1"]["unseen"],[])
        self.assertEqual(result["shorts-2"]["unseen"],[[10,20]])
