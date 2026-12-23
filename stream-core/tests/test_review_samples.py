from fractions import Fraction
from unittest.mock import patch
from media_fixture import MediaFixture
from test_draft_changes import setup_review, edit, apply_changes, read_json, write_json, record_review
import review_samples as samples


class Samples(MediaFixture):
    def test_two_edits(self):
        req=dict(version=2,edges=[dict(id=1,before=.3,after=.5),dict(id=2,before=.5,after=.2)])
        cuts=[(0,2),(3,4),(5,8)]
        out=samples.windows(dict(version=2,pending=[1,2]),req,cuts,Fraction(30))
        self.assertEqual([(x['start'],x['end']) for x in out],[(51,75),(75,96)])
        self.assertEqual([x['bounds'] for x in out],[[60,90],[120,150]])
        with self.assertRaises(ValueError):
            samples.windows(dict(version=3),req,cuts,Fraction(30))

    def test_binding(self):
        args,tools,scene=setup_review(self)
        draft=edit.review_draft(args,tools)
        from stream_core.acceptance import record_check
        from stream_core.draft_frames import bound
        count=bound(args.run,draft['draft_ref'])['intervals'][-1][1]
        record_check(args.run,'part',draft['draft_ref'],owner='review',method='frames',
                     scope={'pass':'independent','frames':[[0,count]]},result='done',required=True,evidence='fixture')
        self.assertEqual(record_review(args.run,scene,'draft')['status'],'ok')
        spans=[{'in':0,'out':2},{'in':3,'out':4},{'in':5,'out':8}]
        scene.update(spans=spans,version=2)
        m=read_json(args.run/'run.json')
        proposal={k:m[k] for k in ('run_id','source_id','audio_track')}
        apply_changes(args.run,dict(proposal,base_version=1,scene_ids=[],changes=[],scenes=[scene]),owner='lead')
        args.plan=args.run/'revision.json'
        write_json(args.plan,dict(episodes=[dict(id='part',keep=[dict(row,kind='talk') for row in spans])]))
        from stream_core import materials
        from stream_core.source_review import record_seen
        old=materials.lookup(args.run,'part','work')['ref']
        ref=materials.register(args.run,dict(kind='plan',item='part',path=args.plan,parent_ref=old))
        materials.select(args.run,'part','work',ref,owner='lead',expected=old)
        record_seen(args.run,item='part',owner='review',purpose='independent',area='main',
                    evidence=dict(manual=True,span=[[2,3],[4,5]],hz=2,cell=[320,180]))
        with patch('stream_core.recheck.repeat',return_value=[]):
            edit.audit_draft(args,tools)
        changes=read_json(next((args.run/'review/part/2').rglob('changes.json')))
        self.assertFalse(changes['requires_full'])
        args.folder=self.root/'samples'
        args.windows=self.root/'windows.json'
        ids=changes['pending']
        write_json(args.windows,dict(version=2,edges=[dict(id=i,before=.25,after=.25) for i in ids]))
        edit.review_samples(args,tools)
        text=(args.folder/'samples.tsv').read_text(encoding="utf-8")
        self.assertEqual(text.count('separator'),len(ids)-1)
        with self.assertRaisesRegex(ValueError,'Unreviewed'):
            record_review(args.run,scene,'draft')
        scene['decisions']=[dict(edge=i,decision='ok',evidence='checked') for i in ids]
        self.assertEqual(record_review(args.run,scene,'draft')['status'],'ok')
        from stream_core.review_coverage import baseline
        base=baseline(args.run,'part',draft['draft_ref'],local=True)
        self.assertEqual(base['cuts'],changes['cuts'])
        self.assertEqual(base['decisions'],scene['decisions'])
        # Two caption-only edits after an accepted local change must keep the original pass.
        sample_table=args.folder/'samples.tsv'
        args.auto_folder=args.quiet=True
        args.submit=True
        from stream_core.plan_versions import submit_plan
        previous=ref
        for revision in ('title','another'):
            payload=read_json(args.plan)
            payload['episodes'][0]['title']=revision
            path=args.run/f'{revision}.json'
            write_json(path,payload)
            selected=submit_plan(args.run,'part',path,owner='lead',expected=previous)
            previous=selected['ref']
            args.plan=type(path)(selected['path'])
            with patch('stream_core.recheck.repeat',return_value=[]):
                local=edit.review_draft(args,tools)
            self.assertEqual(local['action'],'local_ready')
            self.assertFalse(local['pending'])
            scene['decisions']=['metadata checked']
            self.assertEqual(record_review(args.run,scene,'draft')['status'],'ok')
        sample_table.write_text('tampered')
        self.assertNotEqual(baseline(args.run,'part',draft['draft_ref'],local=True)['cuts'],changes['cuts'])
        with self.assertRaisesRegex(ValueError,'changed'):
            record_review(args.run,scene,'draft')

    def test_partial_fades(self):
        spans=[{'at':48000,'in':75000,'out':123000,'fade_in':4800,'fade_out':4800}]
        start,end=samples.render_bounds(31,59,Fraction(30),90,spans)
        self.assertEqual((start,end),(30,60))
        self.assertEqual(list(samples._slice(spans,48000,96000))[0]['fade_in'],4800)

    def test_virtual_window_across_cut(self):
        from stream_core import draft_frames,materials
        from types import SimpleNamespace
        args,tools,scene=setup_review(self)
        scene.update(spans=[{'in':0,'out':2},{'in':5,'out':8}],version=2)
        m=read_json(args.run/'run.json')
        proposal={k:m[k] for k in ('run_id','source_id','audio_track')}
        apply_changes(args.run,dict(proposal,base_version=1,scene_ids=[],changes=[],scenes=[scene]),owner='lead')
        args.plan=args.run/'test-edit.json'
        write_json(args.plan,dict(episodes=[dict(id='part',keep=[dict(r,kind='talk') for r in scene['spans']])]))
        old=materials.lookup(args.run,'part','work')['ref']
        ref=materials.register(args.run,dict(kind='plan',item='part',path=args.plan,parent_ref=old))
        materials.select(args.run,'part','work',ref,owner='lead',expected=old)
        args.quiet=True
        with patch('stream_core.recheck.repeat',return_value=[]),patch.object(
                edit,'draft_profile',return_value=dict(width=128,height=72,fps='30')):
            virtual=edit.review_draft(args,tools)
        self.assertFalse(list(args.run.rglob('draft.mp4')))
        ref=virtual['draft_ref']
        opts=SimpleNamespace(command='sheets',plan=args.run/'views.json',media=None,stream=None,
                             draft_ref=ref,detail_source=None,jobs=1,out=self.root/'views')
        write_json(opts.plan,dict(windows=[{'in':1.9,'out':2.1,'hz':10,'required':True}]))
        data=read_json(draft_frames.command(opts,args.run))
        self.assertEqual([x['actual'] for x in data['frames']],[1.9,2.0])
        target=self.root/'sound'
        import subprocess,sys
        result=subprocess.run([sys.executable,'-B',edit.__file__,'review-window','--run',str(args.run),
            '--draft-ref',ref,'--window','1.5','2.5','--out',str(target)],capture_output=True,encoding='utf-8')
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertNotIn(args.source.name,result.stdout+result.stderr)
        self.assertTrue((target/'windows.json').is_file())
        probe=tools.probe(target/'001.mp4')
        video,audio=probe['streams']
        self.assertEqual((int(video['nb_frames']),audio['codec_type'],video['width']),(30,'audio',128))
        self.assertAlmostEqual(float(audio['duration']),1,delta=.05)
