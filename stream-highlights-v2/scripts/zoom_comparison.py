"""Render and reuse synchronized previews, with optional comparison pages."""
from fractions import Fraction
from pathlib import Path
import math
import shutil

from stream_core.sheet_layout import LAYOUT_VERSION, page_slices, paint

from stream_core import read_json, write_json
from stream_core.batch import map_jobs
from stream_core.frames import FrameRequest, read_many
from stream_core.package import digest
from stream_core.review import evidence_digest
from zoom_preview import times_at


def sample_frames(window, fps, *, hz=None) -> list[int]:
    hz = Fraction(2 if hz is None else str(hz))
    if hz <= 0:
        raise ValueError('Expected positive --hz')
    length = window['last'] - window['first']
    marks = {0, length-1}
    for clip in window["original"][1:]:
        marks.update((clip["at"]-1, clip["at"]))
    for row in window["targets"]:
        target = row["target"]
        offset = row["at"] - row["start"] - window["first"]
        keys = target.get("motion", [])
        if keys:
            hold = [f for f, amount in keys if amount == 1]
            bounds = [row["start"], hold[0], hold[-1], row["end"]-1]
        else:
            bounds = [row["start"], row["end"]-1]
        for a,b in zip(bounds,bounds[1:]):
            a,b = max(0,a+offset),min(length-1,b+offset)
            if a <= b:
                marks.update((a,(a+b)//2,b))
    step = max(Fraction(1), fps/hz)
    marks.update(round(i*step) for i in range(math.ceil(length/step)))
    return sorted(i for i in marks if 0 <= i < length)


def original_key(window, source_id, settings):
    return evidence_digest(["zoom-original-1", source_id, settings, window["original"]])


def pair_key(window, source_id, settings) -> str:
    return evidence_digest(['zoom-pair-1',source_id,settings,window['original'],
                            window['zoomed'],window['webcams']])


def prior_records(root):
    root = Path(root).resolve(strict=True)
    records = [root / "comparison.json"] if (root / "comparison.json").is_file() else (
        list(root.glob("zoom-*/comparison.json")) + list(root.glob("scene-*/comparison.json")))
    for path in records:
        try:
            data = read_json(path)
            if (isinstance(data, dict) and data.get("complete") is True
                    and isinstance(data.get("hashes"), dict) and isinstance(data.get("pair_key"), str)
                    and isinstance(data.get("original_key", ""), str)):
                yield path.parent, data
        except (OSError, ValueError):
            continue


def _copy(old, folder, names):
    if not old:
        return False
    source,data=old
    try:
        if not names or any(Path(name).name!=name or digest(source/name)!=data['hashes'][name] for name in names):
            return False
        for name in names:
            shutil.copyfile(source/name,folder/name)
            if digest(folder/name)!=data['hashes'][name]:
                raise ValueError('Changed zoom inputs')
    except (OSError,ValueError,KeyError,TypeError):
        return False
    return True


def render_pair(folder, window, source, timeline, tools, audio_track, jobs, render):
    files = ["zoom"]
    if window.get("include_original", True):
        files.insert(0, "original")
    needs = []
    for name in files:
        prior = window.get("previous")
        if name == "original":
            prior = window.get("previous_original") or prior
        if not any(_copy(old, folder, [name+".mp4"]) for old in (prior or [])):
            needs.append(name)
    def encode(name):
        before=name=='original'
        preview=dict(id=name,frames=window['last']-window['first'],
                     clips=window['original'] if before else window['zoomed'],
                     webcams=[] if before else window['webcams'],overlays=[])
        render(tools,folder,timeline,source,source,preview,audio_track=audio_track,quiet=True)
    if needs:
        map_jobs(needs,encode,jobs=jobs)


def _camera_region(cameras, frame):
    # During a gap use the nearest camera so the sheet shows the whole interaction.
    def distance(cam):
        return max(cam["at"]-frame, frame-(cam["at"]+cam["out"]-cam["in"]-1), 0)
    return min(cameras, key=distance)


def _page(folder, rows, images, prefix, index, sides, cameras=(), cell=None):
    name = prefix + ('' if index==0 else f'-{index+1:02d}') + '.jpg'
    groups, labels = [], []
    for row in rows:
        group = []
        region = _camera_region(cameras, row["frame"]) if cameras else None
        for col,side in enumerate(sides):
            pic=images[col][str(row['frame'])].image
            if region and pic is not None:
                box=region["crop" if side=="original" else "box"]
                x0,y0=box['left'],box['top']
                pic=pic.crop((x0,y0,x0+box['width'],y0+box['height']))
            group.append(pic)
            label=f"{side}   src {row['source']:.3f}s   edit {row['edit']:.3f}s"
            labels.append(label if pic is not None else label+'   MISSING')
        groups.append(group)
        row[prefix]=name
    plan = dict(preset='reaction' if cameras else 'compare',columns=2 if len(sides)==1 else 1,rows=6)
    if cell:
        plan.update(cell=cell, adaptive=False)
    paint(groups,labels,plan,caption=32).save(folder/name,quality=94,subsampling=0)
    return name


def compare_pair(folder,window,tools,*,hz=None,side_by_side=False,jobs=3,labels_only=False):
    fps=Fraction(window['fps'])
    points=sample_frames(window,fps,hz=hz) if window.get("sheets",True) else []
    length=window['last']-window['first']
    config=dict(ffmpeg=tools.ffmpeg,ffprobe=tools.ffprobe)
    def decode(name):
        return {f.id:f for f in read_many(config,folder/name,0,requests)}
    sides = ["original", "zoom"] if window.get("include_original", True) else ["zoom"]
    files = [name+".mp4" for name in sides]
    cell = window.get("cell")
    previous=window.get('previous') or []
    key=window['pair_key']
    sheet_key=evidence_digest(['pages-5',LAYOUT_VERSION,key,window['first'],points,sides,cell])
    pages=[]
    rows=[]
    for old in previous:
        prior=old[1]
        if (prior.get('sheet_key')==sheet_key and
                _copy(old,folder,prior.get('pages'))):
            pages=prior['pages']
            rows=prior['frames']
            break
    else:
        for page_index,subset in enumerate(page_slices(len(points),6)):
            frames=points[subset]
            requests=[FrameRequest(str(n),float(n/fps),(0,float(length/fps)),'exact',required=True) for n in frames]
            images=map_jobs(files,decode,jobs=jobs)
            part=[]
            for n in frames:
                source,edit=times_at(window,n,fps)
                pair=[group[str(n)] for group in images]
                ok=all(hit.image is not None and hit.actual is not None and
                       abs(hit.actual-float(n/fps))<=2e-6 for hit in pair)
                part.append(dict(frame=n,source=float(source),edit=float(edit),
                                 actual=[hit.actual for hit in pair],complete=ok))
            pages.append(_page(folder,part,images,'comparison',page_index,sides,cell=cell))
            if window['webcams']:
                regions = [window["target"]] if "target" in window else window["webcams"]
                pages.append(_page(folder,part,images,'webcam',page_index,sides,regions,cell))
            rows.extend(part)
    if side_by_side and len(sides) == 2:
        if not labels_only and not any(_copy(old, folder, ['comparison.mp4']) for old in previous):
            from media_export import comparison_video
            comparison_video(tools,folder,window)
        files.append('comparison.mp4')
    report=dict(pair_key=key,original_key=window.get("original_key"),sheet_key=sheet_key,
                frames=rows,pages=pages,scene=window.get("scene"),
                complete=all(row['complete'] for row in rows),
                hashes={name:digest(folder/name) for name in files+pages})
    write_json(folder/'comparison.json',report)
    return report
