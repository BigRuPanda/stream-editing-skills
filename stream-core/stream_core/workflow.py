"""Short CLI routes. Decisions are supplied by the editor or the lead."""
from fractions import Fraction
from pathlib import Path
import json

from . import materials as m, read_json
from .material_select import item_in
from .plan_versions import submit_plan, authorize, snapshot
from .run import open_run
from .write_guard import exclusive


def submit_options(parser):
    parser.add_argument('--submit',type=Path)
    parser.add_argument('--owner')
    parser.add_argument('--expected')
    parser.add_argument('--roles',type=Path)
    parser.add_argument('--json',action='store_true')


def _map(run,item,plan,expected,meta):
    data=read_json(plan)
    base=plan.parent
    if data.get('run_id',meta['run_id'])!=meta['run_id']:
        raise ValueError('Foreign submission')
    if meta['format']=='highlights' and 'episodes' not in data:
        if not expected or data.get('id')!=item:
            raise ValueError('Single episode edit requires --expected for the complete map')
        prior=m.entry_for(run,expected)
        if prior['item']!=item or prior['kind']!='plan':
            raise ValueError('Wrong episode base')
        master=read_json(Path(prior['path']))
        base=Path(prior.get('base_dir') or Path(prior['path']).parent)
        item_in(master,item)
        data=dict(master,episodes=[data if e['id']==item else e for e in master['episodes']])
        plan,_=snapshot(run,item,json.dumps(data,ensure_ascii=False,allow_nan=False).encode(),base)
    return data,plan,base


def _scene(run,item,meta,owner,roles,episode):
    from .roles import load_card,apply_changes
    from .review import digest
    fps=Fraction(meta['fps'])
    intervals=episode['keep' if meta['format']=='highlights' else 'cuts']
    spans=[{k:float(round(Fraction(str(row[k]))*fps)/fps) for k in ('in','out')} for row in intervals]
    if not spans:
        raise ValueError('Empty scene')
    digest([(s['in'],s['out']) for s in spans])
    card=load_card(run,meta)
    current=card['scenes'].get(item,{})
    if roles is None:
        if current.get('spans')==spans:
            return
        if owner!=meta['owner']:
            raise ValueError('Ask lead to register revised scene intervals')
        roles=dict(run_id=meta['run_id'],source_id=meta['source_id'],audio_track=meta['audio_track'],
                   base_version=card['version'],scene_ids=[item],scenes=[dict(id=item,spans=spans)],changes=[])
    if owner!=meta['owner']:
        raise ValueError('Role proposals require lead')
    prior_id=m.digest(roles)
    if any(m.digest(h.get('proposal'))==prior_id for h in card.get('history',[])):
        if current.get('spans')!=spans:
            raise ValueError('Superseded scene boundaries')
        return
    if roles.get('base_version')!=card['version']:
        raise ValueError('Role version conflict')
    if any(s['id']!=item and card['scenes'].get(s['id'],{}).get('spans')!=s['spans'] for s in roles.get('scenes',[])):
        raise ValueError('Register other changed scenes separately')
    incoming=next((x for x in roles.get('scenes',[]) if x['id']==item),current)
    if incoming.get('spans')!=spans:
        raise ValueError('Role intervals differ from map')
    if apply_changes(run,roles,owner=owner).get('status')=='conflict':
        raise ValueError('Role version conflict')


def prepare_review(run: Path,item: str,plan: Path,*,owner: str,expected: str | None,
                   roles: dict | None,adapter,validate=None) -> dict:
    run=Path(run).resolve()
    meta=open_run(run)
    m.safe_id(item)
    with exclusive(run/('.submit-'+item+'.lock')):
        journal=m.inputs(run).get('materials',{})
        authorize(meta,journal,item,owner)
        active=journal.get('selected',{}).get(item,{}).get('work')
        doc,file,base=_map(run,item,Path(plan).resolve(strict=True),expected,meta)
        scene=item_in(doc,item)
        if active!=expected:
            previous=journal.get('entries',{}).get(active,{})
            if (previous.get('sha256')!=m.file_hash(file)
                    or previous.get('base_dir')!=str(base)):
                raise ValueError(f'Work conflict. Use --expected {active}')
            expected=active
        if validate:
            validate(doc)
        payload=file.read_bytes()
        if json.loads(payload.decode('utf-8-sig'))!=doc:
            raise ValueError('Plan changed before submission')
        file,_=snapshot(run,item,payload,base)
        _scene(run,item,meta,owner,roles,scene)
        work=submit_plan(run,item,file,owner=owner,expected=expected,base_dir=base,_submitting=True)
        if work['status']!='selected':
            raise ValueError('Concurrent work conflict')
    result=adapter(work)
    return dict(dict(status='ready',work_ref=work['ref'],version=work['version'],pending=[],
                     cover=work.get('cover'),attempt=None),**result)


def _assigned_report(run,item,decision,work):
    """Match the registered scene and exact report. Never scan for the newest file."""
    from .recheck import edge_directory,current_review
    from .review import spans_of,evidence_digest
    from .roles import load_card
    meta=open_run(run)
    scene=load_card(run,meta)['scenes'].get(item)
    if (not scene or decision.get('id')!=item or decision.get('version')!=scene['version']
            or not work or decision.get('work_ref')!=work['ref'] or work.get('version')!=scene['version']):
        raise ValueError(f'{item}: stale map or scene')
    plan=item_in(read_json(Path(work['path'])),item)
    handles=[(x['in'],x['out']) for t in plan.get('audio_transitions',[]) for x in t.get('handles',[])]
    folder=edge_directory(run,item,spans_of(scene['spans']),handles)
    path=folder/'cuts-review.json'
    if not path.is_file():
        raise ValueError('Missing current edge review')
    report=read_json(path)
    if (decision.get('attempt')!=report['attempt'] or report['scene_id']!=item
            or report['scene_version']!=scene['version'] or Path(report['plan'])!=Path(work['path'])
            or read_json(current_review(run,item))!=dict(status='complete',digest=evidence_digest(report))):
        raise ValueError(f'{item}: different audit attempt')
    return scene,report


def approve_build(run: Path,item: str,decision: dict,*,owner: str,adapter) -> dict:
    from .review import record_review
    if not owner or owner!=open_run(run)['owner']:
        raise ValueError('Lead only')
    from .material_select import check_editorial_fields
    check_editorial_fields(decision)
    if not decision.get('decisions'):
        raise ValueError('Supply explicit decisions')
    work=m.lookup(run,item,'work')
    scene,report=_assigned_report(run,item,decision,work)
    from .remarks import require_ready
    require_ready(run,item,work_ref=work['ref'])
    selected=m.inputs(run)['materials']['selected'][item]
    ref=decision.get('draft_ref')
    if ref and ref!=selected.get('review'):
        raise ValueError('Superseded draft reference')
    if selected.get('build') and 'expected' not in decision:
        current=m.entry_for(run,selected['build'])
        if current.get('work_ref')!=work['ref']:
            raise ValueError(f"Build conflict. Supply expected {selected['build']}")
    doc=dict(decision,spans=scene['spans'],handles=[{'in':a,'out':b} for a,b in report['handles']])
    state=record_review(run,doc,'draft')
    if state['pending'] or not state.get('material_ref'):
        raise ValueError(f"Draft pending: {state['pending']}")
    chosen=m.select(run,item,'build',state['material_ref'],owner=owner,
                    expected=decision.get('expected',selected.get('build')))
    if chosen['status']!='selected':
        raise ValueError(f"{item}: build conflict")
    return adapter()


def accept_final(run: Path,decision: dict,*,owner: str,verify) -> dict:
    from .acceptance import record_check,remaining_checks
    from .review import record_review,_file
    item=m.safe_id(decision['id'])
    if not owner or owner!=open_run(run)['owner']:
        raise ValueError('Lead only')
    ref=decision.get('technical_ref')
    journal=m.inputs(run)['materials']
    if not ref or journal.get('technical',{}).get(item)!=ref:
        raise ValueError('Select the exact verified technical result')
    row=m.entry_for(run,ref,journal=journal)
    selected=journal['selected'][item]
    if (row['kind']!='technical' or row['item']!=item or row['version']!=decision.get('version')
            or selected.get('build')!=row.get('plan')):
        raise ValueError('This export belongs to another approved map')
    from .remarks import require_ready
    plan=journal['entries'][row['plan']]
    require_ready(run,item,work_ref=plan.get('work_ref') or row['plan'])
    movie=Path(row['path'])
    if decision.get('movie') and movie!=Path(decision['movie']).resolve():
        raise ValueError('MP4 does not match technical_ref')
    if selected.get('release') and decision.get('expected')!=selected['release']:
        raise ValueError(f"Release conflict. Supply expected {selected['release']}")
    prior=read_json(_file(run,item))
    if prior.get('version')!=row['version'] or 'draft' not in prior.get('approved',[]):
        raise ValueError('Approve the current draft first')
    from .material_select import check_editorial_fields
    check_editorial_fields(decision)
    if not decision.get('decisions'):
        raise ValueError('Supply explicit final decisions')
    verify(movie.parent,item)
    for check in decision.get('checks',[]):
        if check.get('ref',ref)!=ref or check.get('id',item)!=item:
            raise ValueError('Check belongs to another MP4')
        record_check(run,item,ref,**{k:check[k] for k in ('owner','method','scope','result','evidence','required')})
    if remaining_checks(run,item,ref):
        raise ValueError('Required checks pending')
    from .acceptance import require_visual
    require_visual(m.inputs(run)['materials'],ref)
    doc=dict(decision,movie=str(movie),spans=[{'in':a,'out':b} for a,b in prior['spans']],
             handles=[{'in':a,'out':b} for a,b in prior['handles']])
    state=record_review(run,doc,'final')
    if state['pending'] or not state.get('material_ref'):
        raise ValueError(f"Final pending: {state['pending']}")
    result=m.select(run,item,'release',state['material_ref'],owner=owner,expected=decision.get('expected'))
    if result['status']!='selected':
        raise ValueError('Concurrent release conflict')
    return dict(result,id=item,path=str(movie),version=row['version'],decision=state['decision_ref'])


def release_rows(run: Path,ids: list[str],*,require_cover: bool) -> dict:
    from .batch import ITEM_ERRORS
    from .material_select import resolve
    from .package import require_selected
    from .cover_checks import selected_cover
    journal=m.inputs(run).get('materials',{})
    selection=journal.get('selected',{})
    keys=ids or journal.get('series') or list(selection)
    if not keys or len(set(keys))!=len(keys):
        raise ValueError('Specify unique episode IDs')
    items={}
    ready=[]
    blocked={}
    for key in keys:
        try:
            row=resolve(run,key,'release','package')
            if row['status']!='ready' or not row.get('path'):
                raise ValueError('No selected release')
            bundle=Path(row['path']).parent
            selected=require_selected(bundle,key,request=row['version'])
            if selected['decision']!=row['decision'] or selected['run_id']!=open_run(run)['run_id']:
                raise ValueError('Different package selection')
            art=selected_cover(run,key) if require_cover else None
            if require_cover and not art:
                raise ValueError('Missing checked cover')
            work=journal.get('release_work',{}).get(row['ref'])
            out=dict(status='ready',id=key,bundle=str(bundle),movie=row['path'],version=row['version'],
                     decision=row['decision'],ref=row['ref'],work_ref=work)
            if art:
                out['cover_proof']=art['path']
            if work:
                source=m.entry_for(run,work,journal=journal)
                out['plan']=source['path']
                out['links']={e['kind']:str(run/e['path']) for e in journal['entries'].values()
                              if e.get('work_ref')==work and e['kind'] in ('zooms','zoom_log')
                              and (run/e['path']).is_file() and m.file_hash(run/e['path'])==e['sha256']}
            items[key]=out
            ready.append(key)
        except ITEM_ERRORS as exc:
            blocked[key]=str(exc)
            items[key]=dict(status='blocked',id=key,reason=str(exc))
    return dict(items=items,ready=ready,blocked=blocked)


def series_map(rows):
    """Assemble from accepted work refs. No most-recent-file fallback."""
    common=None
    episodes=[]
    for key in rows['ready']:
        row=rows['items'][key]
        if not row.get('plan'):
            continue
        data=read_json(Path(row['plan']))
        if 'episodes' not in data:
            continue
        fields={k:v for k,v in data.items() if k not in ('episodes','version','id')}
        if common is not None and m.digest(common)!=m.digest(fields):
            raise ValueError(f'{key}: conflicting shared fields in accepted maps')
        common=fields
        episodes.append(item_in(data,key))
    if not episodes:
        return None
    if len(episodes)!=len(rows['ready']):
        raise ValueError('Only some releases have a bound work map')
    return dict(common,episodes=episodes)
