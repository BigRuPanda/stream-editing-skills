"""Shift only suspect windows. Keep all conflicting observations for the reviewer."""
from collections import defaultdict
from contextlib import nullcontext
from fractions import Fraction
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from . import read_json,write_json
from .run import open_run,check_input
from .speakers import index_words
from .transcribe import save_transcript
from .onnx_speech import GigaAMSession,MODEL_ID
from .pauses import assess_on_grid,rounded_contact,crossing_edges,REPEAT_REASONS


def repeat(run: Path, spans: list[tuple], config: Path, *, device="cuda",
           session: GigaAMSession | None = None, fresh=None) -> list[Path]:
    m=open_run(run)
    if Path(config).resolve()!=Path(m['config']):
        raise ValueError("Wrong ASR config")
    intervals=[]
    for a,b in sorted(spans):
        if not 0<=a<b<=m['duration']+.02:
            raise ValueError('Invalid ASR span')
        a,b=max(0,a-2),min(m['duration'],b+2)
        if intervals and a<=intervals[-1][1]:
            intervals[-1]=(intervals[-1][0],max(intervals[-1][1],b))
        else:
            intervals.append((a,b))
    files=[]
    source=Path(m['analysis_source'])
    guard=getattr(session,'repeat_lock',nullcontext())
    from .device_fallback import run_speech_step
    from contextlib import ExitStack
    with guard, ExitStack() as stack:
        sessions={device:session} if session is not None else {}
        for a,b in intervals:
            key=json.dumps([m['run_id'],m['source_id'],m['analysis_track'],a,b,MODEL_ID,True,m['config_hash']])
            dest=run/'shifted'/(fresh or '')/(hashlib.sha256(key.encode()).hexdigest()+'.json')
            def transcribe(mode):
                if mode not in sessions:
                    sessions[mode]=stack.enter_context(GigaAMSession(config,mode))
                active=sessions[mode]
                active.bind_repeat(m['run_id'],config,m['config_hash'],mode)
                args=SimpleNamespace(output=dest,plan=None,start=a,duration=b-a,ffmpeg=None,
                                     audio_track=m['analysis_track'],shift_windows=True)
                return save_transcript(args,source,session=active)
            if not dest.is_file():
                run_speech_step(run,'repeat',[a,b],device,transcribe)
            doc=read_json(dest)
            check_input(m,doc['source'],doc['audio_track'])
            files.append(dest)
    return files


def combine(primary: dict, shifted: list[dict]) -> list[dict]:
    result=[]
    previous=defaultdict(list)
    for index,data in enumerate([primary,*shifted]):
        used=set()
        added=[]
        for w in index_words(data):
            key=w['text'].casefold().strip()
            matches=[]
            for n in previous[key]:
                if n in used:
                    continue
                old=result[n]
                overlap=min(old['end'],w['end'])-max(old['start'],w['start'])
                if overlap>0 and overlap>=.5*min(old['end']-old['start'],w['end']-w['start']):
                    matches.append((overlap,n))
            ref=dict(pass_index=index,word_id=w['id'],start=w['start'],end=w['end'])
            if matches:
                _,n=max(matches)
                result[n]['observations'].append(ref)
                used.add(n)
            else:
                added.append((key,len(result)))
                result.append({**w,'observations':[ref]})
        for key,n in added:
            previous[key].append(n)
    return sorted(result,key=lambda w:w['start'])


def review_grid(manifest):
    return 60 if manifest['format']=='shorts' else Fraction(manifest['fps'])


def repeat_spans(cuts, handles, rows, events, duration):
    selected=list(handles)
    for row in rows:
        a,b=row['in'],row['out']
        if REPEAT_REASONS.intersection(row['reasons']):
            if b-a<=30 or 'pause' in row['reasons']:
                selected.append((a,b))
            else:
                selected.extend([(a,a+.5),(b-.5,b)])
    points=[t for pair in cuts for t in pair if 0<t<duration]
    for t in sorted(crossing_edges(events,points)):
        selected.append((max(0,t-.5),min(duration,t+.5)))
    return selected


def review_audio(run,asr,gaps,events,device='cuda',*,session: GigaAMSession | None = None):
    m=open_run(run)
    check_input(m,asr['source'],asr['audio_track'])
    roles=read_json(run/'roles.json') if (run/'roles.json').is_file() else {}
    rows=assess_on_grid(asr,gaps,events,roles,review_grid(m))
    selected=repeat_spans(gaps,[],rows,events,m['duration'])
    paths=repeat(run,selected,Path(m['config']),device=device,session=session) if selected else []
    combined=combine(asr,[read_json(p) for p in paths])
    result=dict(run_id=m['run_id'],pauses=rows,shifted=list(map(str,paths)),
                changes=[w for w in combined if any(x['pass_index'] for x in w['observations'])])
    write_json(run/'pause-review.json',result)
    return result

def review_edges(run: Path, cuts: list[tuple], handles: list[tuple], asr: dict, events: list[dict],
                 *, device="cuda", session: GigaAMSession | None = None, fresh=None) -> dict:
    m=open_run(run)
    check_input(m,asr["source"],asr["audio_track"])
    duration=m['duration']
    if not cuts or any(not 0<=a<b<=duration+.02 for a,b in cuts) or any(b>c for (_,b),(c,_) in zip(cuts,cuts[1:])):
        raise ValueError("Invalid source cuts")
    gaps=[(b,c) for (_,b),(c,_) in zip(cuts,cuts[1:]) if b<c]
    roles=read_json(run/'roles.json') if (run/'roles.json').is_file() else {}
    fps=review_grid(m)
    rows=assess_on_grid(asr,gaps,events,roles,fps)
    selected=repeat_spans(cuts,handles,rows,events,duration)
    margin=5/60
    primary=list(index_words(asr))
    for point in {t for c in cuts for t in c if 0<t<duration}:
        if any(w['start']<point<w['end'] and rounded_contact(w,point,fps) is None for w in primary):
            selected.append((max(0,point-.5),min(point+.5,duration)))
    paths=repeat(run,selected,Path(m['config']),device=device,session=session,**({'fresh':fresh} if fresh else {})) if selected else []
    docs=[asr]+[read_json(f) for f in paths]
    from .agent_context import _covers
    def covered(a,b):
        return _covers(docs,[(a,b)],duration=duration,tick=1/16000)

    items=combine(asr,docs[1:])
    checks=[]
    for n in range(len(cuts)+1):
        a=cuts[n-1][1] if n else None
        b=cuts[n][0] if n<len(cuts) else None
        points=[t for t in (a,b) if t is not None and 0<t<duration]
        reasons=set()
        found=[]
        if a!=b:
            missing=any(not covered(max(0,t-.5),min(duration,t+.5)) for t in points)
            if a is not None and b is not None:
                pause=next(x for x in rows if x['in']==a and x['out']==b)
                if (b-a<=2 or "pause" in pause['reasons']) and not covered(a,b):
                    missing=True
                if set(pause['reasons'])-{'no_evidence','idle'}:
                    reasons.add("event")
            if missing:
                reasons.add('incomplete')
            for w in items:
                for ref in w['observations']:
                    x,y=ref['start'],ref['end']
                    if any(x<t<y for t in points):
                        reason="crosses-edge"
                    elif a is not None and b is not None and x<b and y>a:
                        reason="inside-gap"
                    elif any(min(abs(t-x),abs(t-y))<=margin for t in points):
                        reason="near-edge"
                    else:
                        continue
                    reasons.add(reason)
                    found.append({**ref,"text":w["text"],"reason":reason})
                    break
        checks.append(dict(source_out=a,source_in=b,status='continuous' if a==b else 'review' if reasons else 'clear',
                           reasons=sorted(reasons),words=found))
    handle_words=[w for w in items if any(w['start']<b and w['end']>a for a,b in handles)]
    return dict(run_id=m['run_id'],cuts=cuts,handles=handles,checks=checks,pauses=rows,shifted=list(map(str,paths)),
                handle_words=handle_words,incomplete_handles=[(a,b) for a,b in handles if not covered(a,b)])


def current_review(run,key):
    name=hashlib.sha256(key.encode()).hexdigest()
    return Path(run)/'edges'/'current'/(name+'.json')


def work_at(run,key,plan):
    from .materials import lookup
    selected=lookup(run,key,'work')
    if selected and (not plan or Path(plan).resolve()!=Path(selected['path'])):
        raise ValueError('Superseded map: use the currently selected work snapshot')
    return selected['ref'] if selected else None


def begin_review(run, key, *, plan=None, expected=None):
    """Open a new attempt after validating its inputs."""
    from uuid import uuid4
    from .roles import locked
    pending=dict(status='incomplete',attempt=uuid4().hex)
    with locked(run):
        if work_at(run,key,plan)!=expected:
            raise ValueError('Map changed before audit')
        write_json(current_review(run,key),pending)
    return pending


ALGORITHM = 'edges-v3-local'


def preflight(args, cuts, handles, key):
    """No mutation until all the caller's inputs have been validated."""
    from .review import evidence_digest, input_digest, plan_parts, digest
    from .roles import load_card
    from .agent_context import _documents, _inputs, _covers
    from .media_identity import file_identity
    m = open_run(args.run)
    check_input(m,args.source,args.audio_track)
    if not args.asr or not cuts:
        raise ValueError("Supply cuts and --asr with --run")
    digest(cuts)
    if any(not 0<=a<b<=m['duration']+.02 for a,b in [*cuts,*handles]):
        raise ValueError("Invalid source intervals")
    paths = list(dict.fromkeys(Path(p).resolve(strict=True) for p in args.asr))
    extra=getattr(args,'events',None)
    dependencies = [*paths,*(getattr(args,'candidates',None) or [])]
    if extra:
        dependencies.append(extra.resolve(strict=True))
    if getattr(args,'plan',None):
        dependencies.append(Path(args.plan))
    stamps = {path:file_identity(path) for path in dependencies}
    params = _inputs(args.run,m)
    refs = dict(asr=paths)
    docs = list(_documents(args.run,m,params,refs,'asr'))
    windows = [(max(0,t-.5),min(m['duration'],t+.5)) for pair in cuts for t in pair if 0<t<m['duration']]
    windows.extend((b,c) for (_,b),(c,_) in zip(cuts,cuts[1:]) if b<c<=b+2)
    if not _covers(docs, windows, duration=m["duration"], tick=1/16000) or any('ranges' not in doc for doc in docs):
        raise ValueError('gigaam: missing coverage near the proposed cuts')
    plan = str(Path(args.plan).resolve(strict=True)) if getattr(args,'plan',None) else None
    data = read_json(Path(plan)) if plan else None
    if data and data.get('run_id',m['run_id'])!=m['run_id']:
        raise ValueError('Wrong plan run')
    audio,geometry = plan_parts(data,key,fps=review_grid(m))
    card = load_card(args.run,m) if (args.run/'roles.json').is_file() else {}
    scene = card.get('scenes',{}).get(key,{})
    version = scene.get('version')
    from .events import prepare_events,validated_events
    if extra:
        list(_documents(args.run,m,params,{'events':[extra]},'events'))
    path=prepare_events(args.run,[t for pair in cuts for t in pair],extra)
    stamps[path]=file_identity(path)
    events=validated_events(m,path)
    inputs = input_digest(m,cuts,handles,docs,events,card)
    if any(file_identity(path)!=stamp for path,stamp in stamps.items()):
        raise ValueError('Inputs changed during preflight')
    # A level edit changes the mix and its approval, not the speech near a cut.
    edge_audio=audio
    if data:
        from .gain import FIELDS
        def neutral(item):
            return {k:v for k,v in item.items() if k not in FIELDS}
        stripped=(dict(data,episodes=[neutral(item) for item in data['episodes']])
                  if 'episodes' in data else neutral(data))
        edge_audio=plan_parts(stripped,key,fps=review_grid(m))[0]
    from .materials import file_hash
    candidates=[file_hash(Path(f)) for f in (getattr(args,'candidates',None) or [])]
    basis = evidence_digest([ALGORITHM,m['run_id'],m['source_id'],m['config_hash'],MODEL_ID,
                             args.recheck_device,version,cuts,handles,inputs,edge_audio,candidates,path.stem])
    return dict(m=m,card=card,docs=docs,events=events,key=key,version=version,inputs=inputs,
                audio=audio,geometry=geometry,plan=plan,cuts=cuts,handles=handles,
                basis=basis,paths=paths,events_path=str(path),stamps=stamps)


def current_evidence(run, prepared):
    from .review import evidence_digest,input_digest
    p=prepared
    try:
        folder=edge_directory(run,p['key'],p['cuts'],p['handles'])
        report=read_json(folder/'cuts-review.json')
        if (report.get('basis')!=p['basis'] or report['scene_id']!=p['key']
                or read_json(current_review(run,p['key']))!=dict(status='complete',digest=evidence_digest(report))
                or report['incomplete_handles'] or len(report['checks'])!=len(p['cuts'])+1
                or any('incomplete' in row['reasons'] for row in report['checks'])):
            return None
        shifted=[read_json(Path(f)) for f in report['shifted']]
        if report['repeat_inputs']!=input_digest(p['m'],p['cuts'],p['handles'],shifted,[],{}):
            return None
        return report
    except (OSError,ValueError,TypeError,KeyError,AttributeError):
        return None


def review_files(args, cuts, handles, key, *, pending=None, draft_mode=None, compile_transitions=None,
                 prepared=None, force_cuts=False, session=None):
    from .roles import locked, load_card
    from .review import evidence_digest, input_digest
    from .media_identity import file_identity
    marker=current_review(args.run,key)
    p=prepared or preflight(args,cuts,handles,key)
    m,card,docs,events=p['m'],p['card'],p['docs'],p['events']
    version,plan,inputs,audio=p['version'],p['plan'],p['inputs'],p['audio']
    work_ref=work_at(args.run,key,plan)
    source=Path(m['analysis_source'])
    force_cuts=force_cuts or getattr(args,'force_cuts',False)
    if (p['key']!=key or p['cuts']!=cuts or p['handles']!=handles
            or any(file_identity(path)!=stamp for path,stamp in p['stamps'].items())):
        raise ValueError('Inputs changed after preflight')
    cached=None if pending or force_cuts else current_evidence(args.run,p)
    if (cached and cached.get('work_ref')==work_ref and cached['audio']==audio and cached['plan']==plan and cached['transcripts']==list(map(str,p['paths']))
            and cached['events']==p['events_path']):
        if not draft_mode:
            return cached
        if 'changes' in cached:
            from .draft_changes import load_changes
            try:
                current=load_changes(args.run,cached)
                same=current['map_hash']==evidence_digest(read_json(Path(plan)))
                if same and (current['mode']==draft_mode or draft_mode=='audit'):
                    extra=[edge_directory(args.run,key,cuts,handles)/'candidates.json'] if cached['shifted'] else []
                    if compile_transitions is None or compile_transitions(extra)==cached.get('preview_audio'):
                        return cached
            except (OSError,ValueError,TypeError,KeyError):
                pass
    if pending is None:
        pending=begin_review(args.run,key,plan=plan,expected=work_ref)
    primary={**docs[0],"segments":[s for d in docs for s in d["segments"]],
             "ranges":[r for d in docs for r in d["ranges"]]}
    opts={}
    if force_cuts:
        opts['fresh']=pending['attempt']
    if session is not None:
        opts['session']=session
    report=cached or review_edges(args.run,cuts,handles,primary,events,device=args.recheck_device,**opts)
    report.pop('changes',None)
    report.update(basis=p['basis'],algorithm=ALGORITHM,work_ref=work_ref)
    report.update(scene_id=key,scene_version=version,attempt=pending['attempt'],inputs=inputs,plan=plan,audio=audio,
                  events=p['events_path'],transcripts=list(map(str,p['paths'])),
                  shifted=[str(Path(p).resolve()) for p in report['shifted']])
    report['repeat_inputs']=input_digest(m,cuts,handles,[read_json(Path(p)) for p in report['shifted']],[],{})
    directory=edge_directory(args.run,key,cuts,handles)
    directory.mkdir(parents=True,exist_ok=True)
    candidates=None
    if report['shifted']:
        from .find_profanity import deduplicate,read_transcript
        candidates=[]
        for i,path in enumerate(report['transcripts']+report['shifted']):
            _,new=read_transcript(Path(path),i,set())
            candidates.extend(new)
    with locked(args.run):
        if work_at(args.run,key,plan)!=work_ref:
            raise ValueError('Map changed during audit')
        if any(file_identity(path)!=stamp for path,stamp in p['stamps'].items()):
            raise ValueError('Review input changed during computation')
        if card:
            fresh=load_card(args.run,m)
            if fresh['scenes'].get(key,{}).get('version')!=version:
                raise ValueError('Scene changed during edge review')
        if read_json(marker)!=pending:
            raise ValueError("Superseded edge review")
        if candidates is not None:
            write_json(directory/'candidates.json',dict(source=str(source),candidates=[c.as_record() for c in deduplicate(candidates)]))
        if draft_mode is not None:
            if compile_transitions is not None:
                compiled=compile_transitions([directory/'candidates.json'] if candidates is not None else [])
                report['preview_audio']=compiled
                report['transition_result']=compiled.get('audio_transition_report',[])
            from .draft_changes import register
            shifted=[read_json(f) for f in report['shifted']]
            register(args.run,m,report,docs+shifted,events,card,draft_mode)
        elif plan and m.get('format')=='shorts':
            from .edit_dependencies import components,impact
            file=directory/'cuts-review.json'
            old=read_json(file) if file.is_file() else {}
            report['components']=components(read_json(Path(plan)),key,m,base=Path(plan).parent)
            report['impact']=impact(old.get('components',{}),report['components'])
        write_json(directory/'attempts'/(pending['attempt']+'.json'),report)
        write_json(directory/'cuts-review.json',report)
        write_json(marker,dict(status='complete',digest=evidence_digest(report)))
    return report


def edge_directory(run,key,cuts,handles):
    def microseconds(rows):
        return [(round(float(a)*1000000),round(float(b)*1000000)) for a,b in rows]
    digest=hashlib.sha256(json.dumps([key,microseconds(cuts),microseconds(handles)]).encode()).hexdigest()
    return Path(run)/'edges'/digest


def episode_edges(episode,clips,fps):
    cuts=[(float(c["in"]/fps),float(c["out"]/fps)) for c in clips]
    handles=[(x['in'],x['out']) for t in episode.get('audio_transitions',[]) for x in t.get('handles',[])]
    return cuts,handles
