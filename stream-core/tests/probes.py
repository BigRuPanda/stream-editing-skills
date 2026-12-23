"""Offline test projects for the approved source. No Studio or panel calls."""
import gzip
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET

K=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(K))
from stream_core import read_json,write_json
from stream_core.run import initialize,open_run
from stream_core.review import record_review
from stream_core.roles import apply_changes

S=K.parent/'stream-shorts-v2/scripts'
L=K.parent/'stream-highlights-v2/scripts'


def _process(*args):
    env=dict(os.environ,PYTHONUTF8="1",PYTHONDONTWRITEBYTECODE="1")
    env.pop("STREAM_HIGHLIGHTS_PREMIERE_INBOX",None)
    return subprocess.run(list(map(str,args)),capture_output=True,env=env)


def command(*args):
    r=_process(*args)
    if r.returncode:
        raise RuntimeError(f"{str(args[0])}, {args[3:5]}: "+r.stderr.decode('utf-8','replace').replace(chr(0),'')[-1800:])
    return r.stdout.decode("utf-8","replace")


def project(source,mode,folder):
    folder.mkdir(parents=True,exist_ok=False)
    short=mode=='shorts'
    scripts=S if short else L
    config=scripts/'asr-local.json'
    cfg=read_json(config)
    py=[sys.executable,'-B']
    src=folder/'sample.mp4'
    run=folder/'run'
    start=2402.55 if short else 2779
    seconds=13.2 if short else 14
    command(cfg['ffmpeg'],'-v','error','-ss',start,'-i',source,'-t',seconds,
            '-map','0:v:0','-map','0:a:0','-vf','fps=60:start_time=0,setsar=1',
            '-af','aresample=48000:async=1:first_pts=0','-c:v','libx264','-preset','veryfast',
            '-crf',19,'-threads',6,'-c:a','aac','-b:a','192k',src)
    m=initialize(run,src,config,mode,'edit',0)
    src=Path(m['analysis_source'])
    asr=run/'asr.json'
    command(*py,scripts/'transcribe.py',src,asr,'--runtime-config',config,'--device','cuda')
    core=[*py,K/'analysis.py']
    command(*core,'speakers','--run',run,'--asr',asr)
    clip='sample'
    span={'in':0,'out':seconds}
    proposal={k:m[k] for k in ('run_id','source_id','audio_track')}
    scene=dict(id=clip,spans=[span],version=1,decisions=['Локальная техническая проба'])
    apply_changes(run,dict(proposal,base_version=0,scene_ids=[],changes=[],scenes=[scene]),owner='lead')
    plan=folder/'plan.json'
    titles=['Проверочная сцена','Реакция на сообщение','Фрагмент разговора']
    meta=dict(id=clip,title=titles[0],tags=['стрим','игра','реакция'],description='Локальная проверка эпизода и звука.')
    audit=['--run',run,'--asr',asr]
    if short:
        tool=[*py,S/'shorts.py']
        clipdata=dict(meta,title_variants=titles[1:],hashtags=['#стрим','#игра','#реакция'],
            cuts=[dict(span,game=[420,0,1080,1080],webcam=[1500,0,420,322])],
            insets=[{'in':0.15,'out':0.95,'crop':[256,898,411,28]}],
            captions=[[1.15,2.7,"Кто такой Магнум Опус?"],[2.9,4.2,"Твоя мамамита"],
                      [5.65,7.6,"Сева, не говори ерунду"],[11.1,12.85,"Какая мамамита?"]])
        write_json(plan,clipdata)
        command(*tool,'audit','--only','cuts','--source',src,'--plan',plan,*audit)
    else:
        tool=[*py,L/'stream_edit.py','--ffmpeg',cfg['ffmpeg'],'--ffprobe',cfg['ffprobe']]
        webcam={'in':3.4,'out':10.9,'enter':.65,'exit':.25,
                'crop':dict(left=1500,top=0,width=420,height=322),
                'box':dict(left=1270,top=0,width=650,height=498)}
        episode=dict(meta,type='story',titles=titles,keep=[dict(span,kind='talk')],webcams=[webcam],
                     chapters=[dict(source=0,title='Реакция на постройку')])
        write_json(plan,dict(watch=[],episodes=[episode]))
        from stream_core import materials
        materials.assign(run,clip,'lead','ed',spans=[[0,seconds]])
        selected=materials.register(run,dict(kind='plan',item=clip,path=plan))
        materials.select(run,clip,'work',selected,owner='lead',expected=None)
        command(*tool,'review-draft',src,plan,folder/'draft','--episode',clip,*audit)
    report=read_json(next((run/'edges').glob('*/cuts-review.json')))
    for i,c in enumerate(report['checks']):
        if c['status']=='review':
            scene['decisions'].append(dict(edge=i,decision='Исходник целиком для теста',evidence='Без вырезов'))
    out=folder/'output'
    if short:
        draft=folder/'draft.json'
        write_json(draft,dict(clips=[dict(id=clip,purpose='Проверить видимость')]))
        selection=folder/'selection.json'
        record_review(run,scene,'selection')
        command(*tool,'freeze','--source',src,'--draft',draft,'--selection',selection,
                '--channel','test_channel','--no-footer','--run',run)
        record_review(run,scene,'draft')
        command(*tool,'render','--source',src,'--plan',plan,'--selection',selection,
                '--out',out,'--encoder','auto','--run',run)
        bundle=next((out/clip).glob('v*'))
    else:
        record_review(run,scene,'draft')
        bundle=out
        command(*tool,'prepare',src,plan,bundle,'--transcript',asr,'--run',run,'--portable')
        command(*tool,'deliver',bundle)
    movie=bundle/(clip+'.mp4')
    command(cfg['ffmpeg'],'-v','error','-xerror','-i',movie,'-f','null','-')
    record_review(run,dict(scene,movie=str(movie)),'final')
    if short:
        command(*tool,'verify',bundle,'--run',run)
        ready=folder/'ready.json'
        handoff=folder/'handoff.json'
        write_json(ready,dict(clips=[dict(id=clip,package=str(bundle))]))
        for options in (['--run',run],[]):
            command(*tool,'release','--selection',selection,'--report',ready,
                    '--out',out,'--handoff',handoff,*options)
        if [r['number'] for r in read_json(handoff)['rows']]!=[1]:
            raise ValueError('Incorrect handoff numbering')
    else:
        command(*tool,'verify',bundle,'--project','--run',run)
    return dict(movie=str(movie),project=str(bundle/(clip+'.prproj')),source_start=start,
                mode=mode,seconds=seconds,verified=True)


def _long_cli():
    cfg=read_json(L/'asr-local.json')
    return [sys.executable,'-B',L/'stream_edit.py','--ffmpeg',cfg['ffmpeg'],'--ffprobe',cfg['ffprobe']]


def _media_paths(project):
    document=ET.fromstring(gzip.decompress(project.read_bytes()))
    return [Path(path.text) for path in document.findall('Media/FilePath') if path.text]


def short_links(folder, manifest, run):
    """Check actual Premiere imports against the independently selected run source."""
    from stream_core.assets import shared_asset

    project=folder/(manifest['id']+'.prproj')
    doc=ET.fromstring(gzip.decompress(project.read_bytes()))
    media=[(Path(item.findtext('FilePath')),item) for item in doc.findall('Media') if item.findtext('FilePath')]
    paths=[path for path,_ in media]
    groups={folder/g[k] for g in manifest['groups'] for k in ('video','audio')}
    if 'project_source' not in manifest:
        return bool(groups) and all(path.is_file() and path in paths for path in groups)

    ref=manifest['project_source']
    video=Path(run['analysis_source'])
    if (not video.is_file() or paths.count(video)!=1 or groups.intersection(paths)
            or ref['video']!=str(video) or manifest['source']['path']!=str(video)
            or ref['track']!=run['analysis_track'] or manifest['source']['audio_track']!=ref['track']):
        return False
    master=next(item for path,item in media if path==video)
    if master.find('VideoStream') is None:
        return False
    if ref['audio'] is None:
        return ref['track']==0 and master.find('AudioStream') is not None
    wav=shared_asset(folder,manifest,ref['audio'])
    return (master.find('AudioStream') is None and paths.count(wav)==1
            and any(path==wav and item.find('AudioStream') is not None for path,item in media))


def check_links(movies,out):
    """Both portable audio and external audio must preserve the original video link."""
    portable=movies['highlights'].parent
    src=Path(read_json(portable.parent/'run/run.json')['analysis_source'])
    external=out/'external'
    plan=read_json(portable.parent/'plan.json')
    episode=plan['episodes'][0]
    episode.update(id='adjacent',webcams=[],keep=[{'in':i,'out':i+1,'kind':'talk'} for i in range(12)],
                   overlays=[{'kind':'music','file':'tone.wav','at':2,'in':0,'duration':7,'gain_db':-15}])
    write_json(out/'adjacent.json',plan)
    command(read_json(L/'asr-local.json')['ffmpeg'],'-v','error','-f','lavfi','-i',
            'sine=frequency=330:r=48000:d=8','-ac',2,out/'tone.wav')
    tool=_long_cli()
    command(*tool,'prepare',src,out/'adjacent.json',external,'--audio-library',out)
    command(*tool,'deliver',external)
    command(*tool,'verify',external,'--project')
    timeline=read_json(external/'timeline.json')
    local=Path(read_json(portable/'timeline.json')['source']['path'])
    short=movies['shorts'].parent
    short_run=open_run(short.parents[2]/'run')
    return dict(portable=local==src and not local.is_relative_to(portable)
                and _media_paths(portable/'sample.prproj').count(src)==1,
                external=Path(timeline['source']['path'])==src and not src.is_relative_to(external)
                and _media_paths(external/'adjacent.prproj').count(src)==1,
                adjacent=len(timeline['episodes'][0]['clips'])==12,
                music=any(row['kind']=='music' for row in timeline['episodes'][0]['overlays']),
                shorts=short_links(short,read_json(short/'timeline.json'),short_run))


def _tamper(path):
    stamp=path.stat()
    with path.open('r+b') as handle:
        byte=handle.read(1)[0]
        handle.seek(0)
        handle.write(bytes([byte ^ 1]))
    os.utime(path,ns=(stamp.st_atime_ns,stamp.st_mtime_ns))
    after=path.stat()
    if (after.st_mtime_ns,after.st_size)!=(stamp.st_mtime_ns,stamp.st_size):
        raise ValueError('The negative control changed a timestamp or size')


def _rejected(args,reason):
    result=_process(*args)
    return result.returncode!=0 and reason in result.stderr.decode('utf-8','replace')


def check_packages(movies,out):
    core=[sys.executable,'-B',K/'analysis.py','check-package','--format']
    checks={}
    for mode,movie in movies.items():
        bundle=movie.parent
        marker=read_json(bundle/'sample.verified.json')
        command(*core,mode,'--bundle',bundle,'--id','sample')
        checks[mode]=marker['schema']==2 and marker['id']=='sample' and bool(marker['files'])
    external=out/'external'
    command(*core,'highlights','--bundle',external,'--id','adjacent',
            '--bundle',movies['highlights'].parent,'--id','sample')
    # Keep the original depth and series root for verified relative WAV references.
    original=movies['shorts'].parent
    with TemporaryDirectory(prefix='.probe-',dir=original.parent) as temp:
        short=shutil.copytree(original,Path(temp),dirs_exist_ok=True)
        check=[*core,'shorts','--bundle',short,'--id','sample']
        command(*check)
        _tamper(short/'subtitles.srt')
        reason='состав или содержимое пакета изменились'
        checks['srt']=_rejected(check,reason)
    with TemporaryDirectory(dir=out) as tmp:
        root=Path(tmp)
        long=shutil.copytree(movies['highlights'].parent,root/'portable')
        check=[*core,'highlights','--bundle',long,'--id','sample']
        command(*check)
        _tamper(long/'sample.prproj')
        checks['project']=_rejected(check,reason)
        partial=_process(sys.executable,'-B',L/'finish_run.py','report',root,
                         '--bundle',long,'--bundle',external)
        table=partial.stdout.decode('utf-8','replace')
        checks['neighbor']=(partial.returncode!=0 and 'blocked sample' in partial.stderr.decode('utf-8','replace')
                            and 'adjacent.mp4' in table and 'sample.mp4' not in table)
    return checks


def check_mix(movies,out):
    """Verify both real outputs and reject a dropout away from cuts and midpoint."""
    from rendering import verify_audio_sync
    from runtime import Runtime

    checks={}
    runtime=Runtime(S/'asr-local.json')
    with TemporaryDirectory(dir=out) as tmp:
        root=Path(tmp)
        for mode,movie in movies.items():
            bundle=movie.parent
            muted=root/(mode+'.mp4')
            command(runtime.tools.ffmpeg,'-v','error','-i',movie,'-c:v','copy',
                    '-af',"volume=0:enable='between(t,1.3,2.4)'",'-c:a','aac','-b:a','192k',muted)
            if mode=='shorts':
                manifest=read_json(bundle/'timeline.json')
                verify_audio_sync(runtime,bundle,movie,manifest,root)
                try:
                    verify_audio_sync(runtime,bundle,muted,manifest,root)
                except ValueError as exc:
                    checks[mode]='mix differs' in str(exc)
                else:
                    checks[mode]=False
            else:
                copied=shutil.copytree(bundle,root/'portable')
                verify=[*_long_cli(),'verify',copied,'--force-decode']
                command(*verify)
                muted.replace(copied/movie.name)
                checks[mode]=_rejected(verify,'mix differs')
    return checks


def check_word_patch(movies,out):
    short=movies['shorts'].parent
    work=short.parents[2]
    clip=read_json(work/'plan.json')
    phrase=clip['captions'][0]
    phrase.append({'patch':[[2,1.72,2.08]]})
    clip['privacy']=[{'in':8,'out':8.5,'rect':[200,920,140,60]}]
    write_json(out/'patched.json',clip)
    before=read_json(short/'timeline.json')
    existing=set(short.parent.glob('v*'))
    command(sys.executable,'-B',S/'shorts.py','render','--source',before['source']['path'],
            '--plan',out/'patched.json','--selection',work/'selection.json','--out',work/'output',
            '--encoder','auto','--reuse-from',short)
    [patched]=set(short.parent.glob('v*'))-existing
    after=read_json(patched/'timeline.json')
    def onsets(manifest):
        return {(row['text'],row['active']):row['in'] for row in manifest['caption_graphics']}
    previous=onsets(before)
    current=onsets(after)
    target=(phrase[2],2)
    def audio(movie):
        return command(read_json(S/'asr-local.json')['ffmpeg'],'-v','error','-i',movie,
                       '-map','0:a:0','-c:a','copy','-f','hash','-hash','sha256','-')
    return dict(onset=previous.get(target)!=103 and current.get(target)==103,
                neighbors=all(current.get(k)==v for k,v in previous.items() if k!=target),
                mask=any(c['mode']=='blur' and c['in']==480 and c['out']==510 for c in after['privacy']),
                srt=(short/'subtitles.srt').read_bytes()==(patched/'subtitles.srt').read_bytes(),
                sound=audio(movies['shorts'])==audio(patched/'sample.mp4'))


if __name__=='__main__':
    source,dest=map(Path,sys.argv[1:])
    for form in ('shorts','highlights'):
        output=project(source,form,dest/form)
        write_json(dest/(form+'.json'),output)
        print(output,flush=True)
