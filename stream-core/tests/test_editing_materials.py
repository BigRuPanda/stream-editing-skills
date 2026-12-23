from test_agent_context import ContextCase,CORE,write_json
import subprocess,sys,json
from stream_core import materials as m

class Materials(ContextCase):
    def test_exact_blind_request(self):
        from stream_core.material_select import describe
        from stream_core.draft_changes import folder
        run=self.folder
        def draft(n):
            files={}
            for f in ('draft.mp4','cuts.tsv','speech.tsv'):
                p=run/n/f;p.parent.mkdir(exist_ok=True);p.write_text(n)
                files[f]=m.file_hash(p)
            h=folder(run,'a')/'6'/n;h.mkdir(parents=True)
            q=h/'source-cuts.tsv'
            q.write_text('fps\tdraft_in_frame\tdraft_out_frame\tsource_in_frame\tsource_out_frame\n60\t0\t30\t50\t80\n')
            ref=m.register(run,dict(kind='draft',item='a',path=run/n/'draft.mp4',version=6,files=files,
                                    profile=dict(fps=60),attempt=n,mapping_hash=m.file_hash(q)))
            write_json(h/'proof.json',dict(proofs=[dict(ref=ref)]))
            return ref
        old,ref=draft('old'),draft('current')
        m.select(run,'a','review',ref,owner='lead',expected=None)
        for opts in [dict(ref=old),dict(stage='work'),dict(version=5)]:
            self.assertEqual(describe(run,['a'],view='blind',**opts),[dict(id='a',status='unavailable')])
        def cli():
            r=subprocess.run([sys.executable,'-B',CORE/'analysis.py','materials','--run',run,'--id','a','--id','b',
                '--view','blind','--version','6','--ref',ref,'--verbose'],capture_output=True,encoding='utf8')
            self.assertEqual(r.returncode,0,r.stderr)
            self.assertNotIn('source-cuts',r.stdout+r.stderr)
            return json.loads(r.stdout)
        a,b=cli()
        self.assertEqual(set(a),{'id','version','draft_ref','draft','cuts','speech'})
        self.assertEqual(a['draft_ref'],ref)
        self.assertEqual(b['status'],'unavailable')
        self.assertEqual(describe(run,['a'],stage='review',version=5)[0]['materials'],[])
        (run/'current/cuts.tsv').write_text('bad')
        self.assertEqual(cli()[0]['status'],'unavailable')
