"""Check the real frame and its caption evidence against a particular retained edit."""
from fractions import Fraction
import hashlib
from pathlib import Path
from . import read_json
from . import materials as m
from .material_select import item_in
from .run import open_run


def signature(path):
    size = path.stat().st_size
    block = 1024 * 1024
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for offset in sorted({0, max(0, (size - block) // 2), max(0, size - block)}):
            source.seek(offset)
            digest.update(source.read(block))
    return {"size": size, "sample_sha256": digest.hexdigest()}


def in_episode(index,clips,label,*,actual=None,fps=None):
    clip=next((x for x in clips if x['in']<=index<x['out']),None)
    if clip is None:
        raise ValueError(f'{label} at source frame {index} is outside the retained episode')
    if fps is not None and (type(actual) not in (int,float) or
            not float(clip['in']/fps)<=actual<float(clip['out']/fps)):
        raise ValueError(f'{label} decoded at {actual} s is outside the retained scene')


def assess_cover(proof: dict, clips: list[dict], *, fps, source_signature, facts_changed: bool) -> dict:
    issues=[]
    if Fraction(proof['fps'])!=Fraction(fps) or source_signature!=proof['source_signature']:
        issues.append(dict(kind='source',episode=proof['episode']))
    actual=proof.get('actual',{})
    def check(label,frame,stamp):
        if frame is None:
            return
        try:
            in_episode(frame,clips,label,actual=stamp,fps=Fraction(fps) if 'actual' in proof else None)
        except ValueError as exc:
            issues.append(dict(episode=proof['episode'],kind=label,frame=frame,reason=str(exc)))
    for key in ('scene','detail'):
        check(key,proof['frames'].get(key),actual.get(key))
    stamps=actual.get('evidence',[])
    for i,frame in enumerate(proof.get('evidence',[])):
        check('evidence',frame,stamps[i] if i<len(stamps) else None)
    if issues:
        return dict(status='stale',issues=issues)
    if facts_changed:
        return dict(status='needs_review',issues=[dict(kind='caption',episode=proof['episode'])])
    return dict(status='ready',issues=[])


def facts(scene):
    return m.digest({k:scene[k] for k in ('title','titles','description','chapters','type') if k in scene})


def work_for_path(run,item,path):
    j=m.inputs(run).get('materials',{})
    active=j.get('selected',{}).get(item,{}).get('work')
    key=m.file_hash(path)
    matches=[ref for ref,e in j.get('entries',{}).items() if e['item']==item and e['kind']=='plan'
             and not e.get('decision') and e['sha256']==key]
    if active in matches:
        return active
    if len(matches)==1:
        return matches[0]
    if active:
        raise ValueError('Choose the exact registered plan for the cover')
    return None


def register_cover(run,item,work_ref,proof_path):
    run=Path(run).resolve()
    work=m.entry_for(run,work_ref)
    proof=read_json(proof_path)
    if proof['episode']!=item or work['item']!=item or work['kind']!='plan':
        raise ValueError('Wrong cover map')
    image=Path(proof_path).parent/'cover.jpg'
    if m.file_hash(image)!=proof['sha256']:
        raise ValueError('Cover image changed')
    scene=item_in(read_json(Path(work['path'])),item)
    ref=m.register(run,dict(item=item,kind='cover',path=proof_path,version=work['version'],
                            work_ref=work_ref,facts=facts(scene)))
    def remember(data,j):
        by_map=j.setdefault('cover_refs',{}).setdefault(item,{})
        by_map[work_ref]=ref
        active=j['selected'].get(item,{}).get('work')
        if active==work_ref or active not in by_map and not j.get('covers',{}).get(item,{}).get('ref'):
            j.setdefault('covers',{})[item]=dict(ref=ref,work_ref=work_ref,status='pending')
        return active
    active=m.update(run,remember)
    return refresh_cover(run,item,active) if active else dict(status='historical',ref=ref)


def refresh_cover(run: Path,item: str,work_ref: str) -> dict:
    j=m.inputs(run)['materials']
    ref=(j.get('cover_refs',{}).get(item,{}).get(work_ref)
         or j.get('covers',{}).get(item,{}).get('ref'))
    if not ref:
        return dict(status='missing',issues=[])
    try:
        work=m.entry_for(run,work_ref,journal=j)
        art=m.entry_for(run,ref,journal=j)
        proof=read_json(Path(art['path']))
        meta=open_run(run)
        if proof['episode']!=item or m.file_hash(Path(art['path']).parent/'cover.jpg')!=proof['sha256']:
            raise ValueError('Cover asset changed')
        scene=item_in(read_json(Path(work['path'])),item)
        rate=Fraction(meta['fps'])
        clips=[{key:round(Fraction(str(row[key]))*rate) for key in ('in','out')} for row in scene['keep']]
        result=assess_cover(proof,clips,fps=rate,source_signature=signature(Path(meta['source'])),
                            facts_changed=art['facts']!=facts(scene))
    except (OSError,ValueError,TypeError,KeyError) as exc:
        result=dict(status='stale',issues=[dict(reason=str(exc))])
    result.update(ref=ref,work_ref=work_ref)
    def save(data,j):
        if j['selected'].get(item,{}).get('work')==work_ref:
            latest=j.get('cover_refs',{}).get(item,{}).get(work_ref) or j.get('covers',{}).get(item,{}).get('ref')
            if latest==ref:
                j.setdefault('covers',{})[item]=result
    m.update(run,save)
    return result


def selected_cover(run,item):
    j=m.inputs(run).get('materials',{})
    selection=j.get('selected',{}).get(item,{})
    work=j.get('release_work',{}).get(selection.get('release')) or selection.get('work')
    if not work:
        return None
    status=refresh_cover(run,item,work)
    if status['status']=='missing':
        return None
    if status['status']!='ready':
        raise ValueError(f"{item}: {status['status']} {status['issues']}")
    return m.entry_for(run,status['ref'])
