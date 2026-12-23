"""Stage-aware input selection. Names and modification times never grant approval."""
import json
from pathlib import Path
from . import read_json
from . import materials as m
from .acceptance import accepted
from .json_diff import diff_rows


def check_editorial_fields(*records):
    """Reject obsolete editorial inputs without touching technical check flags."""
    for record in records:
        if not isinstance(record,dict):
            raise ValueError("Expected an object for the edit or decision")
        invalid = {"required", "required_decisions"}.intersection(record)
        if invalid:
            raise ValueError("Unsupported editorial fields: " + ", ".join(sorted(invalid)))


def item_in(plan,item):
    items=plan.get('episodes',plan.get('clips',[plan]))
    found=[x for x in items if x.get('id')==item]
    if len(found)!=1:
        raise ValueError(f'{item}: supply one matching map')
    check_editorial_fields(plan, found[0])
    return found[0]


def dependency(doc,base):
    if isinstance(doc,list):
        return [dependency(x,base) for x in doc]
    if not isinstance(doc,dict):
        return doc
    result={}
    for k,v in doc.items():
        if isinstance(v,str) and k in ('file','path','asset','font','media_file','image'):
            file=(base/v).resolve()
            result[k]=dict(path=str(file),sha256=m.file_hash(file) if file.is_file() else None)
        else:
            result[k]=dependency(v,base)
    return result


def view_of(path,item,purpose,*,base=None):
    path=Path(path)
    base=Path(base or path.parent)
    data=read_json(path)
    entry=item_in(data,item)
    if purpose in ('picture','sound','draft'):
        from .edit_dependencies import projection
        return projection(data,item,purpose,base)
    return dependency(dict(scene=entry,shared={k:v for k,v in data.items()
                              if k not in ('episodes','clips') and data is not entry}),base)


def equivalent(a,b,item,purpose):
    return view_of(a,item,purpose)==view_of(b,item,purpose)


def checked(run,row,stage):
    if stage in ('release','build'):
        state=accepted(run,row['item'],row.get('decision'))
        if stage=='release' and m.inputs(run)['materials']['selected'].get(row['item'],{}).get(stage)==row['ref']:
            from .package import require_selected
            release=require_selected(Path(row['path']).parent,row['item'])
            if release['decision']!=row['decision']:
                raise ValueError('Stale release decision')
        role='movie' if stage=='release' else 'plan'
        artifact=state.get('artifacts',{}).get(role,{})
        if (state['status']!='ok' or artifact.get('sha256')!=row['sha256']
                or artifact.get('path')!=row['path'] or row.get('version')!=state['version']
                or ('final' if stage=='release' else 'draft') not in state['approved']):
            raise ValueError('This material has no current acceptance for the stage')
    return {**row,'status':'ready','action':'found','conflicts':[]}


def resolve(run,item,stage,kind,*,explicit=None,purpose=None):
    j=m.inputs(run).get('materials',{})
    selected=j.get('selected',{}).get(item,{}).get(stage)
    entries=j.get('entries',{})
    if explicit and stage not in ('release','build'):
        path=m.locate(run,explicit)
        if kind=='plan':
            data=read_json(path)
            item_in(data,item)
            if data.get('run_id',m.open_run(run)['run_id'])!=m.open_run(run)['run_id']:
                raise ValueError('Foreign plan')
        return dict(status='ready',action='explicit',path=str(path),ref=None,conflicts=[])
    if selected and not explicit:
        row=m.entry_for(run,selected,journal=j)
        if row['kind']==kind:
            return checked(run,row,stage)
    matches=[]
    for ref,info in entries.items():
        if info['item']!=item or info['kind']!=kind:
            continue
        if stage in ('release','build') and not info.get('decision'):
            continue
        if explicit and (Path(run)/info['path']).resolve()!=m.locate(run,explicit):
            continue
        try:
            row=checked(run,m.entry_for(run,ref,journal=j),stage)
        except (ValueError,OSError):
            continue
        matches.append(row)
    if stage in ('build','release') and not explicit:
        return dict(status='pending',action='select',conflicts=matches,ref=None,path=None)
    if not matches:
        return dict(status='missing',action='register',conflicts=[],ref=None,path=None)
    if len(matches)==1:
        return matches[0]
    changes=[]
    if kind=='plan':
        left=view_of(matches[0]['path'],item,purpose,base=matches[0].get('base_dir'))
        for row in matches[1:]:
            right=view_of(row['path'],item,purpose,base=row.get('base_dir'))
            diffs=diff_rows(left,right)
            if diffs:
                changes.append({'ref':row['ref'],'diff':diffs[:5],'total':len(diffs)})
        if not changes and stage not in ('release','build'):
            return dict(matches[0],action='equivalent',equivalents=len(matches))
    return dict(status='conflict',ref=None,path=None,action='select',
                conflicts=[{k:e.get(k) for k in ('ref','path','version')} for e in matches],changes=changes)


def describe(run,ids=None,*,view='normal',verbose=False,stage=None,version=None,ref=None):
    wanted_stage,wanted_ref=stage,ref
    def matches(key,e):
        return ((wanted_ref is None or key==wanted_ref)
                and (version is None or e.get('version')==version))
    data=m.inputs(run)
    journal=data.get('materials',{})
    selected=journal.get('selected',{})
    if view=='blind':
        if not ids:
            raise ValueError('Specify the assigned --id')
        result=[]
        for item in ids:
            try:
                ref=selected[item]['review']
                row=m.entry_for(run,ref,journal=journal)
                if (wanted_stage not in (None,'review') or not matches(ref,row)
                        or row['kind']!='draft' or row['item']!=item
                        or row.get('work_ref') and row['work_ref']!=selected[item].get('work')):
                    raise ValueError()
                from .draft_frames import neutral_payload
                result.append(neutral_payload(run,row))
            except (OSError,ValueError,TypeError,KeyError):
                result.append(dict(id=item,status='unavailable'))
        return result
    entries=journal.get('entries',{})
    items=ids or sorted({e['item'] for e in entries.values()} | set(selected))
    rows=[]
    for item in items:
        row=dict(id=item,stages={},materials=[])
        stages=selected.get(item,{})
        def included(key):
            return ((not wanted_stage or stages.get(wanted_stage)==key)
                    and matches(key,entries.get(key,{})))
        row['checks']=[v for ref,values in journal.get('checks',{}).items() if included(ref)
                       for v in values.values() if v['item']==item]
        if (ref:=journal.get('technical',{}).get(item)) and included(ref):
            row['technical_ref']=ref
            try:
                entry=m.entry_for(run,ref,journal=journal)
                from .build_steps import verify_files
                verify_files(Path(entry['path']).parent,item)
                row['technical_verified']=True
            except (OSError,ValueError,TypeError,KeyError):
                row['technical_verified']=False
        for stage,ref in stages.items():
            if (wanted_stage and stage!=wanted_stage) or not included(ref):
                continue
            try:
                value=checked(run,m.entry_for(run,ref,journal=journal),stage)
                row['stages'][stage]=value if verbose else {k:value.get(k) for k in ('version','ref','status','path')}
            except (ValueError,OSError) as exc:
                row['stages'][stage]=dict(status='pending',reason=str(exc))
        for ref,e in entries.items():
            if e['kind']=='source_pages' and not (verbose or wanted_ref):
                continue
            if e['item']==item and included(ref):
                row['materials'].append(dict(e,ref=ref,selected=ref in stages.values()) if verbose or wanted_ref else
                    {k:v for k,v in dict(e,ref=ref).items() if k in ('kind','ref','version','decision','path','attempt','work_ref')})
        if not row['materials'] and (wanted_ref or wanted_stage or version is not None):
            row['status']='unavailable'
        if not stages.get('work') and not wanted_stage and not wanted_ref and version is None:
            candidates=[e for e in row['materials'] if e['kind']=='plan']
            if len(candidates)>1:
                result=resolve(run,item,'work','plan')
                if result['status']=='conflict':
                    row.update(status='conflict',changes=result['changes'])
        if item in journal.get('covers',{}) and not (wanted_stage or wanted_ref or version):
            row['cover']=journal['covers'][item]
        if item=='@run':
            row['analysis']=journal.get('analysis',{})
            row['device']=journal.get('device',{})
        row['final']=row['stages'].get('release',{}).get('status')=='ready'
        rows.append(row)
    return rows


def display(run,args):
    try:
        rows=describe(run,args.id,view=args.view,verbose=args.verbose,
                      stage=getattr(args,'stage',None),version=getattr(args,'version',None),ref=getattr(args,'ref',None))
    except Exception:
        if args.view!='blind' or not args.id:
            raise
        rows=[dict(id=i,status='unavailable') for i in args.id]
    if args.json or args.verbose or args.view=='blind':
        return json.dumps(rows,ensure_ascii=False)
    lines=[]
    for row in rows:
        states=' · '.join(f"{k} v{v.get('version','?')} {v['status']}" for k,v in row['stages'].items())
        summary=states or row.get('status','no selection')
        if row.get('changes'):
            summary+=' '+json.dumps(row['changes'],ensure_ascii=False)
        if getattr(args,'ref',None) and row['materials']:
            summary+=' '+row['materials'][0]['path']
        lines.append(f"{row['id']} · {summary} · files {len(row['materials'])}")
    return '\n'.join(lines)
