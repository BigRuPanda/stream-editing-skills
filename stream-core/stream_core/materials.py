"""Per-run references. Registration never chooses a version for the editor."""
from pathlib import Path
import hashlib
import json
import re
from . import read_json,write_json
from .media_identity import file_identity
from .run import open_run
from .write_guard import exclusive

STAGES=('work','review','build','release')


def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,allow_nan=False,
                                     separators=(',',':'),default=str).encode()).hexdigest()


def safe_id(value):
    if not isinstance(value,str) or not re.fullmatch(r'[\w.-]+',value) or value in {'.','..'}:
        raise ValueError(f'Invalid item ID: {value}')
    return value


def inputs(run, meta=None):
    run=Path(run)
    meta=meta or open_run(run)
    path=run/'agent-inputs.json'
    data=read_json(path) if path.exists() else {'run_id':meta['run_id']}
    if data.get('run_id')!=meta['run_id'] or not isinstance(data.get('paths',{}),dict):
        raise ValueError('Agent inputs belong to another run or have invalid paths')
    return data


def update(run, change):
    run=Path(run)
    m=open_run(run)
    with exclusive(run/'agent-inputs.lock'):
        data=inputs(run,m)
        journal=data.setdefault('materials',{})
        for name in ('entries','selected'):
            journal.setdefault(name,{})
        result=change(data,journal)
        write_json(run/'agent-inputs.json',data)
    return result


def file_hash(path):
    from .package import digest as checksum
    return checksum(Path(path))


def locate(run, path):
    return (Path(run)/path).resolve(strict=True)


def register(run: Path, entry: dict) -> str:
    run=Path(run).resolve()
    m=open_run(run)
    row=dict(entry)
    if row.pop('run_id',m['run_id'])!=m['run_id']:
        raise ValueError('Different material run')
    item=row.setdefault('item','@run')
    if item!='@run':
        safe_id(item)
    safe_id(row['kind'])
    path=locate(run,row['path'])
    if path.is_dir() and row['kind']=='output':
        def record_output(data,journal):
            data.setdefault('paths',{})['output']=str(path)
            return digest([m['run_id'],item,str(path)])
        return update(run,record_output)
    if path.is_dir() and row['kind']=='bundle':
        path=(path/'timeline.json').resolve(strict=True)
    if path == run/'agent-inputs.json' or not path.is_file():
        raise ValueError('Material must be a finished file')
    before=file_identity(path)
    sha=file_hash(path)
    if row.get('sha256',sha)!=sha:
        raise ValueError('Unverified material hash')
    if path.suffix=='.json':
        doc=read_json(path)
        if isinstance(doc,dict):
            bound=doc.get('analysis_run_id') if row['kind']=='selection' else doc.get('run_id',m['run_id'])
            if bound!=m['run_id'] or doc.get('source_id',m['source_id'])!=m['source_id']:
                raise ValueError('Foreign material')
            if row['kind'] in ('plan','bundle'):
                from .material_select import check_editorial_fields
                items=doc.get('episodes',doc.get('clips',[doc]))
                check_editorial_fields(doc, *items)
                if not any(x.get('id',item)==item for x in items):
                    raise ValueError('Wrong episode in map')
    row.update(path=(path.relative_to(run) if path.is_relative_to(run) else path).as_posix(),sha256=sha)
    ref=digest([m['run_id'],row])
    def add(data,journal):
        if file_identity(path)!=before:
            raise ValueError('File changed during registration')
        journal['entries'][ref]=row
        key=row['kind']
        paths=data.setdefault('paths',{})
        if key=='bundle':
            journal.setdefault('bundles',{})[item]=ref
        if key in ('asr_windows','asr_rechecks','events','candidates','plan','selection','report'):
            old=paths.get(key,[])
            old=[old] if isinstance(old,str) else list(old or [])
            if row['path'] not in old:
                old.append(row['path'])
            paths[key]=old
        return ref
    return update(run,add)


def entry_for(run,ref,*,verify=True,journal=None):
    data=journal if journal is not None else inputs(run).get('materials',{})
    e=data.get('entries',{}).get(ref)
    if not e:
        raise ValueError(f'Unknown material {ref}')
    path=locate(run,e['path'])
    if verify and file_hash(path)!=e['sha256']:
        raise ValueError(f'Material changed: {path}')
    return dict(e,ref=ref,path=str(path))


def lookup(run: Path,item: str,stage: str) -> dict | None:
    journal=inputs(run).get('materials',{})
    ref=journal.get('selected',{}).get(item,{}).get(stage)
    return entry_for(run,ref,journal=journal) if ref else None


def select(run: Path,item: str,stage: str,ref: str,*,owner: str,expected: str | None,_submitting=False) -> dict:
    item=safe_id(item)
    m=open_run(run)
    if stage not in STAGES:
        raise ValueError('Unknown stage')
    row=entry_for(run,ref)
    if row['item']!=item:
        raise ValueError('Selected material belongs to another episode')
    journal=inputs(run).get('materials',{})
    if not owner:
        raise ValueError('Specify the decision owner')
    if owner!=m.get('owner','lead') and (stage not in ('work','review') or
                                         journal.get('editors',{}).get(item)!=owner):
        raise ValueError('Not the assigned decision owner')
    if stage in ('release','build'):
        if not row.get('decision'):
            raise ValueError('Selection needs an accepted version')
        from .acceptance import accepted
        decision=accepted(run,item,row['decision'])
        role='movie' if stage=='release' else 'plan'
        artifact=decision.get('artifacts',{}).get(role,{})
        if (decision['status']!='ok' or decision['version']!=row.get('version') or
                artifact.get('sha256')!=row['sha256'] or artifact.get('path')!=row['path']
                or ('final' if stage=='release' else 'draft') not in decision['approved']):
            raise ValueError('Not accepted for this stage')
    elif stage=='review' and row['kind']!='draft':
        raise ValueError('Choose a bound draft for review')
    elif stage=='work' and row['kind']!='plan':
        raise ValueError('Select a working plan')
    path=Path(row['path'])
    marker=file_identity(path)
    def choose(data,j):
        selected=j['selected'].setdefault(item,{})
        current=selected.get(stage)
        if current not in (ref,expected):
            return dict(status='conflict',ref=current)
        if file_identity(path)!=marker:
            raise ValueError('Stale choice')
        if stage=='review' and selected.get('work')!=row.get('work_ref'):
            raise ValueError('Draft belongs to another working map')
        if stage=='work':
            from .plan_versions import authorize,scene_version
            authorize(m,j,item,owner)
            if row.get('submitted') and row['version']!=scene_version(run,item):
                raise ValueError('Scene changed during submission')
            if current!=ref and selected.get('review'):
                j.setdefault('prior_reviews',{})[item]=selected.pop('review')
        if stage in ('release','build'):
            current_decision=accepted(run,item,row['decision'])
            if current_decision['status']!='ok':
                raise ValueError('Decision changed during selection')
        if stage=='build' and row.get('work_ref') and selected.get('work')!=row['work_ref']:
            raise ValueError('Work changed before build selection')
        if stage=='release' and decision.get('technical_ref'):
            from .acceptance import require_visual
            require_visual(j,decision['technical_ref'])
            origin=j['entries'][decision['technical_ref']]
            if (j.get('technical',{}).get(item)!=decision['technical_ref'] or
                    origin.get('plan')!=selected.get('build')) and selected.get('release')!=ref:
                raise ValueError('Selected technical result changed')
        if stage=='release':
            from .package import bind_acceptance,retire
            from .acceptance import remaining_checks
            refs=[ref,decision.get('technical_ref'),decision.get('draft_ref')]
            refs.extend(k for k,e in j['entries'].items() if e['kind']=='technical' and e['item']==item
                        and e['version']==row['version'] and e['path']==j['entries'][ref]['path'])
            if any(remaining_checks(run,item,k) for k in set(refs) if k):
                raise ValueError('Required checks pending')
            technical=j['entries'].get(decision.get('technical_ref'),{})
            plan=j['entries'].get(technical.get('plan'),{})
            if plan.get('work_ref'):
                j.setdefault('release_work',{})[ref]=plan['work_ref']
            decision['methods']=[v for k in set(refs) if k for v in j.get('checks',{}).get(k,{}).values()]
            bind_acceptance(path.parent,item,dict(id=item,run_id=m['run_id'],version=row['version'],
                            decision=row['decision']),decision)
            if current and current!=ref:
                prior=j['entries'][current]
                retire((run/prior['path']).parent,item,prior['decision'],'superseded')
        selected[stage]=ref
        return dict(status='selected',ref=ref)
    if stage=='work':
        # The audit marker is published under the same lock as work changes.
        from .roles import locked
        from contextlib import nullcontext
        guard=nullcontext() if _submitting else exclusive(run/('.submit-'+item+'.lock'))
        with guard, locked(run):
            result=update(run,choose)
    elif (stage in ('release','build') and m['format']=='highlights'
          and (journal.get('selected',{}).get(item,{}).get('work')
               or journal.get('selected',{}).get(item,{}).get('build'))
          and journal['selected'][item].get(stage)!=ref):
        from .remarks import selection_guard
        with selection_guard(run,item,stage,row):
            result=update(run,choose)
    else:
        result=update(run,choose)
    if stage=='work' and result['status']=='selected' and m['format']=='highlights':
        from .cover_checks import refresh_cover
        result['cover']=refresh_cover(run,item,ref)
    return result


def assign(run,item,owner,editor,*,spans=None):
    from .source_review import normalize_spans
    meta=open_run(run)
    if meta['owner']!=owner:
        raise ValueError('Lead only')
    def change(data,j):
        j.setdefault('editors',{})[safe_id(item)]=safe_id(editor)
        result={'item':item,'editor':editor}
        if spans is not None:
            result['spans']=normalize_spans(spans,meta['duration'])
            j.setdefault('visual',{}).setdefault('assignments',{})[item]=result['spans']
        return result
    return update(run,change)


def configure(commands):
    p=commands.add_parser('materials',help='Inspect, register or explicitly choose current-run files')
    p.add_argument('action',nargs='?',choices=('list','register','select','assign','revoke','seen','coverage'),default='list')
    p.add_argument('--run',type=Path,required=True)
    p.add_argument('--id',action='append')
    p.add_argument('--stage',choices=STAGES)
    for k in ('kind','ref','owner','editor','expected','reason'):
        p.add_argument('--'+k)
    from .source_review import PURPOSES, AREAS
    p.add_argument('--purpose',choices=PURPOSES)
    p.add_argument('--area',choices=AREAS)
    p.add_argument('--camera',help='Stable webcam ID for seen/coverage --area webcam')
    p.add_argument('--pages')
    p.add_argument('--other-id')
    p.add_argument('--panel',type=int)
    p.add_argument('--manual',action='store_true')
    p.add_argument('--hz',type=float)
    p.add_argument('--cell',type=int,nargs=2)
    p.add_argument('--span',type=float,nargs=2,action='append',metavar=('IN','OUT'))
    p.add_argument('--path',type=Path)
    p.add_argument('--version',type=int)
    p.add_argument('--view',choices=('normal','blind'),default='normal')
    p.add_argument('--json',action='store_true')
    p.add_argument('--no-wait',action='store_true')


def command(args):
    run=args.run.resolve()
    if args.action in ('seen','coverage'):
        from .source_review import command as visual_command
        return visual_command(run,args)
    if args.action=='list':
        from .material_select import display
        return display(run,args)
    if not args.id and args.action=='register' and args.kind in ('selection','output','report'):
        args.id=['@run']
    if len(args.id or [])!=1 or args.view!='normal':
        raise ValueError('Supply one --id for this action')
    item=args.id[0]
    if args.action=='register':
        if not args.path or not args.kind:
            raise ValueError('Supply --path and --kind')
        if args.stage:
            if args.stage!='work' or args.kind!='plan':
                raise ValueError('Combined registration requires --kind plan --stage work')
            from .plan_versions import submit_plan
            result=submit_plan(run,item,args.path,owner=args.owner,expected=args.expected)
            if result['status']=='conflict':
                raise ValueError(f"Different current map: {result['ref']}")
        else:
            result={'ref':register(run,dict(item=item,path=args.path.resolve(),kind=args.kind,version=args.version))}
    elif args.action=='assign':
        result=assign(run,item,args.owner,args.editor,spans=getattr(args,'span',None))
    elif args.action=='revoke':
        from .acceptance import revoke
        if args.owner!=open_run(run)['owner']:
            raise ValueError('Lead only')
        revoke(run,item,args.ref,reason=args.reason)
        result={'status':'revoked'}
    else:
        result=select(run,item,args.stage,args.ref,owner=args.owner,expected=args.expected)
    return json.dumps(result,ensure_ascii=False)


def select_review_if_current(run,item,ref,*,work_ref,expected_review,owner):
    """Compare work and review in the same journal transaction as the selection."""
    from .plan_versions import authorize,scene_version
    from .recheck import current_review
    from .draft_changes import folder
    from .media_identity import file_identity
    from .roles import locked
    meta=open_run(run)
    row=entry_for(run,ref)
    if row['item']!=item or row['kind']!='draft' or row.get('work_ref')!=work_ref:
        raise ValueError('Wrong draft owner or base')
    root=folder(run,item)/str(row['version'])/row['attempt']
    proof_path=root/'proof.json'
    tracked={p:file_identity(p) for p in (proof_path,root/'source-cuts.tsv',Path(row['path']),
             *(Path(run)/p for p in row['tables'].values()))}
    if not any(p.get('ref')==ref for p in read_json(proof_path)['proofs']):
        raise ValueError('Draft proof missing')
    if work_ref:
        work=entry_for(run,work_ref)
        tracked[Path(work['path'])]=file_identity(Path(work['path']))
    def publish(data,journal):
        authorize(meta,journal,item,owner)
        stages=journal['selected'].setdefault(item,{})
        if (stages.get('work')!=work_ref or stages.get('review') not in (expected_review,ref)
                or scene_version(run,item)!=row['version']
                or read_json(current_review(run,item))!=dict(status='complete',digest=row['report_digest'])):
            return False
        if any(file_identity(p)!=stamp for p,stamp in tracked.items()):
            raise ValueError('Draft changed during handoff')
        stages['review']=ref
        return True
    with locked(run):
        return update(run,publish)
