"""Long-form editorial handoff, isolated from footage and external services."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import json
import subprocess
import sys

from test_agent_context import ContextCase, CORE
from stream_core import materials as m, read_json, write_json
from stream_core import remarks as log
from stream_core.draft_changes import folder
from stream_core.plan_versions import submit_plan


class Remarks(ContextCase):
    def setUp(self):
        super().setUp()
        self.id = 'one'
        self.work = self.submit()
        m.assign(self.folder, self.id, 'lead', 'ed', spans=[[0, 60]])

    def submit(self, item='one', **values):
        entry = dict(id=item, keep=[{'in': 1, 'out': 2}, {'in': 4, 'out': 5}])
        entry.update(values)
        path = self.store(item+'.json', dict(episodes=[entry]))
        old = m.lookup(self.folder, item, 'work')
        return submit_plan(self.folder, item, path, owner='lead', expected=old and old['ref'])

    def apply(self, *rows, who='qa'):
        return log.update(self.folder, self.id, who, rows, work_ref=self.work["ref"])

    def verify(self, **kw):
        return log.require_ready(self.folder, self.id, **kw)

    def test_explicit_completion_even_when_empty(self):
        with self.assertRaisesRegex(ValueError, 'remarks'):
            self.verify()
        with self.assertRaises(ValueError):
            log.finish(self.folder, self.id, 'ed', 0,work_ref=self.work['ref'])
        log.finish(self.folder, self.id, 'qa', 0,work_ref=self.work['ref'])
        self.verify()
        self.apply(dict(remark='Restore the ending'))
        with self.assertRaisesRegex(ValueError, 'Restore the ending'):
            self.verify()

    def test_only_confirmed_resolutions_count(self):
        result = self.apply(dict(remark='Timing',time='00:01.5–00:02'),dict(remark='Music'))
        log.finish(self.folder,self.id,'qa',result['revision'])
        rows = [dict(id=1,rev=1,status='fixed',decision='Extended'),
                dict(id=2,rev=1,status='rejected',decision='Masks speech')]
        self.apply(*rows, who='ed')
        with self.assertRaises(ValueError):
            self.verify()
        with self.assertRaises(ValueError):
            self.apply(dict(id=1,rev=2,status='verified'),who='ed')
        self.apply(dict(id=1,rev=2,status='verified'))
        self.apply(dict(id=2,rev=2,status='verified'),who='lead')
        self.verify()
        saved=read_json(log.path_for(self.folder,self.id))
        self.assertEqual(saved['items'][1]['decision'],'Masks speech')
        self.assertEqual(saved['items'][1]['status'],'rejected')
        saved['items'][1]['decision']=''
        write_json(log.path_for(self.folder,self.id),saved)
        with self.assertRaises(ValueError):
            self.verify()

    def test_late_observation_reopen_reviewed_scene_and_withdraw(self):
        result=self.apply(dict(remark='Physical interaction',status='verified',decision='Whole gesture visible'))
        log.finish(self.folder,self.id,'qa',result['revision'])
        self.verify()
        self.apply(dict(id=1,rev=1,status='open'))
        with self.assertRaises(ValueError):
            self.verify()
        with self.assertRaises(ValueError):
            self.apply(dict(id=1,rev=2,status='rejected'))
        result=self.apply(dict(id=1,rev=2,status='rejected',decision='Duplicate'))
        log.finish(self.folder,self.id,'qa',result['revision'])
        self.verify()

    def test_two_writers_and_partial_retry(self):
        self.apply(dict(remark='a'),dict(remark='b'))
        def edit(note):
            return self.apply(dict(id=1,rev=1,status='fixed',decision=note),who='ed')
        with ThreadPoolExecutor(2) as pool:
            result=list(pool.map(edit,['a','b']))
        self.assertEqual(sorted(len(r['conflicts']) for r in result),[0,1])
        out=self.apply(dict(id=1,rev=1,status='verified'),dict(id=2,rev=1,status='verified',decision='ok'))
        self.assertEqual(out['conflicts'][0]['rev'],2)
        self.assertEqual(read_json(log.path_for(self.folder,self.id))['items'][1]['status'],'verified')
        with self.assertRaises(ValueError):
            log.finish(self.folder,self.id,'qa',1)

    def test_metadata_carries_but_same_version_new_cut_needs_rebase(self):
        r=self.apply(dict(remark='A',status='verified',decision='done'),dict(remark='B',status='verified',decision='ok'))
        log.finish(self.folder,self.id,'qa',r['revision'])
        self.submit(title='New title',description='changed',tags=['short'])
        self.verify()
        self.submit(chapters=[{'time':1.0, 'title':'New intro'}])
        self.verify()
        changed=self.submit(keep=[{'in':3,'out':5}])
        with self.assertRaisesRegex(ValueError,'rebase'):
            self.verify()
        before=log.show(self.folder,self.id)
        log.rebase(self.folder,self.id,'qa',before['revision'],changed['ref'],[1])
        doc=log.show(self.folder,self.id)
        self.assertEqual([x['status'] for x in doc['items']],['open','verified'])
        with self.assertRaises(ValueError):
            self.verify()

    def test_draft_time_maps_across_cut_after_disclosure(self):
        files={}
        for name in ('draft.mp4','cuts.tsv','speech.tsv'):
            files[name]=m.file_hash(self.store('neutral/'+name,{'id':self.id}))
        root=folder(self.folder,self.id)/'1'/'abc'
        root.mkdir(exist_ok=True,parents=True)
        mapping=root/'source-cuts.tsv'
        mapping.write_text('fps\tdraft_in_frame\tdraft_out_frame\tsource_in_frame\tsource_out_frame\n60\t0\t60\t60\t120\n60\t60\t120\t240\t300\n')
        ref=m.register(self.folder,dict(kind='draft',item=self.id,path=self.folder/'neutral/draft.mp4',version=1,
            files=files,profile=dict(fps=60),attempt='abc',work_ref=self.work['ref'],mapping_hash=m.file_hash(mapping)))
        self.store(root/'proof.json',dict(proofs=[dict(ref=ref)]))
        m.select(self.folder,self.id,'review',ref,owner='lead',expected=None)
        result=self.apply(dict(remark='Reaction',time=[.5,1.5],draft_ref=ref))
        self.assertEqual(log.show(self.folder,self.id)['items'][0]['source'],[[1.5,2.0],[4.0,4.5]])
        self.submit(title='New title')
        self.assertIsNone(m.lookup(self.folder,self.id,'review'))
        log.finish(self.folder,self.id,'qa',result['revision'])
        self.assertEqual(log.show(self.folder,self.id)['items'][0]['source'],[[1.5,2.0],[4.0,4.5]])

    def test_bad_draft_clock_cannot_poison_episode(self):
        with self.assertRaises(ValueError):
            self.apply(dict(remark='Gesture',time='2–3',draft_ref='unknown'))
        self.assertFalse(log.path_for(self.folder,self.id).exists())
        log.finish(self.folder,self.id,'qa',0,work_ref=self.work['ref'])
        self.verify()

    def test_reviewer_refines_time_without_erasing_proposal(self):
        self.apply(dict(remark='Gesture',time='2–3'))
        self.apply(dict(id=1,rev=1,time=[1.8,3.2],status='open'))
        result=self.apply(dict(id=1,rev=1,decision='done',status='fixed'),who='ed')
        self.assertEqual(result['conflicts'][0]['time'],[1.8,3.2])
        self.assertEqual(result['conflicts'][0]['remark'],'Gesture')

    def test_cli_batch_and_isolated_status(self):
        def cli(*args):
            return subprocess.run([sys.executable,'-B',str(CORE/'analysis.py'),'remarks',*args,
                                   '--run',str(self.folder)],capture_output=True,encoding='utf-8')
        two=self.submit(item='two')
        self.assertEqual(cli('finish','--id','one','--owner','qa','--revision','0','--work-ref',self.work['ref']).returncode,0)
        result=cli('check','--id','one','--id','two','--json')
        self.assertNotEqual(result.returncode,0)
        rows=json.loads(result.stdout)
        self.assertEqual([r['ready'] for r in rows],[True,False])
        result=cli('update','--id','two','--owner','qa','--work-ref',two['ref'],'--data','[{"remark":"A"},{"remark":"B"}]')
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertIn('B',cli('check','--all').stdout)
        self.assertEqual(len(cli('check','--id','one').stdout.strip().splitlines()),1)

    def test_scoped_gate_isolates_incomplete_episode(self):
        from stream_core.build_steps import build_series
        two=self.submit(item='two')
        log.finish(self.folder,'two','qa2',0,work_ref=two['ref'])
        built=[]
        def build(item, **options):
            log.require_ready(self.folder,item)
            built.append(item)
            return dict(action='built')
        table=build_series(self.folder,['one','two'],adapter=build)
        self.assertEqual(built,['two'])
        self.assertEqual(table['items']['one']['status'],'blocked')
        self.assertIn('remarks',table['items']['one']['reason'])

    def test_no_extra_gate_for_shorts(self):
        self.meta['format']='shorts'
        self.store('run.json',self.meta)
        self.store('timebase.json',dict(self.meta,units='original_seconds',audio_rate=48000,offset_to_original=0))
        self.verify()
        with self.assertRaises(ValueError):
            self.apply(dict(remark='not for shorts'))

    def test_supplied_map_must_match_reviewed_actions(self):
        log.finish(self.folder,self.id,'qa',0,work_ref=self.work['ref'])
        plan=read_json(Path(self.work['path']))
        plan['episodes'][0]['title']='Different'
        self.verify(plan=plan)
        plan['episodes'][0]['keep'][0]['out']=1.8
        with self.assertRaisesRegex(ValueError,'different edit'):
            self.verify(plan=plan)

    def test_new_note_during_final_check_prevents_selection(self):
        from stream_core.acceptance import freeze_acceptance
        work=m.lookup(self.folder,self.id,'work')
        def choose(stage,kind,file,role):
            state=dict(id=self.id,run_id='current',version=1,approved=['draft','final'],
                       status='ok',pending=[])
            d=freeze_acceptance(self.folder,self.id,state,{role:file})
            ref=m.register(self.folder,dict(path=file,kind=kind,decision=d,item=self.id,
                                            version=1,work_ref=work['ref']))
            return m.select(self.folder,self.id,stage,ref,owner='lead',expected=None)
        from stream_core.package import seal
        log.finish(self.folder,self.id,'qa',0,work_ref=self.work['ref'])
        choose('build','plan',Path(work['path']),'plan')
        movie=self.root/'one.mp4'
        movie.write_bytes(b'checked')
        seal(self.root,self.id,dict(movie=movie))
        self.apply(dict(remark='Missed hand gesture'))
        with self.assertRaisesRegex(ValueError,'Missed hand gesture'):
            choose('release','package',movie,'movie')
        self.assertIsNone(m.lookup(self.folder,self.id,'release'))

    def test_first_write_must_pin_the_reviewed_map(self):
        changed=self.submit(keep=[{'in':4,'out':5}])
        with self.assertRaisesRegex(ValueError,'work-ref'):
            log.finish(self.folder,self.id,'qa',0)
        with self.assertRaisesRegex(ValueError,'work-ref'):
            log.finish(self.folder,self.id,'qa',0,work_ref=self.work['ref'])
        with self.assertRaisesRegex(ValueError,'work-ref'):
            log.update(self.folder,self.id,'qa',[dict(remark='Stale')],work_ref=self.work['ref'])
        self.assertFalse(log.path_for(self.folder,self.id).exists())
        log.finish(self.folder,self.id,'qa',0,work_ref=changed['ref'])
        self.verify()

    def test_no_selection_shortcut_from_work_to_release_or_build(self):
        from stream_core.acceptance import freeze_acceptance
        from stream_core.package import seal
        movie=self.root/'one.mp4'
        movie.write_bytes(b'checked')
        seal(self.root,self.id,dict(movie=movie))
        state=dict(id=self.id,run_id='current',version=1,approved=['draft','final'],
                   status='ok',pending=[])
        for stage,kind,file,role in [('release','package',movie,'movie'),
                                     ('build','plan',Path(self.work['path']),'plan')]:
            decision=freeze_acceptance(self.folder,self.id,state,{role:file})
            ref=m.register(self.folder,dict(path=file,kind=kind,decision=decision,item=self.id,
                                            version=1,work_ref=self.work['ref']))
            with self.assertRaisesRegex(ValueError,'remarks'):
                m.select(self.folder,self.id,stage,ref,owner='lead',expected=None)
            self.assertIsNone(m.lookup(self.folder,self.id,stage))

    def test_title_changed_while_first_message_in_flight(self):
        changed=self.submit(title='Only metadata')
        log.finish(self.folder,self.id,'qa',0,work_ref=self.work['ref'])
        self.verify(work_ref=changed['ref'])

    def test_all_includes_assigned_episode_before_map(self):
        import io
        from contextlib import redirect_stdout
        from stream_core.remarks_cli import check
        log.finish(self.folder,self.id,'qa',0,work_ref=self.work['ref'])
        m.assign(self.folder,'pending','lead','editor_02',spans=[[10,20]])
        with redirect_stdout(io.StringIO()) as output, self.assertRaises(SystemExit):
            check(self.folder,None,True)
        rows={v['id']:v for v in json.loads(output.getvalue())}
        self.assertTrue(rows[self.id]['ready'])
        self.assertFalse(rows['pending']['ready'])

    def test_pure_conflict_keeps_file_and_revision_intact(self):
        self.apply(dict(remark='No lost edits'))
        path=log.path_for(self.folder,self.id)
        first=path.read_bytes()
        result=self.apply(dict(id=1,rev=0,status='fixed',decision='old'),who='ed')
        self.assertEqual(len(result['conflicts']),1)
        self.assertEqual(first,path.read_bytes())
