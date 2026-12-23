"""Short review reel of changed joins. All sample offsets are integral sequence frames."""
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
import math

from PIL import Image, ImageDraw, ImageFont

from stream_core import read_json
from stream_core.audio import sample_at,source_audio_spans
from stream_core.draft_changes import attach,load_changes
from stream_core.recheck import edge_directory,episode_edges
from stream_core.review import evidence_digest
from media_export import render


def windows(changes: dict, request: dict, cuts: list, fps: Fraction) -> list[dict]:
    if request['version']!=changes['version']:
        raise ValueError('Stale sample request version')
    frames=[(round(Fraction(str(a))*fps),round(Fraction(str(b))*fps)) for a,b in cuts]
    offsets=[0]
    for a,b in frames:
        offsets.append(offsets[-1]+b-a)
    result=[]
    for row in request['edges']:
        edge=row['id']
        if type(edge) is not int or not 0<=edge<len(offsets):
            raise ValueError('Unknown edge')
        before,after=(Fraction(str(row[k])) for k in ('before','after'))
        if min(before,after)<0:
            raise ValueError('Negative context')
        start=max(0,offsets[edge]-round(before*fps))
        end=min(offsets[-1],offsets[edge]+round(after*fps))
        if (edge and start>=offsets[edge]) or (edge<len(frames) and end<=offsets[edge]):
            raise ValueError('Include both available sides of the edit')
        bounds=[frames[edge-1][1] if edge else None,frames[edge][0] if edge<len(frames) else None]
        result.append(dict(id=edge,start=start,end=end,bounds=bounds))
    if not result:
        raise ValueError('No sample windows requested')
    return result


def pending_windows(changes,cuts,fps,context):
    if not math.isfinite(context) or context<=0:
        raise ValueError('Positive context in seconds required')
    rows=[dict(id=i,before=context,after=context) for i in changes['pending']]
    return windows(changes,dict(version=changes['version'],edges=rows),cuts,fps)


def render_bounds(first,last,fps,duration,spans):
    """Expand only the render window. Trim the mixed sound back to the requested samples."""
    fades=[]
    for row in spans:
        left=row['at']
        right=left+row['out']-row['in']
        if row.get('fade_in'):
            fades.append((left,left+row['fade_in']))
        if row.get('fade_out'):
            fades.append((right-row['fade_out'],right))
    while True:
        original=(first,last)
        for a,b in fades:
            if a<sample_at(first,fps)<b:
                first=max(0,math.floor(a*fps/48000))
            if a<sample_at(last,fps)<b:
                last=min(duration,math.ceil(b*fps/48000))
        if (first,last)==original:
            return first,last


def _slice(clips,first,last):
    for clip in clips:
        start=max(first,clip['at'])
        end=min(last,clip['at']+clip['out']-clip['in'])
        if end>start:
            offset=clip['in']-clip['at']
            part=dict(clip,at=start-first)
            part.update({'in':offset+start,'out':offset+end})
            for k,cut in [('fade_in',start!=clip['at']),('fade_out',end!=clip['at']+clip['out']-clip['in'])]:
                if cut:
                    part.pop(k,None)
            yield part


def _card(path,size,window,fps):
    image=Image.new('RGB',size,'#182032')
    font=ImageFont.truetype('segoeui.ttf',max(9,min(size)//20))
    label='  /  '.join(f'{v/float(fps):.3f}s' if v is not None else '---' for v in window['bounds'])
    ImageDraw.Draw(image).multiline_text((size[0]//2,size[1]//2),f"#{window['id']}\n{label}",
                                         fill='white',font=font,anchor='mm',align='center')
    image.save(path)


def _combine(tools,parts,dest,fps):
    inputs,filters,pairs=[],[],[]
    for i,(path,count,card,skip,skip_audio) in enumerate(parts):
        if card:
            inputs.extend(['-loop','1','-framerate',str(fps),'-t','1.1'])
        inputs.extend(['-i',path])
        filters.append(f'[{i}:v]trim=start_frame={skip}:end_frame={skip+count},setsar=1,format=yuv420p,setpts=PTS-STARTPTS[v{i}]')
        src='anullsrc=r=48000:cl=stereo,' if card else f'[{i}:a]'
        filters.append(f'{src}apad,atrim=start_sample={skip_audio}:end_sample={skip_audio+sample_at(count,fps)},asetpts=PTS-STARTPTS[a{i}]')
        pairs.append(f'[v{i}][a{i}]')
    filters.append(''.join(pairs)+f'concat=n={len(parts)}:v=1:a=1[v][a]')
    tools.encode(*inputs,'-filter_complex',';'.join(filters),'-map','[v]','-map','[a]',
                 '-c:v','libx264','-preset','veryfast','-crf','20','-c:a','aac','-b:a','192k',dest)


def sample_part(name,clips,fps,duration,transitions,start,end):
    sound=transitions.get('source_audio')
    if sound is None:
        sound=source_audio_spans(clips,fps)
    alt=transitions.get('source_audio_alt',[])
    left,right=render_bounds(start,end,fps,duration,[*sound,*alt])
    sample=dict(id=name,frames=right-left,clips=list(_slice(clips,left,right)),overlays=[])
    for lane,spans in [('source_audio',sound),('source_audio_alt',alt)]:
        sample[lane]=list(_slice(spans,sample_at(left,fps),sample_at(right,fps)))
    return sample,start-left,sample_at(start,fps)-sample_at(left,fps)


def blind_windows(run,ref,windows,out,tools):
    """Export only requested intervals. No source coordinates, titles or editorial hints."""
    from stream_core import write_json
    from stream_core.draft_frames import bound
    from stream_core.run import open_run
    run=Path(run).resolve()
    meta=open_run(run)
    row=bound(run,ref)
    report=read_json(run/row['attempt_report'])
    if evidence_digest(report)!=row['report_digest']:
        raise ValueError('Draft evidence changed')
    fps=Fraction(meta['fps'])
    intervals=row['intervals']
    duration=intervals[-1][1]
    clips=[{'at':a,'in':x,'out':y} for a,b,x,y in intervals]
    timeline=dict(row['profile'],source=dict(video_index=meta['analysis_video_index']))
    source=Path(meta['analysis_source'])
    coords=[]
    for a,b in windows:
        start,end=[round(Fraction(str(t))*fps) for t in (a,b)]
        if not 0<=start<end<=duration:
            raise ValueError('Window outside draft')
        coords.append((start,end))
    if not coords or out.exists():
        raise ValueError('Supply windows and a new output directory')
    out.parent.mkdir(parents=True,exist_ok=True)
    records=[]
    with TemporaryDirectory(dir=out.parent) as tmp:
        tmp=Path(tmp)
        stage=tmp/'windows'
        stage.mkdir()
        for i,(start,end) in enumerate(coords,1):
            part,skip,skip_audio=sample_part('draft',clips,fps,duration,
                    report.get('preview_audio',{}),start,end)
            render(tools,tmp,timeline,source,source,part,audio_track=meta['analysis_track'],
                   encoder='auto',preview=True,quiet=True)
            movie=tmp/(part['id']+'.mp4')
            dest=stage/f'{i:03d}.mp4'
            if part['frames']==end-start:
                movie.rename(dest)
            else:
                _combine(tools,[(movie,end-start,False,skip,skip_audio)],dest,fps)
            records.append(dict(path=dest.name,start_frame=start,end_frame=end))
        bound(run,ref)
        write_json(stage/'windows.json',dict(draft_ref=ref,fps=str(fps),windows=records))
        stage.rename(out)
    return out/'windows.json'


def build(args,tools,source,info,plan,episode,clips,duration):
    fps=Fraction(info['fps'])
    cuts,handles=episode_edges(episode,clips,fps)
    report=read_json(edge_directory(args.run,args.episode,cuts,handles)/'cuts-review.json')
    changes=load_changes(args.run,report)
    transitions=report.get("preview_audio",{})
    # A probe is useful even before the first full independent review.
    from stream_core.run import open_run,check_input
    meta=open_run(args.run)
    check_input(meta,source,args.audio_track)
    if Fraction(meta['fps'])!=fps:
        raise ValueError('Different sample grid')
    if changes['plan']!=evidence_digest(episode) or changes.get('map_hash')!=evidence_digest(plan):
        raise ValueError('Repeat audit-draft for this plan')
    if args.windows:
        request=read_json(args.windows)
        if request.get('attempt',report['attempt'])!=report['attempt']:
            raise ValueError('Stale sample attempt')
        choices=windows(changes,request,cuts,fps)
    else:
        choices=pending_windows(changes,cuts,fps,args.context)
    folder=args.folder.resolve()
    folder.parent.mkdir(parents=True,exist_ok=True)
    if folder.exists():
        raise FileExistsError(folder)
    timeline=dict(fps=str(fps),width=info['width'],height=info['height'],source=dict(video_index=info['video_index']))
    rows=['kind\tedge\tversion\tsample_in\tsample_out\tdraft_in\tdraft_out\tsource_in\tsource_out']
    cursor=0
    with TemporaryDirectory(dir=folder.parent) as tmp:
        tmp=Path(tmp)
        stage=tmp/'preview'
        stage.mkdir()
        parts=[]
        for i,window in enumerate(choices):
            edge=window['id']
            if i:
                card=tmp/f'{i}.png'
                _card(card,(info['width'],info['height']),window,fps)
                n=round(fps)
                parts.append((card,n,True,0,0))
                rows.append(f"separator\t{edge}\t{changes['version']}\t{cursor}\t{cursor+n}\t\t\t\t")
                cursor+=n
            start,end=window['start'],window['end']
            selected=list(_slice(clips,start,end))
            sample,skip,skip_audio=sample_part(f'part{i}',clips,fps,duration,transitions,start,end)
            render(tools,tmp,timeline,source,source,sample,audio_track=args.audio_track,preview=True)
            parts.append((tmp/f'part{i}.mp4',end-start,False,skip,skip_audio))
            for clip in selected:
                a=clip['at']
                b=a+clip['out']-clip['in']
                row=('clip',edge,changes['version'],cursor+a,cursor+b,start+a,start+b,clip['in'],clip['out'])
                rows.append('\t'.join(map(str,row)))
            cursor+=end-start
        _combine(tools,parts,stage/'samples.mp4',fps)
        (stage/'samples.tsv').write_text('\n'.join(rows)+'\n',encoding='utf-8')
        stage.rename(folder)
    attach(args.run,report,folder/'samples.mp4',folder/'samples.tsv',[w['id'] for w in choices])
    from stream_core.materials import register,lookup
    work=lookup(args.run,episode['id'],'work')
    register(args.run,dict(item=episode['id'],kind='samples',path=(folder/'samples.mp4').resolve(),
              version=report['scene_version'],attempt=report['attempt'],
              work_ref=work['ref'] if work and Path(work['path'])==args.plan.resolve() else None))
    return folder/'samples.mp4'
