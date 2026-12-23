"""Optional panels and comparisons over the existing frame decoder."""
from dataclasses import replace
from fractions import Fraction
from itertools import islice
from pathlib import Path

from .frames import FrameRequest,read_many,resolve_video
from . import write_json

from .sheet_layout import SIZES, capacity, defaults, page_counts, paint


def target_windows(target,meta):
    ids=target.get('ids',target.get('id','all'))
    selected=None if ids=='all' else {str(x) for x in (ids if isinstance(ids,list) else [ids])}
    kind=target['kind']
    pad=float(target.get('context',1))
    if pad<0:
        raise ValueError('Negative context')
    rows=[]
    def add(i,a,b):
        if selected is None or str(i) in selected:
            x,y=max(0,a-pad),min(meta['duration'],b+pad)
            if x<y:
                rows.append({'in':x,'out':y,'hz':target['hz']})
    if kind in ('edges','ends'):
        cuts=meta['cuts']
        for i in range(len(cuts)+1):
            if kind=='ends' and i not in (0,len(cuts)):
                continue
            times=[]
            if i:
                times.append(cuts[i-1]['out'])
            if i<len(cuts):
                times.append(cuts[i]['in'])
            for t in dict.fromkeys(times):
                add(i,t,t)
    else:
        for i,r in enumerate(meta[kind]):
            add(r.get('id',i),r['in'],r['out'])
    return rows


def expand_view(plan,meta,*,allowed):
    windows=list(plan.get('windows',[]))
    if target:=plan.get('targets'):
        if not allowed or target['kind'] not in ('edges','ends','speech'):
            raise ValueError('Targets unavailable')
        windows.extend(target_windows(target,meta))
    rows=[]
    for window in windows:
        t,end,hz=(Fraction(str(window[k])) for k in ('in','out','hz'))
        if hz<=0 or not 0<=t<end:
            raise ValueError('Invalid frequency or interval')
        origin=t
        offset=Fraction(str(window.get('offset',0)))
        if not 0<=offset<1/hz:
            raise ValueError('Offset must be within one sampling step')
        if t+offset<end:
            t+=offset
        start=origin
        while t<end:
            for index,p in enumerate(plan.get('panels') or [{}]):
                rows.append(dict(t=float(t),requested_q=str(t),hz=float(hz),
                                 origins=[window["gap_id"]] if "gap_id" in window else [],
                                 cover=[float(start),float(min(end,t+1/hz))],span=[window['in'],window['out']],mode=window.get('mode','near'),
                                 required=window.get('required',False),panel=index,crop=p.get('crop',window.get('crop')),
                                 crop_space=p.get('crop_space','draft'),source_frame=round(t*Fraction(meta['fps']))))
            t+=1/hz
            start=t
    if not rows:
        raise ValueError('No matching frames')
    return rows


def match_views(left,right,clock):
    if clock not in ('source','edit'):
        raise ValueError('Choose source or edit clock')
    def key(r):
        return (r.get('source_frame') if clock=='source' else r['t'],r.get('occurrence',0),r.get('panel',0))
    index={key(r):r for r in right}
    return [dict(r,right=index.get(key(r)),status='matched' if key(r) in index else 'unmatched') for r in left]


def save_pages(out,hits,plan,*,page_offset=0,total_hits=None):
    panels=len(plan.get('panels') or [{}])*(2 if plan.get('compare') else 1)
    if total_hits is None:
        total_hits=len(hits)
    count, partial=divmod(total_hits,panels)
    if partial:
        raise ValueError('Incomplete panel group')
    results=[]
    hits=iter(hits)
    for page,n in enumerate(page_counts(count,capacity(plan,panels)),page_offset+1):
        batch=list(islice(hits,n*panels))
        if len(batch)!=n*panels:
            raise ValueError('Missing panel result')
        groups=[[v.image for v in batch[i:i+panels]] for i in range(0,len(batch),panels)]
        labels=[]
        for i,v in enumerate(batch):
            caption=f'{v.actual:.3f}' if v.actual is not None else f'{v.requested:.3f} ?'
            if plan.get('compare'):
                caption='AB'[i%2]+'  '+caption
            labels.append(caption)
            results.append(dict(id=v.id,requested=v.requested,actual=v.actual,actual_q=v.actual_q,reason=v.reason,status=v.reason or
                                ('ok' if v.image is not None else 'missing'),page=page))
        paint(groups,labels,plan).save(out/f'page-{page:04d}.jpg',quality=92)
        del groups,batch
    if next(hits,None) is not None:
        raise ValueError('Unexpected panel result')
    return results


def render_views(run,media,stream,plan,out,meta,mapping,jobs,*,plain=False):
    from .sheets import _cuts
    from .frames import FrameResult
    from . import read_json
    gaps=None
    details={}
    expanded=plan
    target=plan.get('targets')
    if target and target['kind']=='gaps':
        from .gap_windows import select_gaps
        if (mapping or plan.get('compare') or media!=Path(meta['source']).resolve()
                or stream!=meta['analysis_video_index']):
            raise ValueError('Gap sheets require the selected original')
        gaps=select_gaps(run,target,meta,details=details)
        expanded={k:v for k,v in plan.items() if k!='targets'}
        expanded['windows']=list(plan.get('windows',[]))+[w for g in gaps for w in g['windows']]
        if not expanded['windows']:
            out.mkdir(parents=True,exist_ok=False)
            write_json(out/'pages.json',dict(status='complete',gaps=[],frames=[],pages={},**details))
            return []
    elif target:
        from .material_select import resolve,item_in
        hit=resolve(run,target['item'],'work','plan')
        scene=item_in(read_json(Path(hit['path'])),target['item'])
        cuts=scene.get('keep',scene.get('cuts',[]))
        meta=dict(meta,cuts=cuts)
        if target['kind']=='speech':
            from .materials import inputs
            from .agent_context import primary_sources
            meta['speech']=[{'in':s['start'],'out':s['end'],'id':str(i)}
                for path in primary_sources(run,meta,inputs(run)) for i,s in enumerate(read_json(path)['segments'])]
    rows=expand_view(expanded,meta,allowed=True)
    def requests(rows,clock):
        result=[]
        for i,r in enumerate(rows):
            t=r['t']; a,b=r['span']
            if clock:
                start,end,x,y=next(z for z in clock if z[0]<=t<z[1])
                a,b=max(a,start),min(b,end)
            result.append(FrameRequest(str(i),t,(a,b),r['mode'],r['crop'],required=r['required']))
        return result
    def read(path,index,rows,clock):
        ordered=requests(rows,clock)
        for start in range(0,len(ordered),24):
            batch=ordered[start:start+24]
            by_id={v.id:v for v in read_many(run,path,index,batch,jobs=jobs)}
            for q in batch:
                yield by_id[q.id]
    source=(not mapping and not plan.get('cuts') and not plan.get('compare')
            and stream==meta.get('analysis_video_index') and meta.get('source')
            and Path(meta['source']).resolve()==media and meta.get('analysis_source')==meta['source'])
    if source:
        from .media_identity import file_identity
        from .source_review import finish_pages
        plan=dict(plan,cell=list(defaults(plan)))
        from .sheet_reuse import resolve_pages, compose, merge_requests
        rows=merge_requests(rows)
        reuse=resolve_pages(run,dict(plan=plan,rows=rows),mode=plan.get("reuse","exact"))
    hits=read(media,stream,reuse["missing_requests"] if source else rows,mapping)
    if compare:=plan.get('compare'):
        other=Path(compare['media']).resolve(strict=True)
        clock=_cuts(Path(compare['cuts'])) if compare.get('cuts') else []
        other_rows=[]
        for i,r in enumerate(rows):
            t=r['t']
            if compare.get('clock','source')=='source':
                if mapping:
                    a,b,x,y=next(z for z in mapping if z[0]<=t<z[1])
                    t=x+t-a
                if clock:
                    found=[a+t-x for a,b,x,y in clock if x<=t<y]
                    occurrence=sum(x<=t<y and b<=r['t'] for a,b,x,y in mapping)
                    if occurrence>=len(found):
                        continue
                    t=found[occurrence]
            other_rows.append(dict(r,t=t,span=[max(0,t-.02),t+.02],left=i))
        right=read(other,resolve_video(run,other,compare.get('stream')),other_rows,clock)
        def paired(left):
            # Both readers yield requests in order. Retain one pending partner
            # instead of every full-resolution image in the second movie.
            current=next(right,None)
            for hit in left:
                yield hit
                if current is not None and other_rows[int(current.id)]['left']==int(hit.id):
                    yield current
                    current=next(right,None)
                else:
                    yield FrameResult(hit.id,hit.requested,None,None,'unmatched')
        hits=paired(hits)
    out.mkdir(parents=True,exist_ok=False)
    if source and plain:
        from .sheets import save_source_sheets
        results=save_source_sheets(run,media,stream,requests(reuse["missing_requests"],None),
                                   out,plan,len(reuse["matched_pages"]),jobs)
    else:
        count=len(reuse["missing_requests"]) if source else len(rows)*(2 if compare else 1)
        results=save_pages(out,hits,plan,page_offset=len(reuse["matched_pages"]) if source else 0,total_hits=count)
    if source:
        if file_identity(media)!=meta['source_id']:
            raise ValueError('Sheet source changed during generation')
        results=list(compose(rows,results,reuse,plain))
        finish_pages(run,out,meta,stream,plan,results,links=reuse["matched_pages"],reuse=reuse["reason"],cuts_identity=None,
                     **({"gaps":gaps,"cells":len(rows),**details} if gaps is not None else {}))
    else:
        write_json(out/'pages.json',dict(plan=plan,frames=results))
    if any(r['required'] and s['status']!='ok' for r,s in zip(rows,results[::2 if plan.get('compare') else 1])):
        raise ValueError('Missing mandatory frame')
    return results
