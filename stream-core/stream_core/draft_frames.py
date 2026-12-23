"""Read only pictures held by the registered neutral timeline."""
import csv
from fractions import Fraction
from pathlib import Path
from . import read_json,write_json
from .materials import entry_for,file_hash,inputs
from .frames import read_many,FrameRequest,FrameResult
from .time_map import picture_at,unpack_pts
from .run import open_run


def neutral_tables(mapping,folder):
    for file,target in [(mapping,folder/'cuts.tsv'),(folder/'speech.tsv',folder/'speech.tsv')]:
        with file.open(encoding='utf-8-sig',newline='') as f:
            data=list(csv.reader(f,delimiter='\t'))
        cols=[i for i,k in enumerate(data[0]) if not k.startswith('source_')]
        with target.open('w',encoding='utf8',newline='') as f:
            writer=csv.writer(f,delimiter='\t',lineterminator='\n')
            writer.writerows([row[i] for i in cols] for row in data)


def table_path(row,name):
    return Path(row.get('tables',{}).get(name,Path(row['path']).parent/name))


def bound(run,ref):
    journal=inputs(run)['materials']
    row=entry_for(run,ref,journal=journal)
    selected=journal['selected'].get(row['item'],{})
    if (row['kind']!='draft' or selected.get('review')!=ref
            or selected.get('work')!=row.get('work_ref')):
        raise ValueError('Draft unavailable')
    if row.get('report_digest'):
        from .recheck import current_review
        from .plan_versions import scene_version
        if (scene_version(run,row['item'])!=row['version'] or
                read_json(current_review(run,row['item']))!=dict(status='complete',digest=row['report_digest'])):
            raise ValueError('Draft attempt superseded')
    for name in ('cuts.tsv','speech.tsv'):
        if file_hash(table_path(row,name))!=row['files'][name]:
            raise ValueError('Draft component changed')
    return dict(row,intervals=verified_clock(run,row))


def verified_clock(run,row):
    """Use the registered clock even when an older draft is no longer selected."""
    from .draft_changes import folder
    if row['kind'] != 'draft':
        raise ValueError('Expected a draft reference')
    proof=folder(run,row['item'])/str(row['version'])/row['attempt']/'proof.json'
    if not any(p.get('ref')==row['ref'] for p in read_json(proof)['proofs']):
        raise ValueError('Unbound draft')
    intervals=[]
    last=0
    mapping=proof.parent/'source-cuts.tsv'
    if file_hash(mapping)!=row['mapping_hash']:
        raise ValueError('Draft clock changed')
    with mapping.open(encoding='utf-8-sig',newline='') as f:
        for record in csv.DictReader(f,delimiter='\t'):
            a,b,x,y=[int(record[k+'_frame']) for k in ('draft_in','draft_out','source_in','source_out')]
            if a!=last or x<0 or a>=b or b-a!=y-x or Fraction(record['fps'])!=Fraction(row['profile']['fps']):
                raise ValueError('Invalid draft clock')
            intervals.append((a,b,x,y))
            last=b
    return intervals


def neutral_payload(run,row):
    data=bound(run,row['ref'])
    folder=Path(data['path']).parent
    tables=data.get('tables',{})
    return dict(id=data['item'],version=data['version'],draft_ref=data['ref'],draft=data['path'],
                cuts=str(tables.get('cuts.tsv',folder/'cuts.tsv')),speech=str(tables.get('speech.tsv',folder/'speech.tsv')))


def resolve_draft_frame(proof,draft_frame,mapping):
    if type(draft_frame) is not int:
        raise ValueError('Expected a draft frame')
    for a,b,x,y in proof['intervals']:
        if a<=draft_frame<b:
            frame=x+draft_frame-a
            points=proof['points'] if 'points' in proof else unpack_pts(mapping)
            index=picture_at(mapping,frame,points)
            pts=points[index] if points else None
            fps=Fraction(mapping['fps'])
            t=pts*Fraction(mapping['video_base'])-Fraction(mapping['container_origin']) if points else frame/fps
            return dict(source_frame=frame,source_time=float(t),pts=pts,exact=bool(points) and x/fps<=t<y/fps,bounds=(x,y))
    raise ValueError('Outside the draft')


def read_original_detail(run,proof,requests,*,jobs=1,cell=None):
    m=open_run(run)
    fps=Fraction(m['fps'])
    profile=proof['profile']
    if fps!=Fraction(profile['fps']):
        raise ValueError('Draft rate changed')
    proof=dict(proof,points=unpack_pts(m))
    # read_many sorts by source time. Restore request and panel order within bounded batches.
    area=cell[0]*cell[1] if cell else m['width']*m['height']
    batch=max(1,min(256,32_000_000//area))
    for start in range(0,len(requests),batch):
        yield from _batch(run,m,proof,requests[start:start+batch],start,jobs,cell)


def _batch(run,m,proof,requests,start,jobs,cell):
    profile=proof['profile']
    fps=Fraction(m['fps'])
    queries=[]; selected={}
    for i,r in enumerate(requests,start):
        if r.get('t',0)<0:
            raise ValueError('Negative time')
        frame=r.get('frame')
        if frame is None:
            frame=int(Fraction(str(r.get('requested_q',r['t'])))*fps+Fraction(1,10**8))
        hit=resolve_draft_frame(proof,frame,m)
        crop=r.get('crop')
        if crop and r.get('crop_space','draft')=='draft':
            sx=m['width']/profile['width']; sy=m['height']/profile['height']
            x,y,w,h=crop
            crop=(round(x*sx),round(y*sy),round((x+w)*sx)-round(x*sx),round((y+h)*sy)-round(y*sy))
        t=hit['source_time']
        id_=str(i)
        selected[id_]=(r,hit,float(frame/fps))
        a,b=hit['bounds']
        if not hit['exact'] and (r.get('required') or r.get('mode')=='exact'):
            continue
        if t<0 or hit['pts'] is not None and not hit['exact']:
            continue
        span=(t,t+float(Fraction(m['video_base']))*.49) if hit['exact'] else (float(a/fps),float(b/fps))
        size=None
        if cell:
            w,h=crop[2:] if crop else (m['width'],m['height'])
            from .sheet_layout import fit
            size=fit((w,h),cell)
        queries.append(FrameRequest(id_,t,span,'exact' if hit['exact'] else 'near',crop,size))
    found={v.id:v for v in read_many(run,Path(m['analysis_source']),m['analysis_video_index'],queries,jobs=jobs)}
    for id_,(r,hit,t) in selected.items():
        v=found.get(id_)
        ok=v and v.image is not None and v.actual is not None and (
            abs(v.actual-hit['source_time'])<float(Fraction(m['video_base']))*.5 if hit['exact']
            else int(v.actual*fps+.5)==hit['source_frame'])
        yield FrameResult(str(r.get('id',id_)),t,t if ok else None,v.image if ok else None,
                          None if ok and hit['exact'] else 'approximate' if ok else 'unconfirmed')


def command(args,run):
    try:
        if args.media or args.stream is not None or not args.draft_ref or args.detail_source not in (None,'original'):
            raise ValueError()
        sheet=args.command=='sheets'
        data=read_json(args.plan if sheet else args.requests)
        if set(data)&{'media','cuts','targets','compare','source','samples'}:
            raise ValueError()
        proof=bound(run,args.draft_ref)
        if sheet:
            from .sheet_views import expand_view
            rows=expand_view(data,proof['profile'],allowed=False)
        else:
            rows=data['items']
        from .sheet_layout import defaults,capacity
        if not rows:
            raise ValueError()
        cell=None
        if sheet and not args.detail_source:
            panels=len(data.get('panels') or [{}])
            limit=capacity(data,panels)
            if not data.get('adaptive',True) or len(rows)>=limit*panels and limit>1:
                cell=defaults(data)
        hits=read_original_detail(run,proof,rows,jobs=args.jobs,cell=cell)
        out=args.out
        out.mkdir(parents=True,exist_ok=False)
        if sheet:
            from .sheet_views import save_pages
            results=save_pages(out,hits,data,total_hits=len(rows))
        else:
            results=[]
            for i,v in enumerate(hits):
                if v.image is not None:
                    v.image.save(out/f'{i}.png')
                results.append(dict(id=v.id,t=v.requested,status=v.reason or 'ok'))
        target=out/('pages.json' if sheet else 'frames.json')
        bound(run,args.draft_ref)
        write_json(target,dict(draft_ref=args.draft_ref,frames=results))
        if any(r.get('required') and s['status']!='ok' for r,s in zip(rows,results,strict=True)):
            raise ValueError()
        return target
    except Exception:
        raise ValueError('Draft detail unavailable. Check the bound draft, time and crop.') from None
