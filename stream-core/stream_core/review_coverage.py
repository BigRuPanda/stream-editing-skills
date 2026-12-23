"""Coverage on the neutral edit grid, independent of formal acceptance."""
from fractions import Fraction
from pathlib import Path
from . import read_json
from .materials import inputs, entry_for, file_hash
from .run import open_run


def spans(edit):
    fps=Fraction(edit['fps'])
    cursor=0
    for start,stop in edit['cuts']:
        a,b=round(Fraction(str(start))*fps),round(Fraction(str(stop))*fps)
        yield cursor,a,b
        cursor+=b-a


def length(edit):
    return sum(b-a for _,a,b in spans(edit))


def remaining(total, intervals):
    gaps=[]
    cursor=0
    for a,b in sorted(intervals):
        if type(a)!=int or type(b)!=int or not 0<=a<b<=total:
            raise ValueError('Review coverage must use half-open draft frame intervals')
        if a>cursor:
            gaps.append([cursor,a])
        cursor=max(b,cursor)
    if cursor<total:
        gaps.append([cursor,total])
    return gaps


def independent(edit,checks):
    total=length(edit)
    seen=[]
    for row in checks:
        if row.get('required') and row.get('result')!='done':
            return []
        scope=row.get('scope')
        if (row.get('method') not in ('frames','video') or not isinstance(scope,dict)
                or scope.get('pass')!='independent'):
            continue
        if row.get('result')=='failed' or row.get('required') and row.get('result')!='done':
            return []
        if not (row.get('owner') and row.get('evidence') and row.get('result')=='done'):
            continue
        seen.extend(scope['frames'])
    remaining(total,seen)
    return seen


def baseline(run: Path,item: str,ref: str | None,*,local=False) -> dict:
    from .draft_changes import folder,_last
    from .review import evidence_digest
    from .draft_frames import table_path
    if not ref:
        return {}
    meta=open_run(run)
    journal=inputs(run,meta)['materials']
    row=entry_for(run,ref,journal=journal)
    if row['item']!=item or row['kind']!='draft':
        raise ValueError('Wrong draft baseline')
    root=folder(run,item)/str(row['version'])/row['attempt']
    proof=read_json(root/'proof.json')
    data=read_json(root/'changes.json')
    if (data['run_id']!=meta['run_id'] or data['id']!=item or data['attempt']!=row['attempt']
            or Fraction(data['fps'])!=Fraction(meta['fps']) or proof['changes']!=evidence_digest(data)
            or not any(p.get('ref')==ref for p in proof['proofs'])):
        raise ValueError('Unverified previous draft')
    for name in ('cuts.tsv','speech.tsv'):
        if file_hash(table_path(row,name))!=row['files'][name]:
            raise ValueError('Changed draft table')
    if file_hash(root/'source-cuts.tsv')!=row['mapping_hash']:
        raise ValueError('Changed draft mapping')
    checks=list(journal.get('checks',{}).get(ref,{}).values())
    accepted=_last(run,item,local if isinstance(local,str) else None)
    if accepted.get('attempt')==data['attempt']:
        data['decisions']=accepted.get('decisions',[])
    elif (local and accepted.get('selected_scope')=='local' and accepted.get('prior_ref')==ref
          and accepted['run_id']==meta['run_id'] and accepted['id']==item
          and not remaining(length(data),independent(data,checks)) and _intact(run,item,accepted)):
        # Keep the actual independent pass tied to ref. Only this verified edit can
        # serve as the next edge/interval baseline, never as a new independent pass.
        return dict(accepted,ref=ref,checks=checks,local_hash=evidence_digest(accepted))
    return dict(data,ref=ref,checks=checks)


def _intact(run,item,accepted):
    from .draft_changes import _last
    seen=set()
    while accepted:
        if accepted['attempt'] in seen:
            return False
        seen.add(accepted['attempt'])
        for proof in accepted['proofs']:
            for f in proof['files']:
                if not Path(f['path']).is_file() or file_hash(Path(f['path']))!=f['sha256']:
                    return False
        parent=accepted.get('local_base')
        if not parent:
            return True
        accepted=_last(run,item,parent)
    return False


def coverage(previous: dict,current: dict,checks: list[dict]) -> dict:
    from .draft_changes import diff
    total=length(current)
    if not previous:
        return dict(matched={},pending=list(range(len(current['edges']))),unseen=[[0,total]],
                    first_pass_done=False,reasons=['first_review'])
    if (any(previous[k]!=current[k] for k in ('id','run_id'))
            or Fraction(previous['fps'])!=Fraction(current['fps'])):
        raise ValueError('Different source or review grid')
    result=diff(previous,current)
    old=list(spans(previous)); new=list(spans(current))
    seen=([[0,length(previous)]] if previous.get('local_hash') else independent(previous,checks))
    complete=bool(seen) and not remaining(length(previous),seen)
    # Map only source intervals that have a unique occurrence in both versions.
    covered=[]
    def unique(rows,start,stop):
        return sum(a<stop and start<b for _,a,b in rows)==1
    for offset,a,b in new:
        for prior,x,y in old:
            first,last=max(a,x),min(b,y)
            if first>=last or not unique(old,first,last) or not unique(new,first,last):
                continue
            for left,right in seen:
                lo,hi=max(first,x+left-prior),min(last,x+right-prior)
                if lo<hi:
                    covered.append((offset+lo-a,offset+hi-a))
    unseen=remaining(total,covered)
    return dict(matched=result['reuse'],pending=result['pending'],unseen=unseen,
                first_pass_done=complete,reasons=['unseen'] if unseen else [])


def prior_for(run,item):
    journal=inputs(run).get('materials',{})
    chosen=journal.get('selected',{}).get(item,{})
    return chosen.get('review') or journal.get('prior_reviews',{}).get(item)


def full_pass(run,ref,current):
    if not ref:
        return False
    rows=inputs(run)['materials'].get('checks',{}).get(ref,{}).values()
    return not remaining(length(current),independent(current,rows))


def review_scope(changes: dict, *, requested: str | None=None) -> dict:
    if requested not in (None,'local','full'):
        raise ValueError('review_scope must be local or full')
    state=changes['coverage']
    required=not state['first_pass_done']
    suggested='full' if required or changes['impact']['full_review'] else 'local'
    return dict(suggested=suggested,selected='full' if required else requested or suggested,
                pending=changes['pending'],unseen=state['unseen'],
                reasons=changes['impact'].get('reasons',[])+state.get('reasons',[]))


def confirmed_samples(proofs,explicit):
    """Only sample rows that also have a reviewer decision can close an interval."""
    import csv
    seen=[]
    for proof in proofs:
        if not proof['covered']:
            continue
        table=next(Path(f['path']) for f in proof['files'] if f['path'].endswith('samples.tsv'))
        with table.open(encoding='utf-8-sig',newline='') as f:
            for row in csv.DictReader(f,delimiter='\t'):
                if row['kind']=='clip' and int(row['edge']) in explicit:
                    seen.append([int(row['draft_in']),int(row['draft_out'])])
    return seen
