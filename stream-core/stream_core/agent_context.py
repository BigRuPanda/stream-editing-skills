"""Small projections of the current run. Never start or resume agents here."""
from bisect import bisect_right
from collections import defaultdict
from fractions import Fraction
import math
import re
from pathlib import Path

from . import read_json, review, roles
from .time_bounds import preview_span, covered_end
from .media_identity import file_identity
from .batch_cache import cached_json, once
from .recheck import review_grid
from .run import check_input, open_run
from .events import observations
from .speakers import index_words


RUN_FIELDS = frozenset(('run_id', 'format', 'fps', 'duration', 'analysis_source', 'analysis_track',
                        'analysis_video_index', 'analysis_audio_index', 'config'))
INPUT_FIELDS = frozenset(('channel', 'footer_file', 'audio_library', 'webcam_mode', 'requirements'))


def _inputs(run, meta):
    from .materials import inputs
    return inputs(run,meta)


def _fields(meta, data, fields):
    result = {}
    for key in fields:
        if key in RUN_FIELDS:
            group, name = meta, key
        elif key in INPUT_FIELDS:
            group, name = data, key
        elif key.startswith('paths.') and key.count('.') == 1 and key[6:]:
            group, name = data.get('paths', {}), key[6:]
        else:
            raise ValueError(f'Unsupported agent field: {key}')
        if name in group:
            value = group[name]
            if value is not None and not isinstance(value, (str, int, float)):
                if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
                    raise ValueError(f'Expected a scalar or list of strings: {key}')
            result[key] = value
    return result


def parameters(run: Path, fields: list[str]) -> dict:
    run = Path(run)
    meta = open_run(run)
    return _fields(meta, _inputs(run, meta), fields)


SECTIONS = ('inputs','speech','speakers','events','candidates','decisions')
UNKNOWN = {'role': 'unknown', 'status': 'unclear'}


def _paths(run, values):
    if isinstance(values, (Path, str)):
        values = [values]
    return list(dict.fromkeys((run / value).resolve() for value in (values or [])))


def _windows(spans, meta):
    merged = []
    for a, b in sorted(preview_span(a,b,meta["duration"]) for a,b in spans):
        if not (math.isfinite(a) and math.isfinite(b) and 0 <= a < b <= meta['duration'] + .02):
            raise ValueError('Window outside the source')
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(b, merged[-1][1]))
        else:
            merged.append((a,b))
    return merged


def _hits(a, b, windows):
    # Windows are sorted, disjoint slices of the original source.
    first=bisect_right(windows,a,key=lambda span:span[1])
    for i in range(first,len(windows)):
        left,right=windows[i]
        if left > b:
            break
        if a == b and left <= a < right:
            yield i,a,b
        elif a < right and left < b:
            yield i,max(a,left),min(b,right)


def _intersections(a, b, windows):
    for _,left,right in _hits(a,b,windows):
        yield left,right


def _covers(docs, windows, *, duration=None, tick=None):
    coverage = []
    for doc in docs:
        ranges = doc.get('ranges')
        if ranges is None and 'window' in doc:
            ranges = [doc['window']]
        if ranges is None and 'duration' in doc:
            start = doc.get('offset',0)
            ranges = [{'in':start, 'out':start+doc['duration']}]
        for r in ranges or []:
            end=r.get('out',r.get('end'))
            coverage.append((r.get('in',r.get('start')),end))
    if coverage and duration is not None:
        last=max(range(len(coverage)),key=lambda i:coverage[i][1])
        a,b=coverage[last]
        coverage[last]=(a,covered_end(b,duration,tick))
    coverage.sort()
    for lo,hi in windows:
        for a,b in coverage:
            if a > lo+1e-6:
                break
            lo=max(lo,b)
        if lo < hi-1e-6:
            return False
    return True


def _check_doc(meta, registered, path, key, doc):
    if doc.get('run_id',meta['run_id']) != meta['run_id'] or doc.get('source_id',meta['source_id']) != meta['source_id']:
        raise ValueError('Material belongs to another run')
    if 'run_id' not in doc and path not in registered:
        raise ValueError(f'Unregistered {key} for this run: {path}. Add to agent-inputs.json paths.{key}')
    if 'source' in doc or 'audio_track' in doc:
        check_input(meta,doc.get('source',meta['analysis_source']),doc.get('audio_track',meta['analysis_track']))
    if key=='asr' and not {'source','audio_track','segments'} <= doc.keys():
        raise ValueError('ASR must identify the source and audio track')


def primary_sources(run: Path, meta: dict, params: dict) -> list[Path]:
    """Prefer one bound source. Never combine revisions by filename or mtime."""
    groups=params.get('paths',{})
    index=run/'speaker-summary.json'
    if index.exists():
        summary=read_json(index)
        source=Path(summary['asr']).resolve()
        if summary['run_id']!=meta['run_id'] or file_identity(source)!=summary['asr_id']:
            raise ValueError('Stale speaker transcript. Refresh speakers.')
        sources=[source]
    else:
        sources=_paths(run,groups.get('asr_primary'))
        if len(sources)>1:
            raise ValueError('Choose a single paths.asr_primary or use --asr')
    windows=_paths(run,groups.get('asr_windows'))
    if not sources and not windows:
        windows=_paths(run,groups.get('asr'))
    windows=[path for path in windows if path not in sources]
    if len(windows)>1:
        intervals=[]
        for path in windows:
            ranges=cached_json(path).get('ranges')
            if not ranges:
                raise ValueError('Missing ASR ranges. Specify --asr')
            intervals.extend((r['in'],r['out'],path) for r in ranges)
        last=None
        for a,b,path in sorted(intervals):
            if last is not None and a<last-1e-6:
                raise ValueError('Overlapping ASR windows. Set paths.asr_primary or --asr')
            last=b
    return sources+windows


def _primary_docs(run,meta,params,refs,windows):
    if refs.get('asr'):
        return list(_documents(run,meta,params,refs,'asr'))
    docs=[]
    for path in primary_sources(run,meta,params):
        if _covers(docs,windows,duration=meta['duration'],tick=1/16000):
            break
        [doc]=_documents(run,meta,params,{'asr':[path]},'asr')
        if docs:
            ranges=[(r['in'],r['out']) for d in docs for r in d.get('ranges',[])]
            def outside(word):
                return not any(a<word['end'] and word['start']<b for a,b in ranges)
            segments=[]
            for seg in doc['segments']:
                if seg.get('words'):
                    keep=[w for w in seg['words'] if outside(w)]
                    if keep:
                        segments.append(dict(seg,words=keep))
                elif outside(seg):
                    segments.append(seg)
            doc=dict(doc,segments=segments)
        docs.append(doc)
    return docs


def _documents(run, meta, params, refs, key):
    registered=set(_paths(run,params.get('paths',{}).get(key)))
    if key=='asr':
        for group in ('asr_primary','asr_windows','asr_rechecks'):
            registered.update(_paths(run,params.get('paths',{}).get(group)))
    paths=_paths(run,refs.get(key) or params.get('paths',{}).get(key))
    # Older speaker indexes bind a single verified transcript without a sidecar.
    summary=run/'speaker-summary.json'
    if key=='asr' and summary.is_file() and not registered.issuperset(paths):
        index=read_json(summary)
        source=Path(index['asr']).resolve()
        if source in paths and index['run_id']==meta['run_id'] and file_identity(source)==index['asr_id']:
            registered.add(source)
    for path in paths:
        if not path.is_file():
            raise FileNotFoundError(path)
        doc=cached_json(path)
        if key=='events':
            check_input(meta,doc['source'],doc.get('audio_track',doc.get('analysis',{}).get('audio',{}).get('track')))
        _check_doc(meta,registered,path,key,doc)
        yield doc


def _indexed(doc):
    # Retain the document with the index so its id cannot be recycled in this batch.
    return once(('asr-words', id(doc)),lambda:(doc,tuple(index_words(doc))))[1]


def _word_key(w):
    return w['start'],w['end'],w.get('text','').strip()


def _voice_index(run, meta, windows):
    """IDs such as w1 are local. Only resolve roles on the verified global ASR."""
    path=run/'speaker-summary.json'
    if not path.exists():
        return {},[],None
    summary=read_json(path)
    src=Path(summary['asr'])
    card=roles.load_card(run,meta)
    doc=cached_json(src)
    if file_identity(src)!=summary['asr_id'] or doc.get('run_id',meta['run_id'])!=meta['run_id']:
        raise ValueError('Changed or foreign speaker transcript')
    check_input(meta,doc['source'],doc['audio_track'])
    by_word=defaultdict(list)
    for w in _indexed(doc):
        if any(_intersections(w['start'],w['end'],windows)):
            by_word[_word_key(w)].append(w)
    turns=[t for t in doc.get('speaker_turns',[]) if any(_intersections(t['start'],t['end'],windows))]
    return by_word,turns,card


def _voice(w, index, left, right):
    matches, turns, card=index
    candidates=matches.get(_word_key(w),[])
    match=candidates[0] if len(candidates)==1 else None
    local=(w if card is None else match) or {}
    active=[(max(t['start'],left),min(t['end'],right),t['speaker']) for t in turns
            if t['start']<right and left<t['end']]
    overlap=bool(local.get('speaker_overlap')) or any(
        p!=q and a<d and c<b for a,b,p in active for c,d,q in active)
    ids={t[2] for t in active} if overlap or not local.get('speaker') else set()
    if local.get('speaker'):
        ids.add(local['speaker'])
    decisions=[UNKNOWN]
    if match and match['id'] in card['words']:
        decisions=[{k:x[k] for k in ('role','status','person_id') if k in x}
                   for x in roles.resolve(card,match['id'])]
    known=all(d.get('role')!='unknown' and d.get('status')=='confirmed' for d in decisions)
    if overlap and len(decisions)<max(2,len(ids)):
        known=False
    return dict(speaker_ids=sorted(ids),roles=decisions,overlap=overlap,
                status='confirmed' if known else 'unknown')


def speech_rows(docs, windows, voice=None, *, retained_only=False, parts=False):
    """Emit word evidence, or neutral phrases grouped only within one segment and cut."""
    seen=set()
    rows=[]
    previous=None
    for doc in docs:
        local_voice=voice
        if voice is not None and voice[2] is None:
            local_voice=({},doc.get('speaker_turns',[]),None)
        for w in _indexed(doc):
            a,b,text=_word_key(w)
            if (a,b,text) in seen:
                continue
            seen.add((a,b,text))
            segment=doc['segments'][w['segment']]
            for cut,left,right in _hits(a,b,windows):
                # Untimed words in a partially kept segment can reveal deleted speech.
                partial=(retained_only or not segment.get('words')) and (left>a or right<b)
                row={'in':left,'out':right,'text':'' if partial else text}
                if partial:
                    row['missing']=True
                if voice is not None:
                    row.update(_voice(w,local_voice,left,right))
                if parts:
                    row['_part']=(cut,id(doc),w['segment'])
                if retained_only:
                    row['cut']=cut
                    group=(cut,id(doc),w['segment'],w.get('speaker'))
                    if (not partial and previous==group and rows and not rows[-1].get('missing')
                            and 0<=left-rows[-1]['out']<=.6):
                        rows[-1]['text']+=' '+text
                        rows[-1]['out']=right
                        continue
                    previous=group
                rows.append(row)
    return sorted(rows,key=lambda x:(x['in'],x['out']))


def _scene(run, meta, refs):
    key,version=refs.get('scene'),refs.get('version')
    if not isinstance(key,str) or not re.fullmatch(r'[\w.-]+',key) or key in ('.','..') or type(version)!=int:
        raise ValueError('Supply --scene and --version together')
    card=read_json(run/'roles.json')
    scene=card.get('scenes',{}).get(key)
    if any(card.get(k)!=meta[k] for k in ('run_id','source_id','audio_track')) or not scene or scene['version']!=version:
        raise ValueError('Stale or unknown scene')
    return scene


def _decisions(run, meta, params, refs, windows, scene):
    key=refs['scene']
    path=run/'review'/(key+'.json')
    if not path.is_file():
        return [],False
    record=read_json(path)
    if record.get('id')!=key or record.get('run_id')!=meta['run_id'] or record.get('version')!=refs['version']:
        raise ValueError('Review belongs to another scene version')
    approved=record.get('approved',[])
    if record.get('status')!='ok' or not approved or approved[-1] not in ('selection','draft','final'):
        return [],False
    stage=approved[-1]
    spans=review.spans_of(scene['spans'])
    plans=list(_documents(run,meta,params,refs,'plan'))
    plan=None
    if plans:
        [plan]=plans
        [item]=[x for x in plan.get('episodes',plan.get('clips',[plan])) if x.get('id','draft')==key]
        if 'version' in item and item['version']!=refs['version']:
            raise ValueError('Wrong plan version')
        cuts=item.get('keep',item.get('cuts'))
        if not cuts:
            return [],False
        spans=review.spans_of(cuts)
        if stage!='selection':
            fps=review_grid(meta)
            spans=[tuple(float(round(Fraction(str(t))*fps)/fps) for t in pair) for pair in spans]
    state=review.check_review(run,key,spans,stage,plan=plan)
    if state['status']!='ok' or state.get('approved')!=approved:
        return [],False
    selected=[]
    for row in state['decisions']:
        if not isinstance(row,dict):
            continue
        i=row.get('edge')
        if type(i)==int and 0<=i<=len(spans):
            stamps=([spans[i-1][1]] if i else [])+([spans[i][0]] if i<len(spans) else [])
            matches=any(a<=t<b for a,b in windows for t in stamps)
        elif 'in' in row and 'out' in row:
            matches=any(_intersections(row['in'],row['out'],windows))
        else:
            continue
        if matches:
            selected.append({k:row[k] for k in ('edge','in','out','decision','evidence') if k in row})
    return selected,True


def _event_rows(docs, windows):
    seen=set()
    rows=[]
    for doc in docs:
        for event in observations(doc['timeline']):
            kind=event['kind']
            evidence=event.get('evidence')
            if not isinstance(evidence,dict):
                evidence={}
            tag=event.get('id')
            if tag is not None and tag in seen:
                continue
            a=event['start']
            for start,end in _intersections(a,event.get('end',a),windows):
                row=dict(start=start,end=end,kind=kind)
                for k in ('id','confidence','box','kinds'):
                    if k in event:
                        row[k]=event[k]
                for k in ('report','source_time','message_count','peak_dbfs','rms_dbfs','trigger'):
                    if k in evidence:
                        row[k]=evidence[k]
                if 'id' in evidence:
                    row['observation']=evidence['id']
                rows.append(row)
                if tag is not None:
                    seen.add(tag)
    return sorted(rows,key=lambda x:x['start'])


def extract(run: Path, spans: list[tuple], sections: list[str], refs: dict) -> dict:
    run=Path(run).resolve(strict=True)
    meta=open_run(run)
    params=_inputs(run,meta)
    wanted=set(sections)
    windows=_windows(spans,meta)
    if not wanted or wanted.difference(SECTIONS) or (not windows and wanted!={'inputs'}):
        raise ValueError('Specify sections and source intervals')
    result={'complete':True}
    if any(a<0 or b>meta['duration'] for a,b in spans):
        result.update(requested_spans=list(map(list,spans)), applied_spans=list(map(list,windows)))
    missing=[]
    if 'inputs' in wanted:
        keys=refs.get('fields') or []
        if not keys:
            raise ValueError('Choose --fields for inputs')
        result['inputs']=_fields(meta,params,keys)
        missing.extend(k for k in keys if k not in result['inputs'])
    if 'decisions' in wanted or refs.get('scene') is not None or refs.get('version') is not None:
        scene=_scene(run,meta,refs)
        if 'decisions' in wanted:
            result['decisions'],ready=_decisions(run,meta,params,refs,windows,scene)
            if not ready:
                missing.append('decisions')
    if wanted & {'speech','speakers'}:
        docs=_primary_docs(run,meta,params,refs,windows)
        voice=_voice_index(run,meta,windows) if 'speakers' in wanted else None
        rows=speech_rows(docs,windows,voice,parts=refs.get('_parts',False))
        # One annotated transcript when both are requested.
        key='speech' if 'speech' in wanted else 'speakers'
        result[key]=rows
        if not _covers(docs,windows,duration=meta["duration"],tick=1/16000) or any(row.get('missing') for row in rows):
            missing.append('speech')
        if voice and any(row['status']=='unknown' for row in rows):
            missing.append('speakers')
    if 'events' in wanted:
        docs=list(_documents(run,meta,params,refs,'events'))
        result['events']=_event_rows(docs,windows)
        if not _covers(docs,windows):
            missing.append('events')
    if 'candidates' in wanted:
        docs=list(_documents(run,meta,params,refs,'candidates'))
        rows=[]
        for doc in docs:
            for c in doc['candidates']:
                for a,b in _intersections(c['in'],c['out'],windows):
                    rows.append({'in':a,'out':b,'word':c['word'],**({'confidence':c['confidence']} if 'confidence' in c else {})})
        result['candidates']=sorted(rows,key=lambda c:c['in'])
        if not docs or not _covers(docs,windows):
            missing.append('candidates')
    if missing:
        result.update(complete=False,missing=sorted(set(missing)))
    return result


def draft_speech(run: Path, asr: list[Path], cuts: Path, out: Path) -> Path:
    """Only the current draft's verified transcripts enter this export."""
    import csv
    from .sheets import _cuts

    meta=open_run(run)
    docs=list(_documents(run,meta,_inputs(run,meta),{'asr':asr},'asr'))
    mapping=_cuts(cuts)
    spans=[(a,b) for _,_,a,b in mapping]
    indexed=defaultdict(list)
    if all(b<=c for (_,b),(c,_) in zip(spans,spans[1:])):
        for row in speech_rows(docs,spans,retained_only=True):
            indexed[row['cut']].append(row)
    else:
        # Keep distinct draft positions for any repeated or reordered source ranges.
        for i,span in enumerate(spans):
            indexed[i]=speech_rows(docs,[span],retained_only=True)
    with out.open('x',encoding='utf-8',newline='') as f:
        writer=csv.writer(f,delimiter='\t',lineterminator='\n')
        writer.writerow(['draft_in','draft_out','source_in','source_out','status','text'])
        for i,(draft_start,draft_end,left,right) in enumerate(mapping):
            rows=indexed[i]
            if not _covers(docs,[(left,right)],duration=meta['duration'],tick=1/16000):
                rows.insert(0,{'in':left,'out':right,'text':'','missing':True})
            for row in rows:
                a,b=row['in'],row['out']
                if b<=a:
                    continue
                times=(draft_start+(a-left),min(draft_end,draft_start+(b-left)),a,b)
                writer.writerow([*(f'{t:.6f}' for t in times),
                                 'check' if row.get('missing') else 'ok',' '.join(row['text'].split())])
    return out
