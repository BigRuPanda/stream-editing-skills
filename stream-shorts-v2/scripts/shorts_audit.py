"""One entry point over the existing three independent Shorts checks."""
import argparse
from contextlib import ExitStack
import json
from pathlib import Path
from threading import RLock
from uuid import uuid4

import caption_audit
from stream_core import write_json
from stream_core.batch import ITEM_ERRORS, add_jobs, progress, raise_blocked, run_items
from stream_core.batch_cache import batch_scope, cached_json
from stream_core.batch_inputs import add_selection, from_args, identify_plan, named
from stream_core.run import open_run, check_input


CHECKS = ('cuts','pauses','captions')


def configure_audit(sub):
    p=sub.add_parser('audit',help='Check joins, pauses and captions for selected clips')
    from stream_core.workflow import submit_options
    submit_options(p)
    add_selection(p)
    add_jobs(p,4)
    for name in ('run','events','out'):
        p.add_argument('--'+name,type=Path)
    p.add_argument('--source',required=True,type=Path)
    p.add_argument('--plan',action='append',type=Path)
    p.add_argument('--asr',action='append',type=Path,required=True)
    p.add_argument('--only',choices=CHECKS,nargs='+')
    p.add_argument('--audio-track',type=int)
    p.add_argument('--recheck-device',choices=['cpu','cuda'],default='cuda')
    p.add_argument('--force-cuts',action='store_true')
    p.add_argument('--no-wait',action='store_true')


def _summarize(name, data):
    if name=='cuts':
        rows=[r for r in data['checks'] if r['status']=='review']
        times=[[r['source_out'],r['source_in']] for r in rows]
    else:
        rows=data if name=='pauses' else [r for result in data.values() for r in result]
        times=[[r['in'],r['out']] for r in rows]
    return dict(status='review' if rows else 'ok',count=len(rows),times=times)


def audit_plan(args, runtime, *, checks:tuple[str,...], force_cuts=False) -> dict:
    recipe=cached_json(args.plan)
    results={}
    for name in dict.fromkeys(checks):
        if name=='captions' and 'captions' not in recipe:
            results[name]=dict(status='missing',count=None,times=[],path=None,
                               reason='Missing captions')
            continue
        try:
            if name=='cuts':
                if args.run and 'id' not in recipe:
                    raise ValueError('Provide a clip ID with --run')
                args.force_cuts=force_cuts
                data=caption_audit.audit_cuts(args,runtime,emit=False,session=getattr(args,'session',None))
            elif name=='pauses':
                data=caption_audit.audit_pauses(args,emit=False)
            else:
                data=caption_audit.audit(args,emit=False)
            row=_summarize(name,data)
            path=args.out/(name+'.json') if args.out else None
            if path:
                write_json(path,data)
            row['path']=str(path) if path else None
            if not path or args.verbose:
                row['data']=data
            results[name]=row
        except ITEM_ERRORS as exc:
            from stream_core.diagnostics import failure
            results[name]=dict(status='blocked',reason=failure(exc,name),count=None,times=[],path=None)
    return results


def run_audit(args, runtime_type):
    checks=tuple(args.only or CHECKS)
    if args.force_cuts and 'cuts' not in checks:
        raise ValueError('--force-cuts requires cuts')
    m=open_run(args.run) if args.run else None
    if args.audio_track is None:
        args.audio_track=m['analysis_track'] if m else 0
    if m:
        check_input(m,args.source,args.audio_track)
        if not args.runtime_config:
            args.runtime_config=Path(m['config'])
    with ExitStack() as stack:
        stack.enter_context(batch_scope(m['run_id'] if m else str(args.source)))
        if m:
            from stream_core.agent_context import _documents, _inputs
            list(_documents(args.run,m,_inputs(args.run,m),dict(asr=[p.resolve() for p in args.asr]),'asr'))
        rows,errors=from_args(args,args.plan,identify_plan)
        paths=named(rows)
        runtime=runtime_type(args.runtime_config) if 'cuts' in checks else None
        if m and 'cuts' in checks:
            from stream_core.onnx_speech import GigaAMSession
            args.session=stack.enter_context(GigaAMSession(Path(m['config']),args.recheck_device))
            args.session.repeat_lock=RLock()
        out=args.out or (args.run/'audits'/uuid4().hex if args.run else None)
        if out:
            out.mkdir(parents=True,exist_ok=False)
        collected={}
        locks={key:RLock() for key,_,_ in rows}
        def process(label):
            opts=argparse.Namespace(**vars(args))
            opts.plan=paths[label]
            opts.out=out/label if out else None
            key=label.split('@')[0]
            with locks[key]:
                if cached_json(opts.plan).get('id','draft')!=key:
                    raise ValueError('Plan ID changed')
                result=audit_plan(opts,runtime,checks=checks,force_cuts=args.force_cuts)
            collected[label]=result
            bad=[part['reason'] for part in result.values() if part['status']=='blocked']
            if bad:
                raise ValueError(' / '.join(bad))
            return dict(summary=' '.join(f"{n}={r['status']} {r['times'][:3]}" for n,r in result.items()) + (f' {opts.out}' if out else ''),
                        path=opts.out,checks=list(result))
        run_items(list(paths),process,jobs=args.jobs,errors=errors,on_done=progress(len(paths),verbose=getattr(args,'verbose',False)))
        summary={k:collected[k] for k in paths if k in collected}
        if out:
            write_json(out/'index.json',dict(items=summary,errors=errors))
        if not getattr(args,'submit',None):
            print(json.dumps(summary,ensure_ascii=False,allow_nan=False))
        raise_blocked(errors)
        return summary


def submitted_audit(args,runtime_type):
    from stream_core.workflow import prepare_review
    from stream_core import read_json
    if not args.run or not args.owner or len(args.ids or [])!=1 or args.plan or args.folder:
        raise ValueError('Supply --run --owner --id --submit without --plan/--folder')
    if open_run(args.run)['format']!='shorts' or args.only and 'cuts' not in args.only:
        raise ValueError('Submit a Shorts map with a cuts audit')
    item=args.ids[0]
    def adapter(work):
        args.plan=[Path(work['path'])]
        summary=run_audit(args,runtime_type)
        cuts=summary[item]['cuts']
        doc=read_json(Path(cuts['path'])) if cuts.get('path') else cuts['data']
        return dict(action='audited',attempt=doc['attempt'],pending=cuts['times'],checks=summary)
    result=prepare_review(args.run,item,args.submit,owner=args.owner,expected=args.expected,
                     roles=read_json(args.roles) if args.roles else None,adapter=adapter)
    print(json.dumps(result,ensure_ascii=False))
    return result
