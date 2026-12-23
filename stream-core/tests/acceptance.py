"""Offline acceptance for the reference recording. No publishing calls."""
import argparse
from pathlib import Path
import sys
import time
from tempfile import TemporaryDirectory
from probes import command,project,K,S,check_mix,check_packages,check_links,check_word_patch
import hashlib
from stream_core import read_json,write_json
from stream_core.frames import FrameRequest,read_many
from stream_core.run import open_run,initialize,check_input
from stream_core.pauses import assess
from stream_core.events import local_events
from stream_core.chat import match_chat
from stream_core.recheck import review_edges


REQUIRED=('second_shout','frames_equal','full_mix','package_guard','word_patch','source_links')

def accepted(results: dict) -> bool:
    return all(results.get(key) is True for key in REQUIRED)

def pixels(im):
    return hashlib.sha256(im.convert('RGB').tobytes()).hexdigest()

def stats(root):
    return sum(f.stat().st_size for f in root.rglob('*') if f.is_file())

def frame_times(source,movies,out):
    config=S/'asr-local.json'
    times={}
    examples={'overview':(source,1,[510,1100,4250]),
              'cuts':(source,1,[1231,1232.42,1233]),
              'captions':(movies['shorts'],0,[1.5,3.8,6.2]),
              'zoom':(movies['highlights'],0,[3,4,5,7,9,10.95,11.3]),
              'cover':(source,1,[2785,2785.1,2785.2]),
              'export':(movies['shorts'],0,[0,6.6,13.18])}
    from stream_core.sheets import make_sheet
    for name,(movie,stream,ts) in examples.items():
        qs=[FrameRequest(str(i),t,(max(t-.5,0),t+.5),'at',required=True) for i,t in enumerate(ts)]
        results=[]
        times[name]={}
        for mode,groups in [('single',[[q] for q in qs]),('batch',[qs])]:
            start=time.perf_counter()
            with TemporaryDirectory(dir=out) as folder:
                hashes=[]
                for group in groups:
                    for hit in read_many(config,movie,stream,group):
                        if hit.image is None:
                            raise ValueError(f"{name} {hit.reason}")
                        hashes.append((hit.id,hit.actual,pixels(hit.image)))
                        hit.image.save(Path(folder)/(hit.id+'.png'))
                results.append(hashes)
                times[name][mode]=dict(seconds=round(time.perf_counter()-start,3),bytes=stats(Path(folder)))
        times[name]['equal']=(results[0]==results[1] and
                              [item[0] for item in results[0]]==[q.id for q in qs])
        make_sheet(config,movie,stream,qs,out/(name+'.jpg'))
    return times


def speaker_probe(source,run,out):
    cfg=S/'asr-local.json'
    initialize(run,source,cfg,'shorts','search',0)
    command(sys.executable,'-B',S/'transcribe.py',source,run/'asr.json','--device','cuda')
    command(sys.executable,'-B',S/'diarize.py',run/'asr.json','--output',run/'speakers.json')
    command(sys.executable,'-B',K/'analysis.py','speakers','--run',run,'--asr',run/'speakers.json')
    m=open_run(run)
    check_input(m,source,0)
    doc=read_json(run/'asr.json')
    diarized=read_json(run/'speakers.json')
    summary=read_json(run/'speaker-summary.json')
    labels=diarized['speaker_utterances']
    def size(items):
        return sum(len(f"{x['start']:.2f} {x['end']:.2f} {x['speaker']} {x['text']}\n") for x in items)
    layout=[{'in':2402.55,'out':2403.5,'mode':'corner','chat':[.1334,.8315,.214,.026],
             'screen':'game','confirmed':True}]
    rows=match_chat(run,(2402.55,2403.5),layout,doc,None)
    observations=local_events(run,[(769,793),(1226,1237),(5790,5814)])['timeline']
    observations.append(dict(kind='unrecognized_speech',start=1232.75,end=1233.4))
    pauses=assess(doc,[(772.04,783.6),(5794.52,5812)],observations,{})
    report=review_edges(run,[(1227.55,1232+25/60),(1234+56/60,1236.2)],[],doc,observations)
    words=report['checks'][1]['words']
    transitions=[x for x in labels if 2788<=x['start']<2790]
    repeat_seconds=sum(r['out']-r['in'] for path in report['shifted']
                       for r in read_json(Path(path))['ranges'])
    return dict(utterances=len(labels),windows=len(summary['windows']),excerpts=len(summary['excerpts']),
                shifted_seconds=round(repeat_seconds,3),
                chars_full=size(labels),chars_excerpt=size(summary['excerpts'].values()),
                pauses=pauses,chat=rows,second_shout=any(w['text'].casefold()=='нищие' and w['pass_index']>0 for w in words),
                changes=words,voice_transition=transitions)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--out',type=Path,required=True)
    parser.add_argument('--source',type=Path)
    parser.add_argument('--current-job',type=Path,help='Require this output parent. Always regenerate evidence.')
    args=parser.parse_args()
    out=args.out.resolve()
    out.mkdir(parents=True,exist_ok=False)
    results=dict.fromkeys(REQUIRED)
    results.update(shorts_root=str(out/'shorts'),highlights_root=str(out/'highlights'),
                   real_source='skipped',premiere='skipped',passed=False)
    write_json(out/'summary.json',results)
    manual=out/'manual.md'
    manual.write_text('# Проверка окон\n\n'+''.join('- [ ] '+s+'\n' for s in (
        '12:59 · микрофон','20:32 · второй возглас','40:03 · вопрос','46:28 · возврат голоса',
        '01:36:34,52 · тихая игровая сцена')),encoding='utf-8')
    if not args.source or not args.source.is_file():
        return 2
    source=args.source.resolve(strict=True)
    results['real_source']='running'
    try:
        exercise(source,out,args.current_job,results)
    except Exception as exc:
        results.update(real_source='failed',error=str(exc))
        raise
    finally:
        write_json(out/'summary.json',results)
    print(out/'summary.json',results['passed'])
    return 0 if results['passed'] else 1


def exercise(source,out,current_job,results):
    started=time.perf_counter()
    if current_job and out.parent!=current_job.resolve(strict=True):
        raise ValueError("Current job must contain the new acceptance folder")
    speech=out/'speech-run'
    write_json(out/'summary.json',results)
    projects={name:project(source,name,out/name) for name in ('shorts','highlights')}
    for name,data in projects.items():
        if not Path(data['project']).is_file() or not data['verified']:
            raise ValueError("Missing or unverified test project")
        results[name+'_root']=str(Path(data['movie']).parent)
    results['projects']=projects
    movies={name:Path(row['movie']) for name,row in projects.items()}
    for key,probe in [('source_links',check_links),('package_guard',check_packages),
                      ('full_mix',check_mix),('word_patch',check_word_patch)]:
        results[key]=False
        evidence=probe(movies,out)
        results[key+'_details']=evidence
        results[key]=bool(evidence) and all(ok is True for ok in evidence.values())
        write_json(out/'summary.json',results)
    results['second_shout']=False
    info=speaker_probe(source,speech,out)
    results.update(speech=info,second_shout=info['second_shout'])
    results['frames_equal']=False
    timings=frame_times(source,movies,out)
    results.update(frames=timings,frames_equal=bool(timings) and all(x['equal'] for x in timings.values()))
    results.update(real_source='tested',passed=accepted(results),
                   seconds=round(time.perf_counter()-started,3),bytes=stats(out))


if __name__=='__main__':
    sys.exit(main())
