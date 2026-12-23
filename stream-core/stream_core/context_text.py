"""Human-readable views over validated, source-clock data."""
from fractions import Fraction
from bisect import bisect_right
import re, math
import json
from . import agent_context as ctx
from .run import open_run


def phrase_rows(rows: list[dict]) -> list[dict]:
    phrases=[]
    previous=None
    for row in rows:
        signature=tuple(row.get(k) for k in ('_part','speaker_ids','roles','status','overlap'))
        if (phrases and signature==previous and not row.get('missing')
                and not phrases[-1].get('missing') and 0<=row['in']-phrases[-1]['out']<=.6):
            phrases[-1]['out']=row['out']
            phrases[-1]['text']+=' '+row['text']
        else:
            phrases.append({k:v for k,v in row.items() if not k.startswith('_')})
        previous=signature
    return phrases


def clock(t):
    ms=round(1000*t)
    return f"{ms//3600000:02}:{ms//60000%60:02}:{ms//1000%60:02}.{ms%1000:03}"


def render_context(data: dict, detail: str) -> str:
    if 'comparison' in data:
        return '\n'.join(str(item['source'])+'\n'+render_context(item['data'],detail)
                         for item in data['comparison'])
    result=[]
    if not data['complete']:
        result.append('complete=false missing='+','.join(data['missing']))
    if 'applied_spans' in data:
        result.append(f"Окна {data['requested_spans']} → {data['applied_spans']}")
    for side in data.get('edges',[]):
        result.append(f"#{side['edge']} {side['side']} {clock(side['time'])} [{side['in']:.3f}, {side['out']:.3f})")
    if 'matches' in data:
        result.append('Совпадений: '+str(len(data['matches'])))
    for key in ('speech','speakers'):
        rows=data.get(key,[])
        for r in phrase_rows(rows) if detail=='phrases' else rows:
            labels=list(r.get('speaker_ids',[]))
            for role in r.get('roles',[]):
                if role.get('role')!='unknown':
                    labels.append(str(role.get('person_id') or role['role']))
            if r.get('status')=='unknown':labels.append('?')
            if r.get('overlap'):labels.append('перекрытие')
            if r.get('missing'):labels.append('неполная реплика')
            result.append(f"{clock(r['in'])}–{clock(r['out'])} | {', '.join(labels)} | {r['text']}")
    for key in ('inputs','events','candidates','decisions'):
        if key in data:
            result.append(key+' '+json.dumps(data[key],ensure_ascii=False,separators=(',',':')))
    return '\n'.join(result) or 'Нет реплик в заданном интервале.'


def _padding(before,after):
    if not all(math.isfinite(x) and x>=0 for x in (before,after)):
        raise ValueError('Use nonnegative finite --before / --after seconds')


def search_rows(rows, *, texts, patterns, speakers, before, after):
    """Match only within a turn. Return hit times independently of padding."""
    _padding(before,after)
    try:
        queries=[re.compile(expr,re.I) for expr in [*(re.escape(t) for t in texts),*patterns]]
    except re.error as e:
        raise ValueError(f'Invalid --regex: {e}') from e
    if any(not q.pattern for q in queries):
        raise ValueError('Empty search expression')
    groups=[]
    for row in rows:
        if row.get('missing'):
            continue
        identifiers=set(row.get('speaker_ids',[]))
        identifiers.update(r.get('person_id') for r in row.get('roles',[]))
        if speakers and identifiers.isdisjoint(speakers):
            continue
        compatible=(groups and 0<=row['in']-groups[-1][-1]['out']<=.6 and all(
            row.get(k)==groups[-1][-1].get(k) for k in ('_part','speaker_ids','overlap','roles')))
        if not compatible:
            groups.append([])
        groups[-1].append(row)
    results=[]
    for group in groups:
        text=' '.join(r['text'] for r in group)
        starts=[]
        pos=0
        for row in group:
            starts.append(pos)
            pos+=len(row['text'])+1
        hits={(m.start(),m.end()) for q in queries for m in q.finditer(text) if m.end()>m.start()}
        if not queries:
            hits={(0,len(text))}
        for i,j in sorted(hits):
            first=group[bisect_right(starts,i)-1]
            last=group[bisect_right(starts,j-1)-1]
            a,b=first['in'],last['out']
            hit={'in':a,'out':b,'text':text[i:j],'speaker_ids':first.get('speaker_ids',[])}
            if results and a-before<=results[-1]['out']:
                results[-1]['out']=max(results[-1]['out'],b+after)
                results[-1]['matches'].append(hit)
            else:
                results.append({'in':a-before,'out':b+after,'matches':[hit]})
    return results


def edge_spans(plan,scene,indices,before,after,meta):
    from .review import spans_of
    from .recheck import review_grid
    from .time_bounds import preview_span
    _padding(before,after)
    items=plan.get('episodes',plan.get('clips',[plan]))
    found=[q for q in items if q.get('id')==scene['id']]
    if len(found)!=1 or found[0].get('version',scene['version'])!=scene['version']:
        raise ValueError('Missing, duplicate or stale scene in --plan')
    item=found[0]
    fps=review_grid(meta)
    def grid(items):
        return [(round(Fraction(str(a))*fps),round(Fraction(str(b))*fps)) for a,b in spans_of(items)]
    cuts=item.get('keep',item.get('cuts',[]))
    bounds=grid(cuts)
    if not bounds or bounds!=grid(scene['spans']) or any(
            not 0<=a<b<=meta['duration'] for a,b in spans_of(cuts)):
        raise ValueError('Plan cuts differ from the current scene or source')
    result=[]
    for i in range(len(bounds)+1) if indices is None else dict.fromkeys(indices):
        if not 0<=i<=len(bounds):
            raise ValueError(f'Choose --edge 0..{len(bounds)}')
        sides=[]
        if i:
            sides.append(('out',bounds[i-1][1]))
        if i<len(bounds):
            sides.append(('in',bounds[i][0]))
        for side,point in sides:
            t=float(point/fps)
            a,b=preview_span(t-before,t+after,meta['duration'])
            result.append({'edge':i,'side':side,'time':t,'in':a,'out':b})
    return result


def selection(args,run,refs,sections):
    searching=bool(args.find or args.regex or args.speaker)
    edges=args.all_edges or args.edge
    if not edges and not searching:
        if args.before is not None or args.after is not None:
            raise ValueError('Use --before/--after with a search or edge selection')
        return args.span,{}
    meta=open_run(run)
    before=2 if args.before is None else args.before
    after=2 if args.after is None else args.after
    spans=args.span or [(0,meta['duration'])]
    extra={}
    if edges:
        if args.span or not args.plan:
            raise ValueError('Select edges with --plan, --scene and --version, without --span')
        scene=ctx._scene(run,meta,refs)
        [plan]=ctx._documents(run,meta,ctx._inputs(run,meta),refs,'plan')
        sides=edge_spans(plan,scene,args.edge,before,after,meta)
        extra['edges']=sides
        spans=[(s['in'],s['out']) for s in sides]
    if searching:
        base=ctx.extract(run,spans,['speech','speakers'],dict(refs,_parts=True))
        hits=search_rows(base['speech'],texts=args.find,patterns=args.regex,speakers=args.speaker,
                         before=before,after=after)
        extra.update(matches=[m for h in hits for m in h['matches']],
                     missing=base.get('missing',[]))
        for key in ('requested_spans','applied_spans'):
            if key in base:
                extra[key]=base[key]
        spans=[(max(0,h['in']),min(meta['duration'],h['out'])) for h in hits]
    return spans,extra


def context_command(args,run):
    sections=args.only or ['speech','speakers']
    fmt=args.format or ('json' if args.out or args.only or args.detail=='full' else 'text')
    detail=args.detail or ('full' if fmt=='json' else 'phrases')
    refs={k:getattr(args,k) for k in ('fields','asr','events','candidates','plan','scene','version')}
    if args.scene and not args.plan:
        from pathlib import Path
        from .materials import lookup
        row=lookup(run,args.scene,'work')
        if row:
            if row.get('version') is not None and row['version']!=args.version:
                raise ValueError('Selected map is for another scene version')
            args.plan=refs['plan']=Path(row['path'])
    refs['_parts']=detail=='phrases'
    spans,extra=selection(args,run,refs,sections)
    def collect(paths):
        data=ctx.extract(run,spans,sections,dict(refs,asr=paths)) if spans or 'matches' not in extra else {'complete':True}
        missing=sorted(set(extra.get('missing',[])+data.get('missing',[])))
        data.update({k:v for k,v in extra.items() if k!='missing'})
        if missing:
            data.update(complete=False,missing=missing)
        if detail=='phrases' and fmt=='json':
            for key in ('speech','speakers'):
                if key in data:
                    data[key]=phrase_rows(data[key])
        return data
    data=collect(args.asr)
    if args.compare_asr:
        meta=open_run(run)
        paths=args.asr or ctx.primary_sources(run,meta,ctx._inputs(run,meta))
        comparison=[dict(source=[str(p) for p in paths],data=data)]
        for path in args.compare_asr:
            comparison.append(dict(source=[str(path)],data=collect([path])))
        data=dict(complete=all(c['data']['complete'] for c in comparison),comparison=comparison)
    text=(json.dumps(data,ensure_ascii=False,separators=(',',':'),allow_nan=False)
          if fmt=='json' or detail=='full' else render_context(data,detail))
    if args.out:
        with args.out.open('x',encoding='utf-8') as out:
            out.write(text+'\n')
        return args.out
    return text
