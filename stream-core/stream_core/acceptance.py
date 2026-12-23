"""Immutable decisions for a particular version, separate from ongoing work."""
from pathlib import Path
import re
from . import read_json,write_json
from .materials import digest,file_hash,register,safe_id
from .run import open_run
from .write_guard import exclusive


def root(run,item):
    return Path(run)/'review'/safe_id(item)/'decisions'


def _path(run,item,ref):
    if not isinstance(ref,str) or not re.fullmatch('[a-f0-9]{64}',ref):
        raise ValueError('Invalid decision reference')
    return root(run,item)/(ref+'.json')


def freeze_acceptance(run,item,state,refs):
    m=open_run(run)
    if (state.get('status')!='ok' or state.get('pending') or not state.get('approved')
            or state['id']!=item or state['run_id']!=m['run_id']):
        raise ValueError('Cannot freeze a pending or foreign decision')
    from .package import digest as checksum
    artifacts={}
    for role,value in refs.items():
        path=Path(value).resolve(strict=True)
        artifacts[role]=dict(path=str(path),sha256=checksum(path))
    if 'movie' in refs:
        from .package import receipt_path,package_stamp,_verified
        folder=Path(refs['movie']).resolve().parent
        if receipt_path(folder,item).is_file():
            state=dict(state,package_stamp=package_stamp(_verified(folder,item)))
    snapshot=dict(state=state,files=artifacts,source_id=m['source_id'])
    ref=digest(snapshot)
    dest=_path(run,item,ref)
    if not dest.is_file():
        write_json(dest,snapshot)
    return ref


def accepted(run,item,ref):
    p=_path(run,item,ref)
    snapshot=read_json(p)
    m=open_run(run)
    s=snapshot['state']
    if (digest(snapshot)!=ref or s['id']!=item or s['run_id']!=m['run_id']
            or m['source_id']!=snapshot['source_id']):
        raise ValueError('Foreign or changed decision')
    if p.with_suffix('.revoked').exists():
        return dict(s,status='revoked',revocation=read_json(p.with_suffix('.revoked')))
    from .package import digest as checksum
    stale=[key for key,info in snapshot['files'].items()
           if not Path(info['path']).is_file() or checksum(Path(info['path']))!=info['sha256']]
    return dict(s,artifacts=snapshot['files'],decision=ref,
                status='pending' if stale else s['status'],pending=stale)


def revoke(run,item,ref,*,reason):
    if not isinstance(reason,str) or not reason.strip():
        raise ValueError('Supply --reason to revoke an acceptance')
    path=_path(run,item,ref)
    with exclusive(run/'agent-inputs.lock'), exclusive(root(run,item)/'status.lock'):
        if not path.is_file():
            raise ValueError('Unknown acceptance')
        movie=read_json(path)['files'].get('movie')
        if movie:
            from .materials import inputs
            from .visual_checks import invalidate_dependents
            current=inputs(run)
            journal=current.get('materials',{})
            for k,v in journal.get('entries',{}).items():
                if (v['kind']=='technical' and v['item']==item
                        and (run/v['path']).resolve()==Path(movie['path']).resolve()):
                    journal.setdefault('withdrawn',{})[k]=ref
                    invalidate_dependents(run,journal,item,k)
            write_json(run/'agent-inputs.json',current)
            from .package import retire
            retire(Path(movie['path']).parent,item,ref)
        write_json(path.with_suffix('.revoked'),dict(decision=ref,reason=reason))


def store_decision(run,result):
    if result.get('pending') or result['status']!='ok':
        return result
    key=result['id']
    stage=result['approved'][-1]
    if stage not in ('final','draft'):
        return result
    if stage=='draft':
        from .recheck import edge_directory
        from .review import evidence_digest
        report=read_json(edge_directory(run,key,result['spans'],result['handles'])/'cuts-review.json')
        if evidence_digest(report)!=result['evidence']:
            raise ValueError('A newer check superseded this draft')
        if not report.get('plan'):
            return result
        files={'plan':report['plan']}
    else:
        files={'movie':result['movie']}
    from .materials import lookup
    work=lookup(run,key,'work') if stage=='draft' else None
    origin={}
    if work and Path(work['path'])==Path(files['plan']).resolve():
        origin=dict(work_ref=work['ref'],base_dir=work.get('base_dir'))
    ref=freeze_acceptance(run,key,result,files)
    material=register(run,dict(item=key,kind='package' if stage=='final' else 'plan',
                   path=next(iter(files.values())),decision=ref,version=result['version'],**origin))
    return dict(result,decision_ref=ref,material_ref=material)


METHODS={'frames','detail','video','audio_measurement','transcript','listen','sync_measurement','sync_review',
         'mute_check','project_structure','premiere_open'}


def record_check(run,item,ref,*,owner,method,scope,result,evidence,required):
    from .materials import entry_for,update,inputs
    entry=entry_for(run,ref)
    if entry['item']!=item or not owner or not scope or type(required)!=bool or method not in METHODS:
        raise ValueError('Invalid check or owner')
    if result not in ('pending','done','failed','unknown') or result=='done' and not evidence:
        raise ValueError('Supply evidence for this method')
    if isinstance(scope,dict) and scope.get('pass')=='independent':
        from .review_coverage import baseline,length,remaining
        if entry['kind']!='draft' or method not in ('frames','video') or not scope.get('frames'):
            raise ValueError('Independent review must identify a draft and frames')
        doc=baseline(run,item,ref)
        remaining(length(doc),scope['frames'])
        if owner in ('build',inputs(run)['materials'].get('editors',{}).get(item)):
            raise ValueError('Independent reviewer required')
    key=digest([owner,scope,method])
    def save(data,j):
        checks=j.setdefault('checks',{}).setdefault(ref,{})
        row=dict(item=item,ref=ref,version=entry.get('version'),owner=owner,method=method,scope=scope,
                 result=result,evidence=evidence,required=required or checks.get(key,{}).get('required',False))
        checks[key]=row
        from .visual_checks import VISUAL,invalidate_dependents
        if entry['kind'] in ('draft','technical') and result!='done' and (method in VISUAL or row['required']):
            invalidate_dependents(run,j,item,ref)
        selected=j['selected'].get(item,{}).get('release')
        if selected and row['required'] and result!='done':
            package=j['entries'][selected]
            snap=read_json(_path(run,item,package['decision']))['state']
            same_movie=(entry['kind']=='technical' and (run/package['path']).resolve()==Path(entry['path'])
                        and package['sha256']==entry['sha256'] and package['version']==entry.get('version'))
            if same_movie or ref in (selected,snap.get('technical_ref'),snap.get('draft_ref')):
                from .package import retire
                retire((run/package['path']).parent,item,package['decision'],'pending')
        return row
    return update(run,save)


def remaining_checks(run,item,ref):
    from .materials import entry_for,inputs
    if entry_for(run,ref)['item']!=item:
        raise ValueError('Wrong check item')
    return [v for v in inputs(run)['materials'].get('checks',{}).get(ref,{}).values()
            if v['required'] and v['result']!='done']


def checked_movie(run,item,movie,version):
    from .materials import inputs,entry_for
    j=inputs(run).get('materials',{})
    matches=[]
    for ref,entry in j.get('entries',{}).items():
        if (entry['item']==item and entry['kind']=='technical' and entry.get('version')==version
                and (run/entry['path']).resolve()==movie):
            matches.append(entry_for(run,ref,journal=j))
    if not matches:
        if j.get('technical',{}).get(item):
            raise ValueError('MP4 is not the verified export of this version')
        return {}
    from .build_steps import verify_files
    verify_files(movie.parent,item)
    for row in matches:
        require_visual(j,row['ref'])
        if remaining_checks(run,item,row['ref']):
            raise ValueError('Outstanding required checks for this export')
    return dict(technical_verified=True,technical_ref=matches[0]['ref'],
                methods=[v for row in matches for v in j.get('checks',{}).get(row['ref'],{}).values()])


def require_visual(journal,ref):
    rows=journal.get('checks',{}).get(ref,{}).values()
    if not any(r['result']=='done' and r['method'] in ('frames','video') and r.get('evidence')
               and (r['scope']=='all' or isinstance(r['scope'],dict) and r['scope'].get('full') is True)
               for r in rows):
        raise ValueError('Confirm complete visual coverage of the final MP4')
