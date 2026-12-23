"""Scene-specific review gates. No speaker classifier can approve a mute exemption."""
import hashlib
import json
from pathlib import Path
import re
from . import read_json,write_json
from .material_select import check_editorial_fields
from .roles import load_card,locked
from .run import open_run,check_input
from .recheck import edge_directory,current_review,review_grid
from .media_identity import file_identity


def policy(decisions):
    return {'speaker_owner':'lead','automatic_exemptions':[],
            'credited_clip_request':len(decisions)==1 and decisions[0]['status']=='confirmed'
                    and decisions[0]['role'] in ('streamer','streamer_character')}


def draft_payload(scene: dict, draft: Path, cuts: Path, *, speech=None) -> dict:
    result=dict(id=scene['id'],version=scene['version'],draft=str(draft),cuts=str(cuts))
    if speech is not None:
        result['speech']=str(speech)
    return result


def _file(run,scene_id):
    if not re.fullmatch(r'[\w.-]+',scene_id) or scene_id in {'.','..'}:
        raise ValueError('Unsafe scene id')
    return Path(run)/'review'/(scene_id+'.json')


def spans_of(items,rate=1):
    return [(float(x['in']/rate),float(x['out']/rate)) for x in items]


def digest(spans):
    normalized=[]
    for a,b in spans:
        left,right=round(float(a)*1000000),round(float(b)*1000000)
        if not 0<=left<right or normalized and left<normalized[-1][1]:
            raise ValueError("Invalid reviewed spans")
        if normalized and normalized[-1][1]==left:
            normalized[-1][1]=right
        else:
            normalized.append([left,right])
    return hashlib.sha256(json.dumps(normalized).encode()).hexdigest()


def evidence_digest(report: dict) -> str:
    """Canonical JSON, including equivalent integer/float times on the edge grid."""
    def normalize(value):
        if isinstance(value,dict):
            return {k:normalize(v) for k,v in value.items()}
        if isinstance(value,(tuple,list)):
            return [normalize(v) for v in value]
        if isinstance(value,float):
            us=round(value*1000000)
            return us//1000000 if us%1000000==0 else us/1000000
        return value
    data=json.dumps(normalize(report),sort_keys=True,allow_nan=False,separators=(',',':'))
    return hashlib.sha256(data.encode()).hexdigest()


def _retained_censors(plan,scene,fps):
    """Use the same frame and sample boundaries as the highlights mix."""
    from fractions import Fraction
    from .audio import SAMPLE_RATE, retained_words, source_audio_spans
    clips=[]
    cursor=0
    for row in scene['keep']:
        start,end=(round(Fraction(str(row[k]))*fps) for k in ('in','out'))
        clips.append({'in':start,'out':end,'at':cursor})
        cursor+=end-start
    spans=source_audio_spans(clips,fps)
    words={entry['id']:entry['word'] for entry in plan.get('censors',[])}
    for entry in scene.get('censors',[]):
        key=entry['id']
        words[key]={**words[key],**entry['word']}
    events=[]
    for key,word in words.items():
        start,end=(round(Fraction(str(word[k]))*SAMPLE_RATE) for k in ('in','out'))
        events.append(dict(id=key,word_in=start,word_out=end,text=word.get('text')))
    return retained_words(spans,events)


def plan_parts(path,key,*,fps):
    if path is None:
        return None,None
    plan=path if isinstance(path,dict) else read_json(Path(path))
    [scene]=[s for s in plan.get('episodes',[plan]) if s.get('id','draft')==key]
    check_editorial_fields(plan, scene)
    rows=scene.get('cuts',scene.get('keep',[]))
    audio=dict(bounds=[(r['in'],r['out']) for r in rows],transitions=scene.get('audio_transitions',[]))
    from .edit_dependencies import AUDIO, TEXT
    visual={k:v for k,v in scene.items() if k not in TEXT and k!='audio_transitions'}
    for field in AUDIO-{'censors'}:
        if field in scene:
            audio[field]=visual.pop(field,None)
    audio['levels']=[{k:v for k,v in row.items() if k in AUDIO} for row in rows]
    if 'episodes' in plan and (plan.get('censors') or scene.get('censors')):
        visual.pop('censors',None)
        if words:=_retained_censors(plan,scene,fps):
            audio['censors']=words
    return evidence_digest(audio),evidence_digest(visual)


def check_parts(plan, key):
    """Keep content digests and overlap intervals, not a second editing plan."""
    if plan is None:
        return {}
    data=plan if isinstance(plan,dict) else read_json(Path(plan))
    [scene]=[s for s in data.get('episodes',[data]) if s.get('id','draft')==key]
    if 'episodes' in data:
        from .edit_dependencies import components
        return components(data,key,dict(fps=data.get('fps',60)),base=Path.cwd() if isinstance(plan,dict) else Path(plan).parent)
    rest=dict(scene)
    parts={}
    cuts = [(round(c['in']*60),round(c['out']*60)) for c in scene.get('cuts', [])]

    def spans(field,a,b):
        if not all(type(t) in (float,int) for t in (a,b)):
            return [(None,None)]
        lo,hi = round(a*60),round(b*60)
        if field=='privacy':
            return [(lo,hi)]
        mapped=[]
        at=0
        for start,end in cuts:
            if lo<end and hi>start:
                mapped.append((at+max(lo,start)-start,at+min(hi,end)-start))
            at+=end-start
        return mapped or [(None,None)]

    parts['clock']='edit-frames-60'
    for label,fields in [('captions',('captions',)),('pointers',('markers','arrows','highlights')),
                         ('masks',('privacy',)),('censorship',('censors','mutes')),
                         ('sound',('music','sfx','mix_gain_db'))]:
        rows=[]
        for field in fields:
            item=rest.pop(field,[])
            for value in (item if isinstance(item,list) else [item]):
                a,b=None,None
                if isinstance(value,dict):
                    a,b=value.get('in'),value.get('out')
                elif isinstance(value,list) and len(value)>=2:
                    a,b=value[:2]
                for left,right in spans(field,a,b):
                    rows.append([left,right,evidence_digest([field,value])])
        parts[label]=rows
    parts['visual']=plan_parts(rest,key,fps=60)[1]
    return parts


def changed_checks(before:dict, after:dict) -> set[str]:
    visual={'pointers','masks','captions'}
    if not before or not after or before.get('clock')!=after.get('clock'):
        return visual
    if 'values' in after:
        from .edit_dependencies import impact
        return set(impact(before,after)['changed']) or visual
    pending={k for k in after if before.get(k)!=after[k]}
    if 'visual' in pending:
        pending.remove('visual')
        pending.update(visual)
    else:
        overlays={'captions','masks','pointers'}
        for name in pending & overlays:
            old,new=before[name],after[name]
            changes=[r[:2] for r in old+new if r not in old or r not in new]
            for other in overlays-{name}:
                if any(a is None or x is None or a<y and x<b
                       for a,b in changes for x,y,_ in after[other]):
                    pending.add(other)
    return pending or visual


def input_digest(m,cuts,handles,docs,events,card,*,local=False):
    """Include gaps, edge coverage and transition audio, ignoring distant scenes."""
    from .roles import resolve
    left=min(a for a,b in [*cuts,*handles])-.5
    right=max(b for a,b in [*cuts,*handles])+.5
    def relevant(row):
        return row['start']<right and (row['start']>=left or row.get('end',row['start'])>left)
    transcripts=[]
    for doc in docs:
        check_input(m,doc['source'],doc['audio_track'])
        segments=[]
        for seg in doc['segments']:
            if seg.get('words'):
                words=[w for w in seg['words'] if relevant(w)]
                if words:
                    segments.append(seg if len(words)==len(seg['words']) else dict(words=words,speaker=seg.get('speaker')))
            elif relevant(seg):
                segments.append(seg)
        ranges=[(max(left,r['in']),min(right,r['out'])) for r in doc['ranges']
                if r['in']<right and r['out']>left]
        if not local or ranges or segments:
            transcripts.append(dict(segments=segments,ranges=ranges,model=doc.get('model')))
    roles=[(word,resolve(card,wid)) for wid,word in card.get('words',{}).items()
           if word['in']<right and word['out']>left]
    return evidence_digest(dict(track=m['analysis_track'],source=m['analysis_source'],roles=roles,
                                transcripts=transcripts,events=[e for e in events if relevant(e)]))


def _evidence(run,key,spans,handles,card,plan=None):
    from .events import validated_events
    m=open_run(run)
    report=read_json(edge_directory(run,key,spans,handles)/'cuts-review.json')
    fingerprint=evidence_digest(report)
    from .recheck import ALGORITHM
    if report.get('algorithm',ALGORITHM)!=ALGORITHM:
        raise ValueError('Outdated edge analysis')
    if (read_json(current_review(run,key))!=dict(status='complete',digest=fingerprint)
            or report['scene_id']!=key or report['scene_version']!=card['scenes'][key]['version']
            or report['run_id']!=m['run_id']
            or evidence_digest([spans,handles])!=evidence_digest([report['cuts'],report['handles']])):
        raise ValueError('Stale edge review. Repeat audit --only cuts or review-draft')
    if (report['incomplete_handles'] or len(report['checks'])!=len(spans)+1
            or any(c['status'] not in ('clear','continuous','review') or 'incomplete' in c['reasons']
                   for c in report['checks'])):
        raise ValueError("Missing source or audio coverage")
    docs=[read_json(Path(p)) for p in report['transcripts']]
    shifted=[read_json(Path(p)) for p in report['shifted']]
    events=validated_events(m,Path(report['events']))
    audio,geometry=plan_parts(plan if plan is not None else report['plan'],key,fps=review_grid(m))
    if (not docs or audio!=report['audio']
            or input_digest(m,spans,handles,docs,events,card)!=report['inputs']
            or input_digest(m,spans,handles,shifted,[],{})!=report['repeat_inputs']):
        raise ValueError("Stale scene inputs. Repeat audit --only cuts or review-draft")
    return report,fingerprint,geometry


_INVALID=(OSError,ValueError,TypeError,KeyError,IndexError,AttributeError,OverflowError)


def _state(run,scene_id,spans,stage,card,record,plan=None,*,recording=False):
    pending=[]
    scene=card["scenes"].get(scene_id)
    if not scene or record.get("version")!=scene["version"] or record.get('run_id')!=card['run_id']:
        pending.extend(['roles','cuts','captions','censorship'])
    elif digest(spans_of(scene['spans']))!=digest(spans) or record.get('span_hash')!=digest(spans):
        pending.extend(['bounds','cuts','captions','censorship'])
    if stage in ('draft','final') and not pending:
        try:
            report,fingerprint,geometry=_evidence(run,scene_id,spans,record['handles'],card,plan)
            if fingerprint!=record['evidence']:
                pending.append('cuts')
            decisions=record['decisions']
            if evidence_digest(decisions)!=record['decision_hash']:
                pending.append('decision')
            reviewed={d['edge'] for d in decisions if isinstance(d,dict) and type(d.get('edge')) is int
                      and d.get('decision') and d.get('evidence')}
            missing=[i for i,c in enumerate(report['checks']) if c['status']=='review' and i not in reviewed]
            if geometry!=record['geometry']:
                source=plan if plan is not None else report['plan']
                pending.extend(sorted(changed_checks(record.get('parts'),check_parts(source,scene_id))))
        except _INVALID:
            pending.append('cuts')
        else:
            if recording and missing:
                raise ValueError(f"Missing review of edge {missing[0]}")
            pending.extend(f"edge {i}" for i in missing)
    if stage not in record.get('approved',[]):
        pending.append(stage)
    if not record.get('decisions'):
        pending.append('decision')
    if stage=='final':
        movie=record.get('movie')
        if not movie or not Path(movie).is_file() or file_identity(Path(movie))!=record.get('movie_id'):
            pending.append('movie')
    return {**record,'pending':pending,'status':'incomplete' if pending else 'ok'}


def check_review(run: Path, scene_id: str, spans: list[tuple], stage: str, *, plan=None) -> dict:
    path=_file(run,scene_id)
    try:
        card=load_card(run,open_run(run))
        return _state(run,scene_id,spans,stage,card,read_json(path) if path.exists() else {},plan)
    except _INVALID:
        return dict(status='incomplete',pending=['inputs'])


def draft_binding(state):
    """Bind the final result to the original draft decision and geometry."""
    fields={k:state[k] for k in ('run_id','id','version','span_hash','evidence','geometry')}
    fields['decision']=state.get('draft_decision',state['decision_hash'])
    return evidence_digest(fields)


def _check_binding(state,output):
    if output.get('draft_binding')!=draft_binding(state):
        raise ValueError(f"{state['id']}: output does not match the approved draft")


def record_review(run: Path, scene: dict, stage: str) -> dict:
    from .acceptance import store_decision
    state=_record_review(run,scene,stage)
    return store_decision(run,state)


def _record_review(run: Path, scene: dict, stage: str) -> dict:
    check_editorial_fields(scene)
    if stage not in ('selection','draft','final'):
        raise ValueError("Invalid review stage")
    m=open_run(run)
    with locked(run):
        card=load_card(run,m)
        key=scene['id']
        spans=spans_of(scene['spans'])
        path=_file(run,key)
        version=scene['version']
        if key not in card['scenes'] or version!=card['scenes'][key]['version']:
            raise ValueError('Register this version with the lead first')
        if digest(spans)!=digest(spans_of(card['scenes'][key]['spans'])):
            raise ValueError('Update changed scene boundaries first')
        old=read_json(path) if path.is_file() else {}
        same=old.get('version')==version and old.get('span_hash')==digest(spans) and old.get('run_id')==m['run_id']
        approved=old.get("approved",[]) if same else []
        binding={}
        snapshot=None
        if stage=='final':
            if (not same or old.get('status')!='ok' or _state(run,key,spans,'draft',card,old)['pending']
                    or evidence_digest(spans_of(scene.get('handles',[])))!=evidence_digest(old['handles'])):
                raise ValueError("Complete the current draft decision first")
            binding={k:old[k] for k in ('handles','evidence','geometry')}
            if old.get('draft_ref'):
                binding['draft_ref']=old['draft_ref']
            if 'parts' in old:
                binding['parts']=old['parts']
            binding['draft_decision']=old.get('draft_decision',old['decision_hash'])
        if stage=='draft':
            handles=spans_of(scene.get('handles',[]))
            try:
                report,fingerprint,geometry=_evidence(run,key,spans,handles,card)
            except _INVALID as exc:
                raise ValueError(f"Stale or incomplete edge review: {exc}") from exc
            from .recheck import work_at
            if work_at(run,key,report.get('plan'))!=report.get('work_ref'):
                raise ValueError('Review is for a different map')
            if scene.get('attempt') and report['attempt']!=scene['attempt']:
                raise ValueError('Wrong draft attempt')
            if 'changes' in report:
                from .draft_changes import review_inputs
                snapshot=review_inputs(run,report,scene)
                scene=dict(scene,decisions=snapshot['decisions'])
            binding=dict(handles=handles,evidence=fingerprint,geometry=geometry,
                         parts=check_parts(report['plan'],key))
        if snapshot:
            refs=[q['ref'] for q in snapshot['proofs'] if q.get('ref')]
            if refs:
                binding['draft_ref']=refs[-1]
        if binding.get('draft_ref'):
            from .acceptance import remaining_checks
            if remaining_checks(run,key,binding['draft_ref']):
                raise ValueError('Complete the required draft checks first')
        if stage == 'draft' and m['format'] == 'highlights':
            from .source_review import require_gap_review
            require_gap_review(run, key, report.get('work_ref'))
            if work_at(run, key, report.get('plan')) != report['work_ref']:
                raise ValueError(f'{key}: map changed during gap review')
        if stage in ('draft','final'):
            binding['decision_hash']=evidence_digest(scene['decisions'])
        order=['selection','draft','final']
        approved=[s for s in approved if order.index(s)<order.index(stage)]
        result=dict(id=key,spans=spans,version=version,map_version=card['version'],run_id=m['run_id'],span_hash=digest(spans),
                    approved=approved+[stage],decisions=scene["decisions"],**binding)
        if stage=='final':
            movie=Path(scene['movie']).resolve(strict=True)
            # A detached preview can lack a sibling map. The verification adapters
            # always check the selected output again, including Premiere job paths.
            path_to_map=movie.parent/'timeline.json'
            if path_to_map.is_file():
                timeline=read_json(path_to_map)
                [output]=[item for item in timeline.get('episodes',[timeline]) if item.get('id')==key]
                _check_binding(old,output)
            from .acceptance import checked_movie
            result.update(movie=str(movie),movie_id=file_identity(movie),**checked_movie(run,key,movie,version))
        result=_state(run,key,spans,stage,card,result,recording=True)
        if result['pending']:
            result['approved'].remove(stage)
        if old:
            write_json(path.parent/'history'/key/(str(len(list((path.parent/'history'/key).glob("*.json"))))+'.json'),old)
        write_json(path,result)
        if snapshot and not result['pending']:
            from .draft_changes import accept
            accept(run,snapshot)
        return result


def require_review(run,key,spans,stage,*,movie=None,source=None,track=None,portable=False,plan=None,output=None):
    if source is not None:
        m=open_run(run)
        original=Path(m["analysis_source"])
        if portable and Path(source).resolve()!=original and track==m["analysis_track"]:
            def checksum(path):
                with path.open('rb') as f:
                    return hashlib.file_digest(f,'sha256').digest()
            if checksum(Path(source))!=checksum(original):
                raise ValueError("Portable source differs from the reviewed media")
        else:
            check_input(m,source,track)
    state=check_review(run,key,spans,stage,plan=plan)
    if state['pending']:
        raise ValueError(f"{key}: review pending: {state['pending']}")
    if movie and Path(movie).resolve()!=Path(state['movie']):
        raise ValueError(f"{key}: wrong reviewed movie")
    if output is not None:
        _check_binding(state,output)
    return state
