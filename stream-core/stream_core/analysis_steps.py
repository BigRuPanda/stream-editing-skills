"""Resumable speech analysis in one run, with independently usable outputs."""
from contextlib import ExitStack
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from . import read_json,write_json
from .run import open_run,initialize,check_input
from .materials import file_hash,update,register,digest
from .write_guard import exclusive
from .transcribe import save_transcript,source_sample,RATE,GigaAMSession
from .device_fallback import run_speech_step
from .find_profanity import read_transcript,deduplicate
from .media_identity import file_identity


def diarize(paths,output,meta):
    proc=subprocess.run([sys.executable,'-B','-m','stream_core.diarize',*paths,
                         '--runtime-config',meta['config'],'--output',output],
                        cwd=Path(__file__).parents[1],capture_output=True,encoding='utf8',errors='replace')
    if proc.returncode:
        raise RuntimeError(proc.stderr[-500:])


def summary(meta,source,output):
    from .speakers import summarize,index_words
    doc=read_json(source)
    result=summarize(doc,[],events=[])
    result.update(run_id=meta['run_id'],asr=str(source),asr_id=file_identity(source))
    refs={key for w in result['windows'] for key in w['utterance_ids']}
    rows=doc.get('speaker_utterances',list(index_words(doc)))
    result['excerpts']={f'u{i}':u for i,u in enumerate(rows,1) if f'u{i}' in refs}
    write_json(output,result)


def windows(duration,spans):
    end=source_sample(duration)
    if spans is None:
        return [[a/RATE,min(end,a+300*RATE)/RATE] for a in range(0,end,300*RATE)]
    rows=[]
    for span in spans:
        a,b=map(source_sample,(span['in'],span['out']) if isinstance(span,dict) else span)
        if not (0<=a<b<=end) or rows and a<source_sample(rows[-1][1]):
            raise ValueError('Windows must be in order and cannot overlap')
        rows.append([a/RATE,b/RATE])
    if not rows:
        raise ValueError('Empty ASR request')
    return rows


def analyze(run,request,notify):
    run=Path(run).resolve()
    if not (run/'run.json').exists():
        if not all(request.get(k) for k in ('source','runtime_config','format')):
            raise ValueError('New run needs --source --runtime-config --format')
        initialize(run,Path(request['source']),Path(request['runtime_config']),request['format'],
                   request.get('mode') or 'edit',request.get('audio_track') or 0)
    m=open_run(run)
    for k,target in [('source','source'),('runtime_config','config'),('mode','mode'),
                     ('format','format'),('audio_track','audio_track')]:
        v=request.get(k)
        if v is not None and (str(Path(v).resolve()) if target in ('source','config') else v)!=m[target]:
            raise ValueError(f'{k} changed. Choose a new run.')
    with exclusive(run/'analysis.lock'):
        saved=run/'analysis.json'
        old=read_json(saved) if saved.exists() else {}
        spans=request.get('spans')
        if isinstance(spans,(str,Path)):
            spans=read_json(Path(spans))
        ranges=windows(m['duration'],spans if spans is not None else old.get('windows'))
        identity=digest([m['run_id'],m['source_id'],m['analysis_track'],m['config_hash'],ranges])
        if old.get('key',identity)!=identity:
            raise ValueError('Analysis changed. Choose a new run.')
        state=dict(old,key=identity,windows=ranges)
        state.update(coverage='partial',completed=0)
        planned='full' if sum(round((b-a)*RATE) for a,b in ranges)==source_sample(m['duration']) else 'partial'
        state['errors']={}
        def status(step,value):
            state[step]=value
            write_json(saved,state)
            update(run,lambda data,j:j.update(analysis={k:v for k,v in state.items() if k not in ('key','windows')}))
        def ensure(path,kind,key,produce):
            receipt=path.with_suffix('.proof')
            proof=read_json(receipt) if receipt.exists() else {}
            token=digest([identity,kind,key])
            ready=proof.get('key')==token and path.is_file() and proof.get('sha256')==file_hash(path)
            if not ready:
                produce()
                doc=read_json(path)
                if kind in ('asr_windows','diarization'):
                    check_input(m,doc['source'],doc['audio_track'])
                    if not isinstance(doc['segments'],list):
                        raise ValueError('Invalid ASR')
                    if kind=='asr_windows' and doc.get('ranges')!=[dict(zip(('in','out'),key))]:
                        raise ValueError('Incomplete transcript')
                proof=dict(key=token,sha256=file_hash(path))
                write_json(receipt,proof)
            register(run,dict(path=path,kind=kind,**proof))
            if kind=='asr_windows' and not ready:
                notify(f'ASR {i+1}/{len(ranges)} {path.name}')
            return proof['sha256']
        status('asr','running')
        only=request.get('only')
        files=[]; keys=[]; hits=[]
        candidate_error=None
        with ExitStack() as stack:
            sessions={}
            for i,(a,b) in enumerate(ranges):
                path=run/'asr'/f'{i+1:04}.json'
                def recognize(device):
                    if device not in sessions:
                        sessions[device]=stack.enter_context(GigaAMSession(m['config'],device))
                    args=SimpleNamespace(output=path,start=a,duration=b-a,plan=None,ffmpeg=None,
                                         audio_track=m['analysis_track'],shift_windows=False)
                    save_transcript(args,Path(m['analysis_source']),session=sessions[device])
                try:
                    keys.append(ensure(path,'asr_windows',[a,b],lambda:run_speech_step(
                        run,'asr',i+1,request.get('device') or 'cuda',recognize)))
                except Exception as e:
                    state['errors']['asr']=str(e)[:400]
                    status('asr','failed')
                    raise
                files.append(path)
                state['completed']=i+1
                if only in (None,'candidates') and not candidate_error:
                    try:
                        hits.extend(read_transcript(path,i,set())[1])
                        output=run/'candidates.json'
                        def candidates():
                            write_json(output,dict(source=m['analysis_source'],audio_track=m['analysis_track'],
                                       ranges=[dict(zip(('in','out'),w)) for w in ranges[:i+1]],
                                       candidates=[x.as_record() for x in deduplicate(hits)]))
                        if i+1==len(ranges):
                            ensure(output,'candidates',keys,candidates)
                            status('candidates','ready')
                        elif not output.exists() or state.get('candidates')=='partial':
                            candidates()
                            register(run,dict(path=output,kind='candidates'))
                            status('candidates','partial')
                    except Exception as e:
                        candidate_error=state['errors']['candidates']=str(e)[:400]
                        status('candidates','failed')
        state['coverage']=planned
        status('asr','ready')
        if only in (None,'diarization','speakers'):
            primary=run/'voices.json'
            try:
                key=ensure(primary,'diarization',keys,lambda:diarize(files,primary,m))
                update(run,lambda data,j:data.setdefault('paths',{}).update(asr_primary=primary.name))
                status('diarization','ready')
            except Exception as e:
                state['errors']['diarization']=str(e)[:400]
                status('diarization','failed')
                fallback=run/'voices-unknown.json'
                def combine():
                    docs=[read_json(path) for path in files]
                    write_json(fallback,dict(docs[0],offset=ranges[0][0],duration=ranges[-1][-1]-ranges[0][0],
                               ranges=[r for d in docs for r in d['ranges']],segments=[s for d in docs for s in d['segments']]))
                ensure(fallback,'asr_combined',keys,combine)
                out=run/'speaker-summary.json'
                ensure(out,'speakers',[file_hash(fallback),file_identity(fallback)],lambda:summary(m,fallback,out))
                update(run,lambda data,j:data.setdefault('paths',{}).update(asr_primary=fallback.name))
                status('speakers','unknown')
            else:
                if only!='diarization':
                    try:
                        out=run/'speaker-summary.json'
                        ensure(out,'speakers',[key,file_identity(primary)],lambda:summary(m,primary,out))
                        status('speakers','ready')
                    except Exception as e:
                        state['errors']['speakers']=str(e)[:400]
                        status('speakers','failed')
        return state


def configure(commands):
    p=commands.add_parser('analyze')
    p.add_argument('--run',type=Path,required=True)
    for name in ('source','runtime-config','spans'):
        p.add_argument('--'+name,type=Path)
    p.add_argument('--audio-track',type=int)
    p.add_argument('--device',choices=('cuda','cpu'))
    p.add_argument('--format',choices=('highlights','shorts'))
    p.add_argument('--mode',choices=('search','edit'))
    p.add_argument('--only',choices=('asr','candidates','diarization','speakers'))
