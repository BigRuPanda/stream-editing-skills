"""Bounded FFmpeg reads. Never replace an exact request by an adjacent picture."""
from bisect import bisect_left
from collections import defaultdict
from dataclasses import dataclass
from fractions import Fraction
import json
import math
from pathlib import Path
from queue import Empty, Queue
import re
import subprocess
from threading import Thread
from typing import Iterator
from PIL import Image

from . import read_json
from .media_identity import file_identity
from .run import open_run


@dataclass(frozen=True)
class FrameRequest:
    id: str
    t: float
    span: tuple[float,float]
    mode: str
    crop: tuple[int,int,int,int] | None = None
    size: tuple[int,int] | None = None
    required: bool = False


@dataclass
class FrameResult:
    id: str
    requested: float
    actual: float | None
    image: Image.Image | None
    reason: str | None = None
    actual_q: str | None = None


def settings(run):
    # Legacy one-shot commands have a config file but no analysis directory.
    if isinstance(run,dict):
        return run
    run=Path(run)
    return read_json(run if run.is_file() else Path(open_run(run)['config']))


def probe_video(cfg, path):
    from .batch_cache import once
    path=Path(path).resolve(strict=True)
    identity=tuple(file_identity(path))
    return once(('video-probe',path,identity,str(cfg['ffprobe'])),lambda:json.loads(
        subprocess.check_output([cfg['ffprobe'],'-v','error','-show_entries',
        'stream=index,codec_type,width,height,time_base,duration:stream_disposition=attached_pic:format=start_time,duration',
        '-of','json',path])))

def choose_video(data, stream, path):
    valid=[s['index'] for s in data.get('streams',[])
           if s.get('codec_type')=='video' and not s.get('disposition',{}).get('attached_pic')]
    if stream is None and len(valid)==1:
        return valid[0]
    if stream not in valid:
        raise ValueError(f"{path}: --stream {stream}. Укажите видеопоток из {valid}")
    return stream

def original_meta(run, media):
    if not isinstance(run,dict) and Path(run).is_dir():
        m=open_run(Path(run))
        if Path(m['analysis_source']).resolve()==Path(media).resolve():
            return m
    return None

def resolve_video(run, media: Path, stream: int | None) -> int:
    m=original_meta(run,media)
    if m and stream in (None,m['analysis_video_index']):
        return m['analysis_video_index']
    if m and stream is not None and 'ffprobe' not in settings(run):
        raise ValueError(f"--stream {stream}: используйте {m['analysis_video_index']}")
    return choose_video(probe_video(settings(run),media),stream,media)

def media_duration(run, media, stream):
    m=original_meta(run,media)
    if m:
        return m['duration']
    data=probe_video(settings(run),media)
    track=next(t for t in data['streams'] if t['index']==stream)
    for raw in (track.get('duration'),data.get('format',{}).get('duration')):
        if raw not in (None,'N/A') and float(raw)>0:
            return float(raw)
    raise ValueError(f'Cannot determine preview duration: {media}')

def _groups(items):
    items=sorted(items,key=lambda q:q.span[1] if q.mode=='last' else q.t)
    group=[]
    for q in items:
        t=q.span[1] if q.mode=='last' else q.t
        if group and (t-prev>2 or t-first>60 or len(group)>=256):
            yield group
            group=[]
        if not group:
            first=t
        group.append(q)
        prev=t
    if group:
        yield group


def _pictures(cfg,path,stream,width,height,first,end,select):
    """Pair RGB output with the decoder's own time base and presentation ticks."""
    cmd=[cfg['ffmpeg'],'-nostdin','-v','info','-hide_banner','-copyts']
    if first>0:
        cmd.extend(['-ss',f'{first:.9f}'])
    cmd += [
         '-t',f'{end-first:.9f}','-noautorotate','-threads','4','-i',path,'-map',f'0:{stream}',
         '-an','-sn','-vf',f"select='{select}',showinfo=checksum=0",'-fps_mode','passthrough',
         '-pix_fmt','rgb24','-threads:v','1','-f','rawvideo','-']
    pts=Queue()
    def drain(pipe):
        base=None
        try:
            for line in pipe:
                if b'showinfo' not in line:
                    continue
                if match:=re.search(rb'config in time_base:\s*(\d+)/(\d+)',line):
                    num,den=map(int,match.groups())
                    base=Fraction(num,den) if num and den else None
                if match:=re.search(rb'\bn:\s*(\d+)\s+pts:\s*(\S+)',line):
                    tick=match[2]
                    stamp=int(tick)*base if base and re.fullmatch(rb'-?\d+',tick) else None
                    pts.put((int(match[1]),stamp))
        finally:
            pts.put(None)
    size=width*height*3
    with subprocess.Popen(cmd,stdout=subprocess.PIPE,stderr=subprocess.PIPE) as proc:
        reader=Thread(target=drain,args=(proc.stderr,),daemon=True)
        reader.start()
        try:
            index=0
            while len(raw:=proc.stdout.read(size))==size:
                try:
                    item=pts.get(timeout=15)
                except Empty:
                    break
                if item is None or item[0]!=index:
                    break  # Never assign a later timestamp to this picture.
                index+=1
                if item[1] is not None:
                    yield item[1],Image.frombytes("RGB",(width,height),raw)
        finally:
            proc.stdout.close()
            proc.wait()
            reader.join()


def _decode(cfg,path,stream,width,height,base,origin,points):
    first=max(0,float(points[0]*base-origin)-.25)
    end=float(points[-1]*base-origin)+.25
    select='+'.join(f'eq(pts,{v})' for v in points)
    for stamp,image in _pictures(cfg,path,stream,width,height,first,end,select):
        yield stamp/base,image


def _result(q,actual,image):
    if q.crop:
        x,y,w,h=q.crop
        if min(x,y)<0 or min(w,h)<1 or x+w>image.width or y+h>image.height:
            raise ValueError(f'Crop outside video: {q.id}')
        image=image.crop((x,y,x+w,y+h))
    if q.size:
        image=image.resize(tuple(q.size),Image.Resampling.LANCZOS)
    return FrameResult(q.id,q.t,float(actual),image,actual_q=str(actual))


def _read(cfg,path,stream,group,meta):
    width,height,base,origin=meta
    if not base:
        return
    targets=[q.span[1] if q.mode=='last' else q.t for q in group]
    # One demux pass for a sparse group. Do not retain decoded surfaces between groups.
    a=max(0,min(targets)-1)
    b=max(targets)+1
    cmd=[cfg['ffprobe'],'-v','error','-select_streams',str(stream),
         '-read_intervals',f'{a+float(origin):.9f}%{b+float(origin):.9f}','-show_entries','packet=pts',
         '-of','csv=p=0',path]
    raw=subprocess.run(cmd,capture_output=True)
    values=[row.split(b',')[0] for row in raw.stdout.splitlines() if row.strip()]
    if raw.returncode or any(not re.fullmatch(rb'-?\d+',v) for v in values):
        return
    ticks=sorted(set(map(int,values)))
    times=[float(v*base-origin) for v in ticks]
    jobs=defaultdict(list)
    for q in group:
        left,right=q.span
        lo=bisect_left(times,left)
        hi=bisect_left(times,right)
        if lo>=hi:
            continue
        i=bisect_left(times,q.t if q.mode=='near' else q.t-2e-6,lo,hi)
        if q.mode=='last':
            i=hi-1
        elif q.mode=='near':
            if i>lo and (i==hi or q.t-times[i-1]<=times[i]-q.t+1e-12):
                i-=1
            # A seek can expose an earlier keyframe but miss the closer side of a gap.
            if abs(times[i]-q.t)>1:
                continue
        if i>=hi or (q.mode=='exact' and abs(times[i]-q.t)>2e-6):
            continue
        jobs[ticks[i]].append(q)
    if not jobs:
        return
    for stamp,image in _decode(cfg,path,stream,width,height,base,origin,sorted(jobs)):
        for q in jobs.get(stamp,()):
            yield _result(q,stamp*base-origin,image)


def _recover(cfg,path,stream,q,meta):
    """Read a local fragment directly when packet lookup or selective decoding failed."""
    width,height,_,origin=meta
    left,right=q.span
    target=right if q.mode=='last' else q.t
    radius=2e-6 if q.mode=='exact' else .125
    while True:
        lo=max(left,target-radius)
        hi=min(right,target+radius)
        select=f'between(t,{lo+float(origin)-1e-9:.12f},{hi+float(origin)+1e-9:.12f})'
        best=None
        # Include pre-roll for B-frames and for demuxers with coarse seek timestamps.
        for stamp,image in _pictures(cfg,path,stream,width,height,max(0,lo-1),hi+.25,select):
            actual=float(stamp-origin)
            distance=abs(actual-target)
            if not left<=actual<right or distance>radius:
                continue
            if q.mode=='at' and actual<target-2e-6 and hi<right:
                continue
            key=(q.mode=='at' and actual<target-2e-6,round(distance,12),actual)
            if best is None or key<best[0]:
                best=(key,stamp-origin,image)
        if best:
            return _result(q,best[1],best[2])
        if q.mode=='exact' or (lo==left and hi==right):
            return FrameResult(q.id,q.t,None,None,'No decodable frame inside the requested interval')
        radius*=2


def read_many(run: Path, media: Path, stream: int, requests: list[FrameRequest], *, jobs=1) -> Iterator[FrameResult]:
    if len({q.id for q in requests})!=len(requests):
        raise ValueError('Duplicate frame IDs')
    for q in requests:
        left,right=q.span
        if (not all(map(math.isfinite,(*q.span,q.t))) or not 0<=left<right
                or not left<=q.t<=right or q.t==right and q.mode!='near'
                or q.mode not in ('at','exact','last','near')):
            raise ValueError(f'Invalid request {q.id}')
    if not requests:
        return
    cfg=settings(run)
    path=Path(media).resolve(strict=True)
    ident=file_identity(path)
    from .batch import map_jobs
    from .batch_cache import once
    from itertools import islice
    data=probe_video(cfg,path)
    stream=choose_video(data,stream,path)
    v=next(s for s in data['streams'] if s['index']==stream)
    try:
        base=Fraction(v['time_base'])
    except (KeyError,ValueError,ZeroDivisionError):
        base=None
    origin=data.get('format',{}).get('start_time')
    meta=(v['width'],v['height'],base,Fraction(origin if origin not in (None,'N/A') else 0))
    def decode(group):
        if file_identity(path)!=ident:
            raise ValueError('Media changed during frame read')
        pending={q.id:q for q in group}
        for hit in _read(cfg,path,stream,group,meta):
            if pending.pop(hit.id,None):
                yield hit
        for q in pending.values():
            yield _recover(cfg,path,stream,q,meta)
    if jobs == 1:
        for group in _groups(requests):
            yield from decode(group)
    else:
        groups=iter(_groups(requests))
        while chunk := list(islice(groups,jobs)):
            for values in map_jobs(chunk,lambda group:list(decode(group)),jobs=jobs):
                yield from values
    if file_identity(path)!=ident:
        raise ValueError('Media changed during frame read')
