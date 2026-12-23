"""Review records carry both requested and decoded times."""
from dataclasses import replace
from pathlib import Path
from .sheet_layout import capacity, page_slices, paint

from .frames import FrameRequest, read_many, resolve_video, media_duration


def record(hit, request):
    return dict(id=hit.id, requested=hit.requested, actual=hit.actual,
                status="ok" if hit.image is not None else "incomplete" if request.required else "missing",
                reason=hit.reason)


def make_sheet(run: Path, media: Path, stream: int, items: list[FrameRequest], target: Path, *,
               columns=None, cell=None, plan=None) -> list[dict]:
    config = dict(plan or {})
    if columns is not None:
        config['columns'] = columns
    if cell is not None:
        config['cell'] = cell
    if not items:
        raise ValueError("No stills requested")
    items=[replace(q,mode='near') if q.mode=='at' and not q.required else q for q in items]
    hits={hit.id:hit for hit in read_many(run,media,stream,items)}
    rows, labels, groups = [], [], []
    for q in items:
        hit=hits[q.id]
        rows.append(dict(record(hit,q),actual_q=hit.actual_q))
        groups.append([hit.image])
        if hit.image is not None:
            t=hit.actual
            labels.append(f"{int(t)//3600}:{int(t)//60%60:02}:{t%60:06.3f}")
        else:
            labels.append(f"{hit.requested:.3f} — кадр недоступен")
    target.parent.mkdir(parents=True,exist_ok=True)
    paint(groups,labels,config).save(target,quality=92)
    return rows


def save_source_sheets(run,media,stream,requests,out,plan,offset,jobs):
    from .batch import map_jobs
    def render(task):
        number, part = task
        file=out/f"page-{number:04d}.jpg"
        hits=make_sheet(run,media,stream,requests[part],file,plan=plan)
        return [dict(r,page=number) for r in hits]
    tasks=list(enumerate(page_slices(len(requests),capacity(plan,1)),offset+1))
    pages=map_jobs(tasks,render,jobs=jobs) if tasks else []
    return [hit for page in pages for hit in page]


def check_frames(run: Path, media: Path, stream: int, manifest: dict, out: Path, *, jobs=1) -> list[dict]:
    from . import write_json
    from .media_identity import file_identity
    import re
    from .time_bounds import preview_span
    stream=resolve_video(run,media,stream)
    duration=media_duration(run,media,stream)
    requests=[]
    requested={}
    for data in manifest["items"]:
        requested[data['id']]=data['span']
        q=FrameRequest(**data)
        span=preview_span(*q.span,duration)
        if q.t>duration or (q.t==duration and q.mode!='near'):
            raise ValueError(f'Frame {q.id} outside video, duration {duration}')
        requests.append(replace(q,span=span))
    if any(not re.fullmatch(r"[a-zA-Z0-9_-]+", q.id) for q in requests):
        raise ValueError("Use simple, distinct frame IDs")
    out.mkdir(parents=True,exist_ok=True)
    by_id={q.id:q for q in requests}
    rows={}
    for hit in read_many(run,media,stream,requests,jobs=jobs):
        row=rows[hit.id]=record(hit,by_id[hit.id])
        row['requested_span']=requested[hit.id]
        row['span']=by_id[hit.id].span
        if hit.image is not None:
            file=out/(hit.id+".png")
            if file.exists():
                raise FileExistsError(file)
            hit.image.save(file)
            row["file"]=file.name
    result=[rows[q.id] for q in requests]
    write_json(out/"frames.json", {"media":str(media.resolve()),"identity":file_identity(media),
                                   "stream":stream,"frames":result})
    return result


def _cuts(path):
    import csv

    def seconds(value):
        t=0
        for part in value.split(':'):
            t=t*60+float(part)
        return t
    with path.open(encoding='utf-8-sig',newline='') as f:
        from fractions import Fraction
        rows=[]
        for row in csv.DictReader(f,delimiter='\t'):
            labels=('draft_in','draft_out','source_in','source_out')
            if row.get('fps'):
                rate=Fraction(row['fps'])
                if rate<=0:
                    raise ValueError('Invalid draft timebase')
                if 'source_in_frame' not in row:
                    labels=('draft_in','draft_out')*2
                rows.append(tuple(float(int(row[key+'_frame'])/rate) for key in labels))
            else:
                rows.append(tuple(seconds(row[key]) for key in labels))
    last=0
    for a,b,x,y in rows:
        if not (last<=a<b and 0<=x<y and abs((b-a)-(y-x))<.003):
            raise ValueError('Invalid draft mapping')
        last=b
    if not rows:
        raise ValueError('Empty draft mapping')
    return rows


def render_pages(run: Path, media: Path, stream: int, plan: dict, out: Path, *, jobs=1) -> list[dict]:
    from fractions import Fraction
    from bisect import bisect_right
    from . import write_json
    from .media_identity import file_identity
    media=media.resolve(strict=True)
    if 'samples' in plan:
        from .sample_sheets import render_samples
        return render_samples(run,media,resolve_video(run,media,stream),plan,out,jobs=jobs)
    identity=file_identity(media)
    cuts=Path(plan['cuts']).resolve(strict=True) if plan.get('cuts') else None
    if media.name=='draft.mp4' and not cuts:
        raise ValueError('Supply cuts.tsv for draft sheets')
    proof=file_identity(cuts) if cuts else None
    mapping=_cuts(cuts) if cuts else []
    neutral=False
    if cuts:
        with cuts.open(encoding='utf-8-sig') as f:
            neutral='source_in' not in f.readline()
    from .time_bounds import preview_windows
    stream=resolve_video(run,media,stream)
    duration=media_duration(run,media,stream)
    if any(k in plan for k in ('panels','targets','compare','preset')):
        from .sheet_views import render_views
        from .run import open_run
        return render_views(run,media,stream,plan,out,open_run(run),mapping,jobs)
    windows=preview_windows(plan['windows'],min(mapping[-1][1],duration) if mapping else duration)
    if windows!=plan['windows']:
        plan=dict(plan,requested_windows=plan['windows'],windows=windows)
    if not cuts:
        from .frames import original_meta
        meta=original_meta(run,media)
        if meta and stream==meta['analysis_video_index'] and media==Path(meta['source']).resolve():
            from .sheet_views import render_views
            return render_views(run,media,stream,plan,out,meta,mapping,jobs,plain=True)
    starts=[r[0] for r in mapping]
    from math import ceil
    def bounds(window):
        a,b,hz=(Fraction(str(window[key])) for key in ('in','out','hz'))
        if not 0<=a<b or hz<=0:
            raise ValueError('Invalid sheet window')
        return a,b,hz
    ranges=[bounds(window) for window in plan['windows']]
    total=sum(ceil((b-a)*hz) for a,b,hz in ranges)
    slices=enumerate(page_slices(total, capacity(plan,1)),1)
    number,part=next(slices,(None,None))
    out.mkdir(parents=True,exist_ok=False)
    batch=[]
    result=[]

    from .batch import map_jobs
    pending=[]
    count=0

    def render(task):
        number,batch=task
        file=out/f'page-{number:04d}.jpg'
        page=make_sheet(run,media,stream,batch,file,plan=plan)
        for item,req in zip(page,batch,strict=True):
            actual=item['actual']
            stamp=actual
            if actual is not None and mapping:
                a,b,x,y=mapping[bisect_right(starts,actual)-1]
                if not a<=actual<b:
                    raise ValueError('Decoded frame outside the requested scene')
                stamp=x+(actual-a)
            item.update(page=file.name,span=req.span,crop=req.crop)
            if not neutral:
                item['source_time']=stamp
        return page

    def flush():
        for page in map_jobs(pending,render,jobs=jobs):
            result.extend(page)
        pending.clear()

    for window,(a,b,hz) in zip(plan['windows'],ranges):
        i=0
        while a+i/hz<b:
            t=float(a+i/hz)
            i+=1
            lo,hi=float(a),float(b)
            if mapping:
                left,right,_,_=mapping[bisect_right(starts,t)-1]
                lo,hi=max(lo,left),min(hi,right)
                if not lo<=t<hi:
                    raise ValueError('Missing draft mapping')
            batch.append(FrameRequest(str(count),t,(lo,hi),window.get('mode','near'),
                                      crop=window.get('crop'),required=window.get('required',False)))
            count+=1
            if count == part.stop:
                pending.append((number,batch))
                batch=[]
                number,part=next(slices,(None,None))
                if len(pending)>=jobs:
                    flush()
    if pending:
        flush()
    if file_identity(media)!=identity or cuts and file_identity(cuts)!=proof:
        raise ValueError('Sheet source changed during generation')
    write_json(out/'pages.json',dict(media=str(media),identity=identity,stream=stream,plan=plan,
                                     cuts_identity=proof,frames=result))
    if any(item['status']=='incomplete' for item in result):
        raise ValueError('Missing mandatory frame in pages.json')
    return result
